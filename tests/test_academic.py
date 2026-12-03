import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from yuanbao_search_mcp.academic import (
    AcademicSession,
    _check_payload,
    extract_session_id,
    parse_sub_questions,
    parse_summary_frame,
    parse_sup,
)
from yuanbao_search_mcp.client import UpstreamError, UpstreamParseError, UpstreamTimeoutError

FIXTURES = Path(__file__).parent / "fixtures"


class FakeSummaryClient:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = responses
        self.calls = 0

    async def post_json(self, url: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        response = self._responses[min(self.calls, len(self._responses) - 1)]
        self.calls += 1
        return response


class SlowSummaryClient:
    async def post_json(self, url: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        await asyncio.sleep(0.5)
        return {"data": {}}


def test_extract_session_id() -> None:
    html = (FIXTURES / "academic_search.html").read_text(encoding="utf-8")
    session_id = extract_session_id(html)
    assert len(session_id) == 36
    assert session_id.count("-") == 4


def test_extract_session_id_uuid_fallback() -> None:
    html = '{"uuid":"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}'
    assert extract_session_id(html) == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def test_extract_session_id_missing_raises() -> None:
    with pytest.raises(UpstreamParseError):
        extract_session_id("<html></html>")


def test_parse_sup() -> None:
    payload = json.loads((FIXTURES / "academic_sup.json").read_text(encoding="utf-8"))
    papers = parse_sup(payload)
    assert len(papers) == 18
    assert papers[0].citation_id == 1
    assert papers[0].title
    assert papers[0].authors
    assert papers[0].year
    assert len(papers[0].evidence) == 2


def test_parse_sup_truncates_abstract_and_evidence() -> None:
    payload = {
        "data": {
            "sup_list": [
                {
                    "id": 1,
                    "title": "Long Paper",
                    "url": "https://example.com/long",
                    "authors": ["A. Author"],
                    "abstract": "A" * 1300,
                    "evidences": [{"quote_number": 1, "quote": "Q" * 400}],
                }
            ]
        }
    }
    paper = parse_sup(payload)[0]
    assert paper.abstract_truncated is True
    assert paper.abstract is not None
    assert len(paper.abstract) == 1200
    assert len(paper.evidence[0].quote) == 300


def test_parse_sup_empty_authors_and_metadata() -> None:
    payload = {
        "data": {
            "sup_list": [
                {
                    "id": 9,
                    "title": "Mapped Paper",
                    "authors": None,
                    "journal_name": "Journal of Tests",
                    "publication_date": "2023-04",
                    "cited_by_count": 12,
                    "url": "https://example.com/paper",
                    "evidences": [],
                }
            ]
        }
    }
    paper = parse_sup(payload)[0]
    assert paper.authors == []
    assert paper.venue == "Journal of Tests"
    assert paper.year == "2023"
    assert paper.url == "https://example.com/paper"
    assert paper.cited_by == 12


def test_parse_sub_questions() -> None:
    payload = json.loads((FIXTURES / "academic_subq.json").read_text(encoding="utf-8"))
    sub_questions = parse_sub_questions(payload)
    assert len(sub_questions) == 8
    for question in sub_questions:
        assert 1 <= len(question.papers) <= 4
        titles = [paper.title for paper in question.papers]
        assert len(set(titles)) == len(titles)
        urls = [paper.url for paper in question.papers if paper.url is not None]
        assert len(set(urls)) == len(urls)
    assert sub_questions[0].question
    assert sub_questions[0].papers[0].title


def test_parse_sub_questions_caps_at_eight() -> None:
    payload = {
        "data": {
            "sub_queries": [
                {
                    "query": f"q{index}",
                    "docs": [
                        {
                            "title": f"Paper {index}",
                            "url": f"https://example.com/paper-{index}",
                        }
                    ],
                }
                for index in range(9)
            ]
        }
    }
    sub_questions = parse_sub_questions(payload)
    assert len(sub_questions) == 8
    assert [question.question for question in sub_questions] == [f"q{i}" for i in range(8)]


def test_parse_sub_questions_year_sentinel() -> None:
    payload = {
        "data": {
            "sub_queries": [
                {
                    "query": "q",
                    "docs": [
                        {
                            "title": "Dated Paper",
                            "url": "https://example.com/dated",
                            "year": 0,
                            "publication_date": "2024-05",
                        },
                        {
                            "title": "Undated Paper",
                            "url": "https://example.com/undated",
                            "year": 0,
                        },
                    ],
                }
            ]
        }
    }
    papers = parse_sub_questions(payload)[0].papers
    assert papers[0].year == "2024"
    assert papers[1].year is None


def test_parse_sub_questions_dedupes_arxiv_variants() -> None:
    payload = {
        "data": {
            "sub_queries": [
                {
                    "query": "q",
                    "docs": [
                        {
                            "title": "Variant One",
                            "url": "https://arxiv.org/html/2406.14319v1",
                        },
                        {
                            "title": "Variant Two",
                            "url": "https://arxiv.org/pdf/2406.14319v1",
                        },
                    ],
                }
            ]
        }
    }
    papers = parse_sub_questions(payload)[0].papers
    assert len(papers) == 1
    assert papers[0].title == "Variant One"


def test_parse_sub_questions_dedupes_arxiv_versions() -> None:
    payload = {
        "data": {
            "sub_queries": [
                {
                    "query": "q",
                    "docs": [
                        {
                            "title": "Versioned Paper",
                            "url": "https://arxiv.org/abs/2609.13166v1",
                        },
                        {
                            "title": "Unversioned Paper",
                            "url": "https://arxiv.org/html/2609.13166",
                        },
                    ],
                }
            ]
        }
    }
    papers = parse_sub_questions(payload)[0].papers
    assert len(papers) == 1
    assert papers[0].title == "Versioned Paper"


def test_parse_sub_questions_dedupes_publisher_dois() -> None:
    payload = {
        "data": {
            "sub_queries": [
                {
                    "query": "q",
                    "docs": [
                        {
                            "title": "Full DOI",
                            "url": "https://dl.acm.org/doi/full/10.1145/3775043.3775047",
                        },
                        {
                            "title": "Bare DOI",
                            "url": "https://dl.acm.org/doi/10.1145/3775043.3775047",
                        },
                        {
                            "title": "Resolver DOI",
                            "url": "https://doi.org/10.1145/3775043.3775047",
                        },
                    ],
                }
            ]
        }
    }
    papers = parse_sub_questions(payload)[0].papers
    assert len(papers) == 1
    assert papers[0].title == "Full DOI"


def test_parse_sub_questions_rejects_url_less_docs() -> None:
    payload = {
        "data": {
            "sub_queries": [
                {
                    "query": "q",
                    "docs": [
                        {"title": "Shadowing Paper", "abstract_short": "no url"},
                        {"title": "Shadowing Paper", "url": "https://example.com/paper"},
                    ],
                }
            ]
        }
    }
    with pytest.raises(UpstreamParseError, match="url"):
        parse_sub_questions(payload)


def test_parse_sub_questions_truncates_abstract_short() -> None:
    payload = {
        "data": {
            "sub_queries": [
                {
                    "query": "q",
                    "docs": [
                        {
                            "title": "Long Abstract",
                            "url": "https://example.com/long",
                            "abstract_short": "A" * 400,
                        }
                    ],
                }
            ]
        }
    }
    papers = parse_sub_questions(payload)[0].papers
    assert papers[0].abstract_short is not None
    assert len(papers[0].abstract_short) == 300


def test_parse_summary_frame() -> None:
    payload = {
        "data": {
            "steps": [{"step_text": "Part one."}],
            "next_frame_id": 1,
            "finish_reason": "",
            "figures": [],
        }
    }
    text, next_frame, finished = parse_summary_frame(payload)
    assert text == "Part one."
    assert next_frame == 1
    assert finished is False

    final = {
        "data": {
            "steps": [{"step_text": "Part two."}],
            "next_frame_id": -1,
            "finish_reason": "stop",
        }
    }
    text, next_frame, finished = parse_summary_frame(final)
    assert text == "Part two."
    assert finished is True


def test_parse_summary_frame_finish_conditions() -> None:
    text, next_frame, finished = parse_summary_frame(
        {
            "data": {
                "steps": [{"step_text": "Done."}],
                "next_frame_id": 2,
                "finish_reason": "stop",
            }
        }
    )
    assert text == "Done."
    assert next_frame == 2
    assert finished is True

    _, next_frame, finished = parse_summary_frame(
        {"data": {"steps": [{"step_text": "Done."}], "next_frame_id": 0, "finish_reason": ""}}
    )
    assert next_frame == 0
    assert finished is True

    with pytest.raises(UpstreamParseError, match="next_frame_id"):
        parse_summary_frame({"data": {"steps": [], "next_frame_id": True, "finish_reason": ""}})


def test_check_payload_errors() -> None:
    for payload in ({"code": 1}, {"status": {"code": 1}}, {"data": {"code": 1}}):
        with pytest.raises(UpstreamError):
            _check_payload(payload)


async def test_fetch_summary_no_progress_raises() -> None:
    client = FakeSummaryClient(
        [
            {
                "data": {
                    "steps": [{"step_text": "Partial."}],
                    "next_frame_id": 1,
                    "finish_reason": "",
                }
            }
        ]
    )
    session = AcademicSession(client, "q")  # type: ignore[arg-type]
    with pytest.raises(UpstreamParseError, match="frame"):
        await session.fetch_summary(timeout=5, poll_interval=0)


async def test_fetch_summary_api_error_does_not_return_partial_success() -> None:
    client = FakeSummaryClient(
        [
            {
                "data": {
                    "steps": [{"step_text": "First."}],
                    "next_frame_id": 1,
                    "finish_reason": "",
                }
            },
            {"code": 1, "msg": "err"},
        ]
    )
    session = AcademicSession(client, "q")  # type: ignore[arg-type]
    with pytest.raises(UpstreamError, match="Academic API error 1: err"):
        await session.fetch_summary(timeout=5, poll_interval=0)


async def test_fetch_summary_hard_timeout() -> None:
    session = AcademicSession(SlowSummaryClient(), "q")  # type: ignore[arg-type]
    started = time.monotonic()
    with pytest.raises(UpstreamTimeoutError, match="summary") as error:
        await session.fetch_summary(timeout=0.1)
    elapsed = time.monotonic() - started
    assert isinstance(error.value.__cause__, TimeoutError)
    assert elapsed < 0.4


async def test_fetch_summary_omits_figures() -> None:
    client = FakeSummaryClient(
        [
            {
                "data": {
                    "steps": [{"step_text": '<figure figure-id="fig-1"></figure>Text'}],
                    "next_frame_id": -1,
                    "finish_reason": "stop",
                }
            }
        ]
    )
    session = AcademicSession(client, "q")  # type: ignore[arg-type]
    summary, _, _, figures_omitted = await session.fetch_summary(timeout=5, poll_interval=0)
    assert "Text" in summary
    assert "figure" not in summary
    assert figures_omitted is True


async def test_fetch_summary_finished() -> None:
    client = FakeSummaryClient(
        [
            {
                "data": {
                    "steps": [{"step_text": "Done."}],
                    "next_frame_id": 5,
                    "finish_reason": "stop",
                }
            }
        ]
    )
    session = AcademicSession(client, "q")  # type: ignore[arg-type]
    summary, truncated, _, figures_omitted = await session.fetch_summary(timeout=5, poll_interval=0)
    assert summary == "Done."
    assert truncated is False
    assert figures_omitted is False


@pytest.mark.parametrize(
    "parser,key", [(parse_sup, "sup_list"), (parse_sub_questions, "sub_queries")]
)
@pytest.mark.parametrize("payload", [{}, {"data": None}, {"data": []}, {"data": {}}])
def test_academic_response_requires_data_and_result_list(parser, key, payload) -> None:
    with pytest.raises(UpstreamParseError):
        parser(payload)


@pytest.mark.parametrize(
    "parser,key", [(parse_sup, "sup_list"), (parse_sub_questions, "sub_queries")]
)
@pytest.mark.parametrize("value", [None, {}, "", 1])
def test_academic_response_rejects_wrong_result_list_type(parser, key, value) -> None:
    with pytest.raises(UpstreamParseError, match=key):
        parser({"data": {key: value}})


def test_explicit_empty_academic_results_are_valid() -> None:
    assert parse_sup({"data": {"sup_list": []}}) == []
    assert parse_sub_questions({"data": {"sub_queries": []}}) == []
    assert (
        parse_sub_questions({"data": {"sub_queries": [{"query": "q", "docs": []}]}})[0].papers == []
    )


@pytest.mark.parametrize(
    "item",
    [
        None,
        {},
        {"title": ""},
        {"title": "Paper"},
        {"title": ["Paper"], "url": "https://example.com/p"},
        {"title": "Paper", "url": 42},
    ],
)
def test_sup_rejects_invalid_paper(item) -> None:
    with pytest.raises(UpstreamParseError):
        parse_sup({"data": {"sup_list": [item]}})


@pytest.mark.parametrize(
    "item",
    [
        None,
        {},
        {"query": "q"},
        {"query": "q", "docs": {}},
        {"query": "q", "docs": [None]},
        {"query": "q", "docs": [{"url": "https://example.com/p"}]},
    ],
)
def test_sub_questions_reject_invalid_question_or_docs(item) -> None:
    with pytest.raises(UpstreamParseError):
        parse_sub_questions({"data": {"sub_queries": [item]}})


@pytest.mark.parametrize(
    "field,value",
    [
        ("authors", {}),
        ("authors", [1]),
        ("evidences", {}),
        ("evidences", [None]),
        ("journal_name", 12),
    ],
)
def test_sup_rejects_wrong_metadata_types(field, value) -> None:
    paper = {"title": "Paper", "url": "https://example.com/p", field: value}
    with pytest.raises(UpstreamParseError, match=field):
        parse_sup({"data": {"sup_list": [paper]}})


def test_sup_invalid_integer_preserves_conversion_cause() -> None:
    paper = {"title": "Paper", "url": "https://example.com/p", "id": "invalid"}
    with pytest.raises(UpstreamParseError, match="id") as error:
        parse_sup({"data": {"sup_list": [paper]}})
    assert isinstance(error.value.__cause__, ValueError)


@pytest.mark.parametrize(
    "method,key", [("fetch_sup", "sup_list"), ("fetch_sub_questions", "sub_queries")]
)
async def test_session_keeps_full_successful_response(method, key) -> None:
    payload = {"code": 0, "data": {key: [], "unmodeled": {"full": [1, 2, 3]}}, "trace": "trace-1"}
    session = AcademicSession(FakeSummaryClient([payload]), "q")  # type: ignore[arg-type]
    assert session.raw_sup is None
    assert session.raw_sub_questions is None
    assert await getattr(session, method)() == []
    raw = session.raw_sup if method == "fetch_sup" else session.raw_sub_questions
    assert raw == payload


@pytest.mark.parametrize("method", ["fetch_sup", "fetch_sub_questions"])
async def test_session_does_not_store_failed_api_response(method) -> None:
    session = AcademicSession(FakeSummaryClient([{"code": 1, "msg": "unavailable"}]), "q")  # type: ignore[arg-type]
    with pytest.raises(UpstreamError):
        await getattr(session, method)()
    assert session.raw_sup is None
    assert session.raw_sub_questions is None


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {},
        {"steps": []},
        {"steps": [], "next_frame_id": None},
        {"steps": [], "next_frame_id": "1"},
        {"steps": [], "next_frame_id": -2},
        {"steps": [], "next_frame_id": 1.5},
        {"steps": {}, "next_frame_id": -1},
        {"steps": [None], "next_frame_id": -1},
        {"steps": [{"step_text": 1}], "next_frame_id": -1},
        {"steps": [], "finish_reason": "unexpected"},
    ],
)
def test_summary_rejects_malformed_or_unknown_state(data) -> None:
    with pytest.raises(UpstreamParseError):
        parse_summary_frame({"data": data})


