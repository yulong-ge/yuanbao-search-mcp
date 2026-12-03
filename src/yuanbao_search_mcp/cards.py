"""Parse observed search-card schemas without discarding their business payloads."""

from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

from .client import UpstreamParseError

WEATHER_CARD = "card-pc/card70269800_zip"
STOCK_CARD = "card-common/card70280300_zip"
QUOTE_CARD = "card-common/card70227500_zip"
GOLD_RETAIL_CARD = "card-pc/card70099200"
OIL_CARD = "card-common/card70022400"
CALCULATOR_CARD = "card-common/card10539"
ENCYCLOPEDIA_CARD = "card-common/card_bento_baike"
ENCYCLOPEDIA_DETAIL_CARD = "card-common/card70290500"


_REQUEST_FIELDS = {
    "cardInfo": {"currentUrl", "tcUrl"},
    "commonParams": {"currentUrl", "uuid"},
    "pageInfo": {"uuid"},
    "vm": {"uuid", "sessionId", "qimei36", "cuid", "deviceInfo", "q36"},
    "jsonData": {"session_id", "entranceid"},
    "requestParams": {"uuid", "session_id"},
}


def sanitize_business_data(value: Any, parent: str = "") -> Any:
    """Copy business fields and omit observed request telemetry at its known locations."""
    if isinstance(value, dict):
        return {
            key: sanitize_business_data(item, key)
            for key, item in value.items()
            if key not in {"antiBatch", "debugInfos"} and key not in _REQUEST_FIELDS.get(parent, ())
        }
    if isinstance(value, list):
        return [sanitize_business_data(item) for item in value]
    return value


def card_type(card: dict[str, Any]) -> str | None:
    """Read wrapped or flat card names; absent names remain unknown."""
    data = card.get("data")
    wrapped = data.get("cardName") if isinstance(data, dict) else None
    direct = card.get("cardName")
    names = [name for name in (wrapped, direct) if isinstance(name, str) and name.strip()]
    if len(set(names)) > 1:
        raise UpstreamParseError(f"Card schema names conflict: {wrapped!r} and {direct!r}")
    return names[0] if names else None


def _fail(name: str, field: str, reason: str) -> UpstreamParseError:
    return UpstreamParseError(f"Cannot parse {name}: {field} {reason}")


def _object(parent: dict[str, Any], key: str, name: str) -> dict[str, Any]:
    value = parent.get(key)
    if not isinstance(value, dict):
        raise _fail(name, key, "must be an object")
    return value


def _text(parent: dict[str, Any], key: str, name: str) -> str:
    value = parent.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _fail(name, key, "must be a nonempty string")
    return value


def _number(parent: dict[str, Any], key: str, name: str) -> str | int | float:
    value = parent.get(key)
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise _fail(name, key, "must contain a finite number")
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise _fail(name, key, "must contain a finite number") from exc
    if not number.is_finite():
        raise _fail(name, key, "must contain a finite number")
    return value


def _url(parent: dict[str, Any], key: str, name: str) -> str:
    value = _text(parent, key, name)
    try:
        parsed = urlparse(value)
    except ValueError as exc:
        raise _fail(name, key, "must be an HTTP(S) URL") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise _fail(name, key, "must be an HTTP(S) URL")
    return value


def _records(parent: dict[str, Any], key: str, name: str) -> list[dict[str, Any]]:
    value = parent.get(key)
    if not isinstance(value, list) or not value:
        raise _fail(name, key, "must be a nonempty list")
    if any(not isinstance(item, dict) for item in value):
        raise _fail(name, key, "must contain only objects")
    return value


def _matching(
    cards: list[dict[str, Any]], names: set[str]
) -> Iterator[tuple[dict[str, Any], str, dict[str, Any]]]:
    for card in cards:
        name = card_type(card)
        data = card.get("data")
        if name in names and isinstance(data, dict):
            yield card, name, _object(data, "vm", name)


def _base(
    card: dict[str, Any], name: str, source_url: str | None, upstream_time: str | None
) -> dict[str, Any]:
    return {
        "card_name": name,
        "source_url": source_url,
        "upstream_time": upstream_time,
        "raw_card": sanitize_business_data(card),
    }


def _optional_fields(
    result: dict[str, Any], source: dict[str, Any], mapping: dict[str, str]
) -> None:
    for output, original in mapping.items():
        if original in source:
            result[output] = sanitize_business_data(source[original])


def parse_weather_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for card, name, vm in _matching(cards, {WEATHER_CARD}):
        realtime = _object(vm, "realtimeInfo", name)
        result = _base(
            card, name, _url(vm, "weatherUrl", name), _text(realtime, "updateTime", name)
        )
        result.update(
            temperature=_number(realtime, "temperature", name),
            condition=_text(realtime, "qixiang", name),
        )
        _optional_fields(
            result,
            realtime,
            {"wind_direction": "fengxiang", "wind_force": "fengli", "humidity": "humidity"},
        )
        _optional_fields(
            result,
            vm,
            {
                "locations": "cityTabList",
                "air_quality": "airQuality",
                "warnings": "warnings",
                "daily_forecast": "daysList",
                "hourly_forecast": "hourList",
                "rain_info": "rainInfo",
            },
        )
        results.append(result)
    return results


