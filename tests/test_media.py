import json
from pathlib import Path

import pytest

from yuanbao_search_mcp.client import UpstreamParseError
from yuanbao_search_mcp.media import parse_image_results, parse_video_results
from yuanbao_search_mcp.parsers import extract_initial_cards


def flight(payload, *, text="", body=""):
    rows = "0:" + json.dumps(payload) + "\n"
    if text:
        rows += f"a:T{len(text.encode()):x},{text}"
    return body + "<script>self.__next_f.push([1," + json.dumps(rows) + "])</script>"


def image_page(items):
    return (
        "<script>window.__INITIAL_STATE__="
        + json.dumps({"searchList": {"searchList": items}})
        + ";</script>"
    )


def test_multibyte_flight_rows_and_literal_dollars():
    record = {"description": "$a", "price_label": "$$5"}
    assert extract_initial_cards(flight({"initialCards": [record]}, text="晴\n有云")) == [
        {"description": "晴\n有云", "price_label": "$5"}
    ]


def test_video_keeps_business_data_and_resolves_text():
    vm = {
        "title": "$a",
        "h5Url": "https://example.org/c",
        "authorName": "作者",
        "cardInfo": {"currentUrl": "request", "category": "news"},
    }
    card = {
        "cardName": "card-common/card_tab_weixin_video",
        "vm": vm,
        "item": {"jsonData": {"like_count": 0, "entranceid": "request", "publish_time": "date"}},
        "newField": [1],
    }
    (result,) = parse_video_results(
        flight([["$", "component", None, {"data": card}]], text="<em>视频</em>标题")
    )
    assert (result["title"], result["author"], result["like_count"]) == ("视频标题", "作者", 0)
    assert result["raw_card"]["newField"] == [1]
    assert result["raw_card"]["vm"]["cardInfo"] == {"category": "news"}
    assert "entranceid" not in result["raw_card"]["item"]["jsonData"]


def test_video_empty_page_requires_evidence():
    model = {"initialCards": [], "initialHasMore": False}
    content = '<div id="pc-search-results"><div class="result-card"><h2>抱歉，没有找到相关网页</h2></div></div>'
    assert parse_video_results(flight(model, body=content)) == []
    with pytest.raises(UpstreamParseError):
        parse_video_results(flight(model))
    with pytest.raises(UpstreamParseError):
        parse_video_results(flight({"cardName": "card-common/card_tab_weixin_video", "vm": {}}))


def test_image_search_preserves_metadata():
    fixture = Path(__file__).parent / "fixtures/media_image_state.json"
    (item,) = json.loads(fixture.read_text())["searchList"]["searchList"]
    (result,) = parse_image_results(image_page([{**item, "antiBatch": {"token": "test"}}]))
    assert result["original_url"] == item["oriPicUrl"]
    assert result["width"] == 1024
    assert result["raw_item"] == item
    assert parse_image_results(image_page([])) == []


@pytest.mark.parametrize(
    "html", ["<html></html>", image_page({}), image_page([{}]), image_page([None])]
)
def test_bad_image_state_is_not_empty_success(html):
    with pytest.raises(UpstreamParseError):
        parse_image_results(html)
