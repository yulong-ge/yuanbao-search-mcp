"""High-level operations exposed by the MCP tools."""

from __future__ import annotations

import asyncio
from datetime import date
from urllib.parse import urlencode, urlparse

from .academic import AcademicSession
from .cards import (
    card_type,
    parse_calculator_cards,
    parse_encyclopedia_cards,
    parse_exchange_rate_cards,
    parse_market_cards,
    parse_oil_cards,
    parse_stock_cards,
    parse_weather_cards,
    sanitize_business_data,
)
from .client import (
    ArticleUnavailableError,
    HttpClient,
    TTLCache,
    UpstreamError,
)
from .config import WECHAT_USER_AGENT, Settings
from .media import parse_image_results, parse_video_results
from .models import (
    AcademicSearchResult,
    ArticleResult,
    CardSearchResult,
    MediaSearchResult,
    SearchTab,
    StructuredSearchResult,
    WebResult,
    WebSearchResult,
    WeixinArticle,
    WeixinSearchResult,
)
from .parsers import (
    extract_initial_cards,
    has_article_content,
    is_article_error_page,
    is_blocked_page,
    normalize_url,
    parse_date,
    parse_web_cards,
    parse_weixin_article,
    parse_weixin_cards,
)

CARD_PARSERS = {
    "weather": parse_weather_cards,
    "stock": parse_stock_cards,
    "exchange_rate": parse_exchange_rate_cards,
    "market": parse_market_cards,
    "oil": parse_oil_cards,
    "calculator": parse_calculator_cards,
    "encyclopedia": parse_encyclopedia_cards,
}

# The raw view retains complete cards; leave duplicate payloads and chart series out
# of the default tool response so ordinary quotes fit an agent's context window.
def _concise(rows: list[dict]) -> list[dict]:
    bulky = {"raw_card", "raw_quote", "raw_item", "charts"}
    return [{key: value for key, value in row.items() if key not in bulky} for row in rows]


def filter_by_days(
    items: list[WeixinArticle] | list[WebResult],
    days: int,
    today: date | None = None,
) -> tuple[list[WeixinArticle] | list[WebResult], int]:
    """Keep items from the last N calendar days including today.

    Undated items are kept and flagged with ``date_unknown=True``; the second
    return value is the number of such items.
    """
    cutoff = (today or date.today()).toordinal() - (days - 1)
    kept = []
    undated = 0
    for item in items:
        parsed = (
            parse_date(item.publish_time)
            if isinstance(item, WeixinArticle)
            else parse_date(item.date)
        )
        if parsed is None:
            item.date_unknown = True
            undated += 1
            kept.append(item)
        elif parsed.toordinal() >= cutoff:
            kept.append(item)
    return kept, undated


def sort_by_date(
    items: list[WeixinArticle] | list[WebResult],
) -> list[WeixinArticle] | list[WebResult]:
    def key(item: WeixinArticle | WebResult) -> tuple[int, int]:
        parsed = (
            parse_date(item.publish_time)
            if isinstance(item, WeixinArticle)
            else parse_date(item.date)
        )
        return (0 if parsed else 1, -(parsed.toordinal() if parsed else 0))

    return sorted(items, key=key)