async def test_summary_explicit_empty_completion_is_success() -> None:
    client = FakeSummaryClient([{"data": {"steps": [], "finish_reason": "stop"}}])
    session = AcademicSession(client, "q")  # type: ignore[arg-type]
    assert await session.fetch_summary(timeout=1, poll_interval=0) == ("", False, 0, False)


async def test_summary_keeps_full_checked_frames() -> None:
    frames = [
        {"data": {"steps": [{"step_text": "First"}], "next_frame_id": 1}, "extra": [1]},
        {"data": {"steps": [], "next_frame_id": -1}, "extra": {"last": True}},
    ]
    session = AcademicSession(FakeSummaryClient(frames), "q")  # type: ignore[arg-type]
    assert session.raw_summary_frames == []
    await session.fetch_summary(timeout=1, poll_interval=0)
    assert session.raw_summary_frames == frames


async def test_summary_client_error_preserves_original_exception() -> None:
    expected = UpstreamTimeoutError("upstream frame timed out")

    class FailedClient:
        async def post_json(self, *args, **kwargs):
            raise expected

    session = AcademicSession(FailedClient(), "q")  # type: ignore[arg-type]
    with pytest.raises(UpstreamTimeoutError) as error:
        await session.fetch_summary(timeout=1)
    assert error.value is expected


async def test_summary_poll_deadline_raises_instead_of_returning_partial() -> None:
    client = FakeSummaryClient(
        [{"data": {"steps": [{"step_text": "Partial"}], "next_frame_id": 1}}]
    )
    session = AcademicSession(client, "q")  # type: ignore[arg-type]
    with pytest.raises(UpstreamTimeoutError, match="summary"):
        await session.fetch_summary(timeout=0.02, poll_interval=0.1)
