from datetime import date
from pathlib import Path

import pytest

from yuanbao_search_mcp.client import UpstreamParseError
from yuanbao_search_mcp.parsers import (
    extract_initial_cards,
    is_blocked_page,
    parse_date,
    parse_weixin_cards,
    strip_highlight,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_strip_highlight() -> None:
    assert strip_highlight("递归\ue40a自进化\ue40b") == "递归自进化"


def test_parse_date() -> None:
    assert parse_date("2026-11-12") == date(2026, 11, 12)
    assert parse_date("2026/11/12 08:30:00") == date(2026, 11, 12)
    assert parse_date("") is None
    assert parse_date("not a date") is None


def test_extract_weixin_cards() -> None:
    html = (FIXTURES / "weixin_search.html").read_text(encoding="utf-8")
    cards = extract_initial_cards(html)
    assert len(cards) >= 20

    articles = parse_weixin_cards(cards)
    # The recorded fixture contains 26 WeChat cards (the brief said 28).
    assert len(articles) == 26
    assert articles[0].account == "词元潮汐"
    assert "自进化" in articles[0].title
    assert articles[0].url.startswith("https://mp.weixin.qq.com/")
    assert "\ue40a" not in articles[0].title
    assert "\ue40b" not in (articles[0].summary or "")


def test_weixin_cards_deduplicate() -> None:
    html = (FIXTURES / "weixin_search.html").read_text(encoding="utf-8")
    cards = extract_initial_cards(html)
    articles = parse_weixin_cards(cards + cards)
    assert len(articles) == 26


def test_extract_initial_cards_without_marker_raises() -> None:
    with pytest.raises(UpstreamParseError, match="initialCards"):
        extract_initial_cards("<html><body>no cards here</body></html>")


def test_extract_initial_cards_explicit_empty_list() -> None:
    assert extract_initial_cards('{"initialCards": []}') == []


def test_detect_yuanbao_captcha_form() -> None:
    html = """
    <html><body>
      <p>此验证码用于确认这些请求是您的正常行为而不是自动程序发出的，需要您协助验证。</p>
      <form name="authform" method="POST" id="seccodeForm" action="/">
        <div id="seccodeInput"></div>
      </form>
      <script src="https://captcha.gtimg.com/TCaptcha.js"></script>
    </body></html>
    """
    assert is_blocked_page(html, require_missing="initialCards")


@pytest.mark.parametrize(
    "html",
    [
        '<html><body>文章讨论验证码、seccodeForm 和 seccodeInput。</body></html>',
        '<html><body>&lt;form id="seccodeForm"&gt;验证码示例&lt;/form&gt;</body></html>',
        '<html><body><script src="https://captcha.gtimg.com/TCaptcha.js"></script></body></html>',
    ],
)
def test_captcha_mentions_are_not_challenge_pages(html: str) -> None:
    assert not is_blocked_page(html, require_missing="initialCards")


def test_extract_initial_cards_malformed_payload_raises() -> None:
    with pytest.raises(UpstreamParseError):
        extract_initial_cards('{"initialCards": [}')


def test_extract_initial_cards_rejects_non_dict_cards() -> None:
    with pytest.raises(UpstreamParseError, match="non-object"):
        extract_initial_cards('{"initialCards": [{"data": {}}, "junk", 42]}')