def parse_stock_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for card, name, vm in _matching(cards, {STOCK_CARD}):
        data = _object(_object(vm, "rootData", name), "defaultData", name)
        for quote in _records(data, "xmlData", name):
            result = _base(card, name, _url(quote, "url", name), _text(quote, "time", name))
            result.update(
                name=_text(quote, "name", name),
                symbol=_text(quote, "code_stock", name),
                market=_text(quote, "name_exchange", name),
                market_type=_text(quote, "type", name),
                price=_number(quote, "price", name),
                raw_quote=sanitize_business_data(quote),
            )
            _optional_fields(
                result,
                quote,
                {
                    "change": "number_inc1",
                    "change_percent": "number_inc2",
                    "open": "number_open",
                    "previous_close": "number_closed",
                    "high": "number_high",
                    "low": "number_low",
                    "trading_status": "key_status",
                    "quantity_unit": "unit",
                },
            )
            results.append(result)
    return results


def _quote_market(vm: dict[str, Any], name: str) -> str | None:
    path = urlparse(_url(vm, "priceUrl", name)).path
    # Foreign exchange and precious metals share the same upstream card template.
    if path.startswith("/quote/fx/"):
        return "fx"
    if path.startswith("/quote/gjs/"):
        return "gjs"
    return None


def _price_quote(card: dict[str, Any], name: str, vm: dict[str, Any]) -> dict[str, Any]:
    result = _base(
        card,
        name,
        _url(vm, "priceUrl", name),
        f"{_text(vm, 'updateDate', name)} {_text(vm, 'updateTime', name)}",
    )
    result.update(
        name=_text(vm, "title", name),
        price=_number(vm, "price", name),
        unit=_text(vm, "unit", name),
    )
    _optional_fields(
        result,
        vm,
        {
            "source": "source",
            "change": "range",
            "change_percent": "rangePer",
            "trading_status": "tradeStatus",
            "statistics": "statList",
            "charts": "chartDataMap",
        },
    )
    return result


def parse_exchange_rate_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for card, name, vm in _matching(cards, {QUOTE_CARD}):
        if _quote_market(vm, name) != "fx":
            continue
        result = _price_quote(card, name, vm)
        if not re.fullmatch(r"[A-Z]{3}/[A-Z]{3}", result["unit"]):
            raise _fail(name, "unit", "must contain the upstream currency pair")
        result["pair"] = result["unit"]
        results.append(result)
    return results


def parse_market_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for card, name, vm in _matching(cards, {QUOTE_CARD, GOLD_RETAIL_CARD}):
        if name == QUOTE_CARD:
            if _quote_market(vm, name) == "gjs":
                results.append(_price_quote(card, name, vm))
            continue
        tabs = _records(vm, "tabs", name)
        for tab in tabs:
            _text(tab, "name", name)
            for row in _records(tab, "rows", name):
                for field in ("brand", "product", "price"):
                    _text(row, field, name)
                _url(row, "pcUrl", name)
        result = _base(card, name, None, _text(vm, "updateTime", name))
        result.update(
            title=_text(vm, "title", name),
            source=_text(vm, "source", name),
            tabs=sanitize_business_data(tabs),
        )
        results.append(result)
    return results


def parse_oil_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for card, name, vm in _matching(cards, {OIL_CARD}):
        rows = _records(vm, "rows", name)
        for row in rows:
            _text(row, "name", name)
            _number(row, "todayPrice", name)
        result = _base(card, name, _url(vm, "url", name), None)
        result.update(
            title=_text(vm, "title", name),
            source=_text(vm, "brand", name),
            rows=sanitize_business_data(rows),
        )
        _optional_fields(result, vm, {"footnote": "footnote"})
        results.append(result)
    return results


def parse_calculator_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for card, name, vm in _matching(cards, {CALCULATOR_CARD}):
        result = _base(card, name, None, None)
        result["expression"] = _text(vm, "calcExp", name)
        results.append(result)
    return results


def parse_encyclopedia_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for card, name, vm in _matching(cards, {ENCYCLOPEDIA_CARD, ENCYCLOPEDIA_DETAIL_CARD}):
        if name == ENCYCLOPEDIA_DETAIL_CARD:
            result = _base(card, name, _url(vm, "detailUrl", name), None)
            result["title"] = _text(vm, "title", name)
            _optional_fields(
                result,
                vm,
                {
                    "subtitle": "subTitle",
                    "attributes": "attributeRows",
                    "summary": "summary",
                    "source": "siteInfo",
                    "links": "catalogLinks",
                },
            )
            results.append(result)
            continue
        containers = _records(vm, "containers", name)
        headers = [item for item in containers if item.get("type") == "entity-header"]
        if len(headers) != 1:
            raise _fail(name, "containers", "must contain one entity-header")
        header = _object(headers[0], "data", name)
        source_url = None
        for item in containers:
            if item.get("type") == "grid-layout":
                slots = _object(item, "slots", name)
                if "intro" in slots:
                    intro = _object(_object(slots, "intro", name), "data", name)
                    if "h5Url" in intro:
                        source_url = _url(intro, "h5Url", name)
        result = _base(card, name, source_url, None)
        result.update(
            title=_text(header, "title", name),
            containers=sanitize_business_data(containers),
        )
        _optional_fields(result, header, {"subtitle": "subtitle"})
        results.append(result)
    return results