class YuanbaoService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.http = HttpClient(settings)
        self._search_cache: TTLCache[list[dict]] = TTLCache(settings.cache_ttl, maxsize=32)
        self._search_lock = asyncio.Lock()
        self._article_cache: TTLCache[ArticleResult] = TTLCache(settings.article_cache_ttl)
        self._academic_cache: TTLCache[AcademicSearchResult] = TTLCache(
            settings.academic_cache_ttl
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _search_records(self, query: str, tab: str) -> list[dict]:
        params = {"query": query}
        if tab == "images":
            url = "https://so.qq.com/ipics"
        else:
            url = "https://so.qq.com/isearch"
            params["tab"] = tab
        key = url + "?" + urlencode(params)
        records = self._search_cache.get(key)
        if records is not None:
            return records
        async with self._search_lock:
            records = self._search_cache.get(key)
            if records is None:
                html = await self.http.get(url, params=params)
                if tab == "images":
                    records = parse_image_results(html)
                elif tab == "weixin_video":
                    records = parse_video_results(html)
                else:
                    records = sanitize_business_data(extract_initial_cards(html))
                self._search_cache.set(key, records)
            return records

    async def search_cards(
        self, query: str, tab: SearchTab = "all", normalize: bool = True
    ) -> CardSearchResult:
        query = query.strip()
        if not query:
            raise ValueError("query is required")
        if tab not in ("all", "gov", "media", "weixin_article", "xueshu", "weixin_video"):
            raise ValueError("Unsupported search tab")
        params = {"query": query, "tab": tab}
        records = await self._search_records(query, tab)
        cards = [record["raw_card"] for record in records] if tab == "weixin_video" else records
        parsed = {}
        if normalize:
            for kind, parser in CARD_PARSERS.items():
                values = parser(cards)
                if values:
                    parsed[kind] = _concise(values)
        return CardSearchResult(
            query=query,
            tab=tab,
            search_url="https://so.qq.com/isearch?" + urlencode(params),
            count=len(cards),
            card_types=[card_type(card) for card in cards],
            cards=cards,
            parsed=parsed,
        )

    async def search_structured(self, query: str, kind: str, include_raw: bool = False) -> StructuredSearchResult:
        if kind not in CARD_PARSERS:
            raise ValueError(f"Unsupported structured data kind: {kind}")
        page = await self.search_cards(query, normalize=False)
        results = CARD_PARSERS[kind](page.cards)
        if not results:
            raise UpstreamError(
                f"Yuanbao returned no {kind} data card for query {page.query!r}; "
                "ordinary web results are not structured data"
            )
        return StructuredSearchResult(
            query=page.query, kind=kind, search_url=page.search_url,
            count=len(results), results=results if include_raw else _concise(results),
        )

    async def search_images(self, query: str, limit: int = 20, include_raw: bool = False) -> MediaSearchResult:
        query = query.strip()
        if not query:
            raise ValueError("query is required")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        params = {"query": query}
        images = await self._search_records(query, "images")
        results = images[:limit]
        return MediaSearchResult(
            query=query, search_url="https://so.qq.com/ipics?" + urlencode(params),
            count=len(results), total_available=len(images), results=results if include_raw else _concise(results),
        )

    async def search_videos(self, query: str, limit: int = 20, include_raw: bool = False) -> MediaSearchResult:
        query = query.strip()
        if not query:
            raise ValueError("query is required")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        params = {"query": query, "tab": "weixin_video"}
        videos = await self._search_records(query, "weixin_video")
        results = videos[:limit]
        return MediaSearchResult(
            query=query, search_url="https://so.qq.com/isearch?" + urlencode(params),
            count=len(results), total_available=len(videos), results=results if include_raw else _concise(results),
        )

    async def search_weixin(
        self,
        query: str,
        account: str | None = None,
        limit: int = 20,
        sort: str = "relevance",
        days: int | None = None,
    ) -> WeixinSearchResult:
        query = (query or "").strip()
        account = (account or "").strip() or None
        if not query and not account:
            raise ValueError("query or account is required")

        limit = max(1, min(limit, self.settings.weixin_max_results))
        if sort not in ("relevance", "date"):
            raise ValueError("sort must be relevance or date")
        if days is not None and days < 1:
            raise ValueError("days must be >= 1")

        upstream_query = " ".join(part for part in (account, query) if part)
        articles = parse_weixin_cards(await self._search_records(upstream_query, "weixin_article"))
        if account:
            needle = account.casefold()
            articles = [
                item
                for item in articles
                if item.account and needle in item.account.casefold()
            ]

        warnings: list[str] = []
        if days is not None:
            articles, undated = filter_by_days(articles, days)
            if undated:
                warnings.append(
                    f"{undated} result(s) had no publish date and were kept with date_unknown=true."
                )
        total_available = len(articles)
        if sort == "date":
            articles = sort_by_date(articles)  # type: ignore[assignment]

        results = articles[:limit]
        if not results:
            warnings.append("No matching WeChat articles were found.")

        return WeixinSearchResult(
            query=query,
            account=account,
            count=len(results),
            total_available=total_available,
            results=results,
            warnings=warnings,
        )

    async def read_article(self, url: str, max_chars: int = 20000) -> ArticleResult:
        parsed_url = urlparse(url)
        if (
            parsed_url.scheme not in ("http", "https")
            or parsed_url.hostname != "mp.weixin.qq.com"
        ):
            raise ValueError("Only mp.weixin.qq.com article URLs are supported")

        max_chars = max(1000, min(max_chars, 100000))
        cache_key = f"article:{url}|{max_chars}"
        cached = self._article_cache.get(cache_key)
        if cached is not None:
            return cached

        html = await self.http.get(
            url,
            headers={"user-agent": WECHAT_USER_AGENT, "referer": "https://so.qq.com/"},
            max_bytes=15_000_000,
            expected_host="mp.weixin.qq.com",
        )
        if not has_article_content(html):
            if is_blocked_page(html):
                raise ArticleUnavailableError("WeChat returned a verification page")
            if is_article_error_page(html):
                raise ArticleUnavailableError(
                    "Article is deleted, restricted, or requires WeChat"
                )

        parsed = parse_weixin_article(html)
        original_chars = len(parsed.content)
        content = parsed.content
        truncated = False
        if len(content) > max_chars:
            cut = content[:max_chars]
            boundary = cut.rfind("\n\n")
            content = cut[:boundary] if boundary >= int(max_chars * 0.8) else cut
            truncated = True

        result = ArticleResult(
            title=parsed.title,
            account=parsed.account,
            publish_time=parsed.publish_time,
            url=normalize_url(url),
            content=content,
            char_count=len(content),
            original_chars=original_chars,
            truncated=truncated,
            images=parsed.images[:50],
            image_count=len(parsed.images),
        )
        self._article_cache.set(cache_key, result)
        return result

    async def search_web(
        self,
        query: str,
        limit: int = 10,
        scope: str = "all",
        sort: str = "relevance",
        days: int | None = None,
        include_cards: bool = False,
    ) -> WebSearchResult:
        query = (query or "").strip()
        if not query:
            raise ValueError("query is required")
        if scope not in ("all", "gov", "media"):
            raise ValueError("scope must be all, gov, or media")

        limit = max(1, min(limit, self.settings.web_max_results))
        if sort not in ("relevance", "date"):
            raise ValueError("sort must be relevance or date")
        if days is not None and days < 1:
            raise ValueError("days must be >= 1")

        cards = await self._search_records(query, scope)
        results, related = parse_web_cards(cards)
        warnings: list[str] = []
        if days is not None:
            results, undated = filter_by_days(results, days)
            if undated:
                warnings.append(
                    f"{undated} result(s) had no publish date and were kept with date_unknown=true."
                )
        if sort == "date":
            results = sort_by_date(results)  # type: ignore[assignment]

        results = results[:limit]
        if not results:
            warnings.append("No matching web results were found.")

        return WebSearchResult(
            query=query,
            scope=scope,  # type: ignore[arg-type]
            count=len(results),
            results=results,
            related_queries=related,
            warnings=warnings,
            cards=cards if include_cards else None,
        )

    async def search_academic(
        self,
        query: str,
        limit: int = 10,
        include_summary: bool = False,
        summary_timeout: float = 45.0,
        include_subquestions: bool = True,
        include_raw: bool = False,
    ) -> AcademicSearchResult:
        query = (query or "").strip()
        if not query:
            raise ValueError("query is required")

        limit = max(1, min(limit, self.settings.academic_max_papers))
        summary_timeout = max(5.0, min(summary_timeout, 120.0))
        cache_key = repr(
            (
                "academic",
                query,
                limit,
                include_summary,
                summary_timeout,
                include_subquestions,
                include_raw,
            )
        )
        cached = self._academic_cache.get(cache_key)
        if cached is not None:
            return cached

        session = AcademicSession(self.http, query)
        await session.create()

        sup_task = asyncio.create_task(session.fetch_sup())
        subq_task = (
            asyncio.create_task(session.fetch_sub_questions())
            if include_subquestions
            else None
        )
        summary_task: asyncio.Task[tuple[str, bool, int, bool]] | None = None
        try:
            core_papers = (await sup_task)[:limit]
            summary_task = (
                asyncio.create_task(session.fetch_summary(summary_timeout))
                if include_summary else None
            )
            pending = [task for task in (subq_task, summary_task) if task is not None]
            if pending:
                await asyncio.gather(*pending)
            sub_questions = subq_task.result() if subq_task is not None else []
            summary = None
            summary_chars = 0
            warnings: list[str] = []
            if summary_task is not None:
                summary, truncated, summary_chars, figures_omitted = summary_task.result()
                if truncated:
                    raise UpstreamError("Academic summary did not complete")
                if figures_omitted:
                    warnings.append("Summary figure placeholders were omitted; request include_raw for source frames.")
            if not core_papers and not sub_questions:
                warnings.append("Academic search returned no results.")
            raw = None
            if include_raw:
                raw = sanitize_business_data({
                    "core_papers": session.raw_sup,
                    "sub_questions": session.raw_sub_questions,
                    "summary_frames": session.raw_summary_frames,
                })
            result = AcademicSearchResult(
                query=query,
                core_papers=core_papers,
                sub_questions=sub_questions,
                summary=summary,
                summary_truncated=False,
                summary_char_count=summary_chars,
                warnings=warnings,
                source_data=raw,
            )
            self._academic_cache.set(cache_key, result)
            return result
        finally:
            for task in (sup_task, subq_task, summary_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for task in (sup_task, subq_task, summary_task) if task is not None),
                return_exceptions=True,
            )
