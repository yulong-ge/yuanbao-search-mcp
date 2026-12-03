"""Academic search session and response parsing."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from urllib.parse import quote, urlparse

from .client import (
    HttpClient,
    UpstreamBlockedError,
    UpstreamError,
    UpstreamParseError,
    UpstreamTimeoutError,
)
from .models import AcademicDoc, AcademicEvidence, AcademicPaper, AcademicSubQuestion
from .parsers import (
    _FIGURE_RE,
    clean_text,
    extract_year,
    is_blocked_page,
    truncate,
)

_SESSION_RE = re.compile(r'sessionId\\?"\s*:\s*\\?"([0-9a-f-]{36})', re.I)
_UUID_RE = re.compile(r'uuid\\?"\s*:\s*\\?"([0-9a-f-]{36})', re.I)
_ARXIV_PATH_RE = re.compile(r"(?:abs|pdf|html)/(.+?)(?:\.pdf)?$", re.I)
_ARXIV_VERSION_RE = re.compile(r"v\d+$", re.I)
_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s?#]+")

ACADEMIC_PAGE = "https://so.qq.com/isearch"
SUBQ_URL = "https://lizhiassistant.search.qq.com/vertical_hub/academic/search_for_subq"
FRAME_URL = "https://lizhiassistant.search.qq.com/academic_agent/frame_get"


def extract_session_id(html: str) -> str:
    match = _SESSION_RE.search(html) or _UUID_RE.search(html)
    if not match:
        raise UpstreamParseError("Could not create an academic session")
    return match.group(1)


def _check_payload(payload: dict[str, Any]) -> None:
    _mapping(payload, "response")
    code = payload.get("code")
    if code not in (None, 0):
        raise UpstreamError(f"Academic API error {code}: {payload.get('msg') or 'unknown'}")
    status = payload.get("status")
    if isinstance(status, dict) and status.get("code") not in (None, 0):
        raise UpstreamError(
            f"Academic API error {status.get('code')}: {status.get('msg') or 'unknown'}"
        )
    data = payload.get("data")
    if isinstance(data, dict) and data.get("code") not in (None, 0):
        raise UpstreamError(
            f"Academic API error {data.get('code')}: {data.get('msg') or 'unknown'}"
        )


def _normalized_url_key(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/")
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{host}{path}{query}"


def _dedupe_keys(title: str, url: str | None) -> set[str]:
    keys = {f"title:{title.casefold()}"}
    if not url:
        return keys
    normalized = _normalized_url_key(url)
    if normalized is None:
        return keys
    keys.add(f"url:{normalized}")
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/")
    if host == "arxiv.org":
        match = _ARXIV_PATH_RE.match(path.lstrip("/"))
        if match:
            ident = _ARXIV_VERSION_RE.sub("", match.group(1))
            if ident:
                keys.add(f"arxiv:{ident.lower()}")
    doi_match = _DOI_RE.search(parsed.path or url)
    if doi_match:
        doi = doi_match.group(0).rstrip(".,;)]").lower()
        if doi:
            keys.add(f"doi:{doi}")
    return keys


def _sub_question_year(doc: dict[str, Any]) -> str | None:
    year = doc.get("year")
    if isinstance(year, bool):
        year = None
    if isinstance(year, int):
        if year > 0:
            return str(year)
    elif isinstance(year, str):
        text = year.strip()
        if text.isdigit() and int(text) > 0:
            return text
    publication_date = doc.get("publication_date")
    return extract_year(publication_date if isinstance(publication_date, str) else None)


def _mapping(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise UpstreamParseError(f"Academic {path} must be an object")
    return value


def _required_list(parent: dict[str, Any], key: str, path: str) -> list[Any]:
    if key not in parent or not isinstance(parent[key], list):
        raise UpstreamParseError(f"Academic {path}.{key} must be a list")
    return parent[key]


def _data(payload: dict[str, Any]) -> dict[str, Any]:
    return _mapping(_mapping(payload, "response").get("data"), "data")


def _optional_text(value: Any, path: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise UpstreamParseError(f"Academic {path} must be a string or null")
    return clean_text(value)


def _required_text(value: Any, path: str) -> str:
    text = _optional_text(value, path)
    if not text:
        raise UpstreamParseError(f"Academic {path} must be a non-empty string")
    return text


def _optional_integer(value: Any, path: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise UpstreamParseError(f"Academic {path} must be an integer")
    try:
        return int(value)
    except ValueError as exc:
        raise UpstreamParseError(f"Academic {path} must be an integer") from exc


def parse_sup(payload: dict[str, Any]) -> list[AcademicPaper]:
    items = _required_list(_data(payload), "sup_list", "data")
    papers: list[AcademicPaper] = []
    seen: set[str] = set()
    for index, value in enumerate(items):
        path = f"data.sup_list[{index}]"
        item = _mapping(value, path)
        title = _required_text(item.get("title"), f"{path}.title")
        url = _required_text(item.get("url"), f"{path}.url")
        authors = item.get("authors")
        if authors is None:
            authors = []
        if isinstance(authors, str):
            authors = [authors]
        if not isinstance(authors, list):
            raise UpstreamParseError(f"Academic {path}.authors must be a list or string")
        authors = [
            _required_text(author, f"{path}.authors[{number}]")
            for number, author in enumerate(authors)
        ]

        evidence: list[AcademicEvidence] = []
        entries = item.get("evidences", [])
        if not isinstance(entries, list):
            raise UpstreamParseError(f"Academic {path}.evidences must be a list")
        for number, value in enumerate(entries):
            entry_path = f"{path}.evidences[{number}]"
            entry = _mapping(value, entry_path)
            quote = _required_text(entry.get("quote"), f"{entry_path}.quote")
            quote_number = _optional_integer(
                entry.get("quote_number"), f"{entry_path}.quote_number"
            )
            if quote_number is None:
                raise UpstreamParseError(f"Academic {entry_path}.quote_number is required")
            evidence.append(
                AcademicEvidence(
                    quote_number=quote_number,
                    quote=truncate(quote, 300)[0] or "",
                )
            )

        abstract, abstract_truncated = truncate(
            _optional_text(item.get("abstract"), f"{path}.abstract"), 1200
        )
        paper = AcademicPaper(
            citation_id=_optional_integer(item.get("id"), f"{path}.id"),
            title=title,
            authors=authors,
            venue=_optional_text(item.get("journal_name"), f"{path}.journal_name"),
            year=extract_year(
                _optional_text(item.get("publication_date"), f"{path}.publication_date")
            ),
            cited_by=_optional_integer(item.get("cited_by_count"), f"{path}.cited_by_count"),
            url=url,
            abstract=abstract,
            abstract_truncated=abstract_truncated,
            evidence=evidence[:2],
        )
        key = title.casefold()
        if key not in seen:
            seen.add(key)
            papers.append(paper)
    return papers


def parse_sub_questions(payload: dict[str, Any]) -> list[AcademicSubQuestion]:
    items = _required_list(_data(payload), "sub_queries", "data")
    result: list[AcademicSubQuestion] = []
    for index, value in enumerate(items):
        path = f"data.sub_queries[{index}]"
        item = _mapping(value, path)
        display_title = _optional_text(item.get("display_title"), f"{path}.display_title")
        query = _optional_text(item.get("query"), f"{path}.query")
        question = display_title or query
        if not question:
            raise UpstreamParseError(f"Academic {path} requires display_title or query")
        papers: list[AcademicDoc] = []
        seen: set[str] = set()
        for number, value in enumerate(_required_list(item, "docs", path)):
            doc_path = f"{path}.docs[{number}]"
            doc = _mapping(value, doc_path)
            title = _required_text(doc.get("title"), f"{doc_path}.title")
            url = _required_text(doc.get("url"), f"{doc_path}.url")
            short = _optional_text(doc.get("abstract_short"), f"{doc_path}.abstract_short")
            full = _optional_text(doc.get("abstract"), f"{doc_path}.abstract")
            venue = _optional_text(doc.get("journal_name"), f"{doc_path}.journal_name")
            show_name = _optional_text(doc.get("show_name"), f"{doc_path}.show_name")
            _optional_text(doc.get("publication_date"), f"{doc_path}.publication_date")
            _optional_integer(doc.get("year"), f"{doc_path}.year")
            keys = _dedupe_keys(title, url)
            if keys & seen:
                continue
            seen.update(keys)
            abstract, _ = truncate(short or full, 300)
            papers.append(
                AcademicDoc(
                    title=title,
                    venue=venue or show_name,
                    year=_sub_question_year(doc),
                    url=url,
                    abstract_short=abstract,
                )
            )
        result.append(AcademicSubQuestion(question=question, papers=papers[:4]))
    return result[:8]


def parse_summary_frame(payload: dict[str, Any]) -> tuple[str, int | None, bool]:
    data = _data(payload)
    steps = _required_list(data, "steps", "data")
    texts = []
    for index, value in enumerate(steps):
        step = _mapping(value, f"data.steps[{index}]")
        if not isinstance(step.get("step_text"), str):
            raise UpstreamParseError(f"Academic data.steps[{index}].step_text must be a string")
        if step["step_text"]:
            texts.append(step["step_text"])
    text = "\n".join(texts)
    reason = data.get("finish_reason", "")
    if reason not in ("", "stop"):
        raise UpstreamParseError("Academic data.finish_reason is not a recognized summary state")
    next_frame = data.get("next_frame_id")
    if "next_frame_id" in data:
        if type(next_frame) is not int or next_frame < -1:
            raise UpstreamParseError(
                "Academic data.next_frame_id must be -1, 0, or a positive integer"
            )
    elif reason != "stop":
        raise UpstreamParseError("Academic summary has neither next_frame_id nor an explicit stop")
    finished = reason == "stop" or next_frame in (-1, 0)
    return text, next_frame, finished


class AcademicSession:
    def __init__(self, client: HttpClient, query: str) -> None:
        self._client = client
        self.query = query
        self.session_id = ""
        self.page_url = f"{ACADEMIC_PAGE}?query={quote(query)}&tab=xueshu"
        self.raw_sup: dict[str, Any] | None = None
        self.raw_sub_questions: dict[str, Any] | None = None
        self.raw_summary_frames: list[dict[str, Any]] = []

    def _headers(self) -> dict[str, str]:
        return {
            "origin": "https://so.qq.com",
            "referer": self.page_url,
            "accept": "application/json, text/plain, */*",
            "content-type": "application/json",
        }

    async def create(self) -> str:
        html = await self._client.get(
            ACADEMIC_PAGE,
            params={"query": self.query, "tab": "xueshu"},
        )
        if is_blocked_page(html, require_missing="sessionId"):
            raise UpstreamBlockedError("Yuanbao returned an anti-crawl page")
        self.session_id = extract_session_id(html)
        return self.session_id

    async def fetch_sub_questions(self) -> list[AcademicSubQuestion]:
        payload = await self._client.post_json(
            SUBQ_URL,
            {
                "query": self.query,
                "uuid": self.session_id,
                "guid": "",
                "session_id": self.session_id,
            },
            headers=self._headers(),
        )
        _check_payload(payload)
        result = parse_sub_questions(payload)
        self.raw_sub_questions = payload
        return result

    async def fetch_sup(self) -> list[AcademicPaper]:
        payload = await self._client.post_json(
            FRAME_URL,
            {"session_id": self.session_id, "get_sup": 1, "pass_through": ""},
            headers=self._headers(),
            timeout=60.0,
        )
        _check_payload(payload)
        result = parse_sup(payload)
        self.raw_sup = payload
        return result

    async def fetch_summary(
        self,
        timeout: float,
        poll_interval: float = 0.1,
    ) -> tuple[str, bool, int, bool]:
        deadline = time.monotonic() + timeout
        frame = 0
        chunks: list[str] = []
        figures_omitted = False

        while time.monotonic() < deadline:
            remaining = max(0.01, deadline - time.monotonic())
            try:
                payload = await asyncio.wait_for(
                    self._client.post_json(
                        FRAME_URL,
                        {"session_id": self.session_id, "frame_id": frame, "pass_through": ""},
                        headers=self._headers(),
                        rate_limit=False,
                        timeout=min(remaining, 30.0),
                    ),
                    timeout=remaining,
                )
            except TimeoutError as exc:
                raise UpstreamTimeoutError(
                    f"Academic summary timed out after {timeout:g}s at frame {frame}"
                ) from exc
            _check_payload(payload)
            text, next_frame, finished = parse_summary_frame(payload)
            self.raw_summary_frames.append(payload)
            if text:
                if _FIGURE_RE.search(text):
                    figures_omitted = True
                text = _FIGURE_RE.sub("", text).strip()
                if text:
                    chunks.append(text)
            if finished:
                break
            if next_frame is None or next_frame <= frame:
                raise UpstreamParseError(
                    f"Academic summary frame did not advance: requested {frame}, next {next_frame}"
                )
            frame = next_frame
            if poll_interval > 0:
                sleep_for = max(0.0, min(poll_interval, deadline - time.monotonic()))
                if sleep_for > 0:
                    await asyncio.sleep(sleep_for)
        else:
            raise UpstreamTimeoutError(
                f"Academic summary timed out after {timeout:g}s at frame {frame}"
            )

        summary = "\n\n".join(chunks)
        return summary, False, len(summary), figures_omitted
