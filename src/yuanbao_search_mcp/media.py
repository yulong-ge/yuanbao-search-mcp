"""Extract public image and WeChat Channels metadata from server-rendered pages."""

from __future__ import annotations

import json
import re
from typing import Any

from bs4 import BeautifulSoup

from .cards import sanitize_business_data
from .client import UpstreamParseError
from .flight import objects, read_rows, resolve_text
from .parsers import clean_text, extract_next_payload

_VIDEO = "card-common/card_tab_weixin_video"


def _field(record: dict, key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise UpstreamParseError(f"Missing or invalid media field {key}")
    return value


def parse_image_results(html: str) -> list[dict[str, Any]]:
    marker = re.search(r"window\.__INITIAL_STATE__\s*=\s*", html)
    if not marker:
        raise UpstreamParseError("Missing image search state")
    try:
        state, _ = json.JSONDecoder().raw_decode(html, marker.end())
        items = state["searchList"]["searchList"]
    except (ValueError, KeyError, TypeError) as exc:
        raise UpstreamParseError("Invalid image searchList.searchList") from exc
    if not isinstance(items, list):
        raise UpstreamParseError("Image searchList.searchList must be an array")
    results = []
    for item in items:
        if not isinstance(item, dict):
            raise UpstreamParseError("Image result must be an object")
        result = {
            "original_url": _field(item, "oriPicUrl"),
            "raw_item": sanitize_business_data(item),
        }
        for key, alias in [
            ("title", "title"),
            ("thumbUrl", "thumbnail_url"),
            ("url", "source_url"),
            ("width", "width"),
            ("height", "height"),
        ]:
            if key in item:
                result[alias] = item[key]
        results.append(result)
    return results


def parse_video_results(html: str) -> list[dict[str, Any]]:
    payload = extract_next_payload(html)
    if not re.match(r"[0-9a-f]*:", payload):
        raise UpstreamParseError("Missing video search Flight data")
    models, strings = read_rows(payload)
    results = []
    empty_page = False
    for node in objects(models):
        if node.get("initialCards") == [] and node.get("initialHasMore") is False:
            empty_page = True
        if node.get("cardName") != _VIDEO:
            continue
        card = sanitize_business_data(resolve_text(node, strings))
        vm = card.get("vm")
        item = card.get("item")
        if not isinstance(vm, dict) or not isinstance(item, dict):
            raise UpstreamParseError("Video card requires vm and item objects")
        details = item.get("jsonData", {})
        if not isinstance(details, dict):
            raise UpstreamParseError("Video item.jsonData must be an object")
        result = {
            "source_url": _field(vm, "h5Url"),
            "title": clean_text(_field(vm, "title")),
            "raw_card": card,
        }
        for key, alias in [
            ("cover", "thumbnail_url"),
            ("duration", "duration"),
            ("authorName", "author"),
            ("publishTime", "publish_time"),
        ]:
            if key in vm:
                result[alias] = vm[key]
        for key, alias in [("publish_time", "publish_timestamp"), ("like_count", "like_count")]:
            if key in details:
                result[alias] = details[key]
        results.append(result)
    if not results:
        soup = BeautifulSoup(html, "lxml")
        heading = soup.select_one("#pc-search-results .result-card h2")
        if not (empty_page and heading and "没有找到相关网页" in heading.get_text()):
            raise UpstreamParseError("Neither video cards nor an explicit empty page was found")
    return results
