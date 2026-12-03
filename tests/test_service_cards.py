import json
from unittest.mock import AsyncMock

import pytest

from yuanbao_search_mcp.client import UpstreamError, UpstreamParseError
from yuanbao_search_mcp.service import YuanbaoService


async def test_page_and_dedicated_views_share_business_values(settings, monkeypatch):
    known = {"data": {"cardName": "card-common/card10539", "vm": {"calcExp": "2+3", "extra": 7}}}
    unknown = {"cardName": "future/card", "fields": {"new": 0, "antiBatch": "temporary"}}
    service = YuanbaoService(settings)
    get = AsyncMock(return_value=json.dumps({"initialCards": [known, unknown]}))
    monkeypatch.setattr(service.http, "get", get)
    try:
        page = await service.search_cards("2+3")
        assert page.count == 2
        assert page.cards[1]["fields"] == {"new": 0}
        concise = await service.search_structured("2+3", "calculator")
        assert concise.results == page.parsed["calculator"]
        assert "raw_card" not in concise.results[0]
        full = await service.search_structured("2+3", "calculator", include_raw=True)
        assert full.results[0]["raw_card"] == known
        assert full.results[0]["expression"] == "2+3"
        with pytest.raises(UpstreamError, match="no weather data card"):
            await service.search_structured("2+3", "weather")
    finally:
        await service.aclose()


async def test_malformed_known_card_is_only_available_in_explicit_raw_view(settings, monkeypatch):
    bad = {"data": {"cardName": "card-common/card10539", "vm": {}}}
    service = YuanbaoService(settings)
    monkeypatch.setattr(
        service.http, "get", AsyncMock(return_value=json.dumps({"initialCards": [bad]}))
    )
    try:
        with pytest.raises(UpstreamParseError, match="calcExp"):
            await service.search_cards("2+3")
        raw = await service.search_cards("2+3", normalize=False)
        assert raw.cards == [bad]
        assert raw.parsed == {}
    finally:
        await service.aclose()
