import asyncio
import json

import httpx
import pytest
import respx

from yuanbao_search_mcp.client import UpstreamBlockedError
from yuanbao_search_mcp.service import YuanbaoService

CAPTCHA = '<form id="seccodeForm"><div id="seccodeInput"></div></form><script src="https://captcha.gtimg.com/TCaptcha.js"></script>'
PAGE = json.dumps(
    {"initialCards": [{"data": {"cardName": "card-common/card10539", "vm": {"calcExp": "2+3"}}}]}
)


@respx.mock
async def test_same_page_across_tools_and_concurrent_views_fetches_once(settings):
    service = YuanbaoService(settings.model_copy(update={"cache_ttl": 60}))
    route = respx.get("https://so.qq.com/isearch").mock(return_value=httpx.Response(200, text=PAGE))
    try:
        web, raw, calc = await asyncio.gather(
            service.search_web("2+3", include_cards=True),
            service.search_cards("2+3"),
            service.search_structured("2+3", "calculator"),
        )
        assert raw.cards == web.cards
        assert calc.results[0]["expression"] == "2+3"
        assert route.call_count == 1
    finally:
        await service.aclose()


@respx.mock
async def test_challenge_stops_new_searches_across_clients_but_keeps_cached_results(
    settings, tmp_path
):
    settings = settings.model_copy(
        update={"cache_ttl": 60, "search_budget_file": tmp_path / "budget.sqlite3"}
    )
    a, b = YuanbaoService(settings), YuanbaoService(settings)
    route = respx.get("https://so.qq.com/isearch").mock(
        side_effect=[
            httpx.Response(200, text=PAGE),
            httpx.Response(200, text=CAPTCHA),
            httpx.Response(200, text=PAGE),
        ]
    )
    try:
        await a.search_cards("2+3")
        with pytest.raises(UpstreamBlockedError):
            await b.search_cards("blocked")
        known = await a.search_structured("2+3", "calculator")
        assert known.count == 1
        with pytest.raises(UpstreamBlockedError, match="cooldown"):
            await a.search_weixin("different")
        assert route.call_count == 2
    finally:
        await asyncio.gather(a.aclose(), b.aclose())


@respx.mock
async def test_image_limits_and_raw_view_share_successful_page(settings):
    service = YuanbaoService(settings.model_copy(update={"cache_ttl": 60}))
    items = [{"oriPicUrl": f"https://example.org/{i}", "title": "请输入验证码"} for i in range(3)]
    payload = json.dumps({"searchList": {"searchList": items}}, ensure_ascii=False)
    html = f"<script>window.__INITIAL_STATE__={payload};</script>"
    route = respx.get("https://so.qq.com/ipics").mock(return_value=httpx.Response(200, text=html))
    try:
        short = await service.search_images("验证码", limit=1)
        full = await service.search_images("验证码", limit=3, include_raw=True)
        assert short.count == 1
        assert full.results[2]["raw_item"] == items[2]
        assert route.call_count == 1
    finally:
        await service.aclose()


@pytest.mark.parametrize("status", [429, 503])
@respx.mock
async def test_server_wait_is_respected_until_expiry_and_failure_is_not_cached(
    settings, monkeypatch, status
):
    from yuanbao_search_mcp import search_access

    now = 100.0
    monkeypatch.setattr(search_access, "time", lambda: now)
    service = YuanbaoService(settings.model_copy(update={"cache_ttl": 60, "max_retries": 2}))
    route = respx.get("https://so.qq.com/isearch").mock(
        side_effect=[
            httpx.Response(status, headers={"Retry-After": "301"}),
            httpx.Response(200, text=PAGE),
        ]
    )
    try:
        with pytest.raises(UpstreamBlockedError, match=rf"HTTP {status}.*301s") as exc:
            await service.search_cards("2+3")
        assert "https://so.qq.com/isearch?query=2%2B3&tab=all" in str(exc.value)
        now += 300
        with pytest.raises(UpstreamBlockedError, match="1s remaining"):
            await service.search_cards("2+3")
        assert route.call_count == 1
        now += 1
        assert (await service.search_cards("2+3")).count == 1
        assert route.call_count == 2
    finally:
        await service.aclose()


async def test_search_interval_is_shared_across_servers(settings, tmp_path):
    import time

    from yuanbao_search_mcp.search_access import SearchBudget

    path = tmp_path / "timing.sqlite3"
    a, b = SearchBudget(0.1, path), SearchBudget(0.1, path)
    start = time.monotonic()
    await asyncio.gather(a.wait(), b.wait())
    assert time.monotonic() - start >= 0.095
