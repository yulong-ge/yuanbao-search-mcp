from copy import deepcopy

import pytest

from yuanbao_search_mcp.cards import (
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
from yuanbao_search_mcp.client import UpstreamParseError


@pytest.fixture
def weather_card() -> dict:
    return {
        "type": "card",
        "data": {
            "cardName": "card-pc/card70269800_zip",
            "vm": {
                "weatherUrl": "https://weatherol.cn/index.html?cityid1=110000",
                "cityTabList": [{"city": "北京", "isCurrent": True}],
                "realtimeInfo": {
                    "temperature": 0,
                    "qixiang": "晴",
                    "fengxiang": "东北风",
                    "fengli": 4,
                    "humidity": "28",
                    "updateTime": "12月3日(周四) 10:05更新",
                },
                "airQuality": {"level": "优", "value": 16},
                "warnings": [],
                "daysList": [{"date": "2026-12-03", "high": 8, "low": -1}],
                "hourList": [{"time": "11时", "temperature": "5"}],
                "rainInfo": {"text": "2小时降水概率"},
                "unknown_future_field": {"keep": [1, 2]},
            },
        },
    }


@pytest.fixture
def stock_card() -> dict:
    return {
        "data": {
            "cardName": "card-common/card70280300_zip",
            "vm": {
                "rootData": {
                    "defaultData": {
                        "xmlData": [
                            {
                                "name": "腾讯控股",
                                "code_stock": "00700",
                                "name_exchange": "hk",
                                "type": "港股",
                                "price": "342.600",
                                "number_inc1": "-2.400",
                                "number_inc2": "-0.70",
                                "number_open": "347.800",
                                "number_closed": "345.000",
                                "number_high": "347.800",
                                "number_low": "342.200",
                                "key_status": "交易中",
                                "unit": "股",
                                "time": "2026-12-03 10:04:37",
                                "url": "https://wzq.tenpay.com/mm/detail?scode=00700&type=2",
                            },
                            {
                                "name": "腾讯控股(ADR)",
                                "code_stock": "TCEHY.PS",
                                "name_exchange": "us",
                                "type": "美股",
                                "price": "43.94",
                                "unit": "股",
                                "time": "2026-12-02 16:00:00",
                                "url": "https://wzq.tenpay.com/mm/detail?scode=TCEHY.PS&type=3",
                            },
                        ],
                        "apiData": {"code": 0, "data": {"series": [1, 2, 3]}},
                    }
                }
            },
        }
    }


@pytest.fixture
def exchange_card() -> dict:
    return {
        "data": {
            "cardName": "card-common/card70227500_zip",
            "vm": {
                "title": "今日美元人民币价格走势图",
                "price": "6.6582",
                "unit": "USD/CNY",
                "range": "-0.0035",
                "rangePer": "-0.0526%",
                "updateDate": "2026-12-03",
                "updateTime": "10:07",
                "priceUrl": "https://m.cngold.org/quote/fx/jchl_USDCNY.html",
                "source": "金投网",
                "statList": [{"label": "最高", "value": "6.6611"}],
                "chartDataMap": {"分时": {"xList": ["09:30"], "yList": [6.6617]}},
            },
        }
    }


def test_card_type_preserves_unknown_names() -> None:
    assert card_type({"data": {"cardName": "future/card42"}}) == "future/card42"
    assert (
        card_type({"cardName": "card-common/card_tab_weixin_video", "vm": {}})
        == "card-common/card_tab_weixin_video"
    )


def test_card_type_rejects_conflicting_schema_names() -> None:
    with pytest.raises(UpstreamParseError, match="conflict"):
        card_type({"cardName": "one", "data": {"cardName": "two"}})


def test_weather_parser_does_not_assume_flat_card_schema(weather_card) -> None:
    assert parse_weather_cards([weather_card["data"]]) == []


def test_encyclopedia_place_preserves_attributes_without_inventing_an_address() -> None:
    rows = [{"label": "运营单位", "nodes": [{"text": "北京京港地铁有限公司"}]}]
    vm = {
        "title": "北京大学东门站",
        "attributeRows": rows,
        "detailUrl": "https://baike.sogou.com/v8335317.htm",
    }
    (result,) = parse_encyclopedia_cards(
        [{"data": {"cardName": "card-common/card70290500", "vm": vm}}]
    )
    assert result["attributes"] == rows
    assert result["source_url"] == vm["detailUrl"]
    assert "address" not in result


@pytest.mark.parametrize(
    "card",
    [{}, {"data": None}, {"data": []}, {"data": {"cardName": ""}}, {"data": {"cardName": 42}}],
)
def test_card_type_does_not_invent_missing_names(card) -> None:
    assert card_type(card) is None


@pytest.mark.parametrize(
    "parser", [parse_weather_cards, parse_stock_cards, parse_exchange_rate_cards]
)
def test_no_matching_cards_is_empty(parser) -> None:
    assert parser([{}, {"data": {"cardName": "future/card42"}}]) == []


def test_weather_keeps_forecasts_provenance_and_complete_raw_card(weather_card) -> None:
    before = deepcopy(weather_card)
    result = parse_weather_cards([weather_card])[0]
    assert result["temperature"] == 0
    assert result["condition"] == "晴"
    assert result["wind_direction"] == "东北风"
    assert result["humidity"] == "28"
    assert result["upstream_time"] == "12月3日(周四) 10:05更新"
    assert result["source_url"] == weather_card["data"]["vm"]["weatherUrl"]
    assert result["air_quality"] == {"level": "优", "value": 16}
    assert result["daily_forecast"][0]["low"] == -1
    assert result["hourly_forecast"][0]["temperature"] == "5"
    assert result["warnings"] == []
    assert result["rain_info"] == {"text": "2小时降水概率"}
    assert result["raw_card"] == before
    assert weather_card == before
    result["raw_card"]["data"]["vm"]["unknown_future_field"]["keep"].append(3)
    assert weather_card == before


def test_stock_separates_markets_without_inventing_currency(stock_card) -> None:
    results = parse_stock_cards([stock_card])
    assert [(r["symbol"], r["market"]) for r in results] == [("00700", "hk"), ("TCEHY.PS", "us")]
    assert results[0]["price"] == "342.600"
    assert results[0]["quantity_unit"] == "股"
    assert results[0]["change_percent"] == "-0.70"
    assert results[0]["open"] == "347.800"
    assert results[1]["upstream_time"] == "2026-12-02 16:00:00"
    for result in results:
        assert "currency" not in result
        assert result["raw_card"] == stock_card
        assert result["source_url"].startswith("https://wzq.tenpay.com/")


def test_exchange_preserves_pair_precision_and_chart(exchange_card) -> None:
    result = parse_exchange_rate_cards([exchange_card])[0]
    assert result["price"] == "6.6582"
    assert result["pair"] == result["unit"] == "USD/CNY"
    assert result["change_percent"] == "-0.0526%"
    assert result["upstream_time"] == "2026-12-03 10:07"
    assert result["source"] == "金投网"
    assert result["raw_card"] == exchange_card


@pytest.mark.parametrize("field", ["temperature", "qixiang", "updateTime"])
def test_weather_missing_business_fields_fails(weather_card, field) -> None:
    del weather_card["data"]["vm"]["realtimeInfo"][field]
    with pytest.raises(UpstreamParseError, match=field):
        parse_weather_cards([weather_card])


@pytest.mark.parametrize("field", ["code_stock", "name_exchange", "price", "time", "url"])
def test_stock_missing_business_fields_fails(stock_card, field) -> None:
    del stock_card["data"]["vm"]["rootData"]["defaultData"]["xmlData"][0][field]
    with pytest.raises(UpstreamParseError, match=field):
        parse_stock_cards([stock_card])


@pytest.mark.parametrize("field", ["price", "unit", "updateDate", "updateTime", "priceUrl"])
def test_exchange_missing_business_fields_fails(exchange_card, field) -> None:
    del exchange_card["data"]["vm"][field]
    with pytest.raises(UpstreamParseError, match=field):
        parse_exchange_rate_cards([exchange_card])


@pytest.mark.parametrize("value", [None, "", "--", "NaN", float("inf"), True])
def test_invalid_quote_values_fail(exchange_card, value) -> None:
    exchange_card["data"]["vm"]["price"] = value
    with pytest.raises(UpstreamParseError, match="price"):
        parse_exchange_rate_cards([exchange_card])


def test_matching_stock_card_with_no_quotes_fails(stock_card) -> None:
    stock_card["data"]["vm"]["rootData"]["defaultData"]["xmlData"] = []
    with pytest.raises(UpstreamParseError, match="xmlData"):
        parse_stock_cards([stock_card])


@pytest.mark.parametrize(
    "parser,name",
    [
        (parse_weather_cards, "card-pc/card70269800_zip"),
        (parse_stock_cards, "card-common/card70280300_zip"),
        (parse_exchange_rate_cards, "card-common/card70227500_zip"),
    ],
)
def test_matching_card_without_vm_fails(parser, name) -> None:
    with pytest.raises(UpstreamParseError, match="vm"):
        parser([{"data": {"cardName": name}}])


def test_sanitizer_removes_only_antibatch_and_does_not_mutate() -> None:
    value = {
        "antiBatch": {"uuid": "temporary", "token": "temporary"},
        "business": [
            {"antiBatch": "temporary", "token": "public-business-value", "uuid": "document-id"}
        ],
    }
    original = deepcopy(value)
    assert sanitize_business_data(value) == {
        "business": [{"token": "public-business-value", "uuid": "document-id"}]
    }
    assert value == original


def test_raw_card_excludes_antibatch_without_dropping_business_fields(weather_card) -> None:
    weather_card["data"]["vm"]["antiBatch"] = {"token": "temporary"}
    weather_card["data"]["vm"]["token"] = "business-value"
    raw = parse_weather_cards([weather_card])[0]["raw_card"]
    assert "antiBatch" not in raw["data"]["vm"]
    assert raw["data"]["vm"]["token"] == "business-value"


def test_metals_quote_is_not_mislabeled_as_exchange_rate(exchange_card) -> None:
    vm = exchange_card["data"]["vm"]
    vm.update(
        {
            "title": "今日现货黄金价格走势图",
            "unit": "元/克",
            "priceUrl": "http://m.cngold.org/quote/gjs/gjhj_xhhj.html?key=au",
        }
    )
    assert parse_exchange_rate_cards([exchange_card]) == []
    result = parse_market_cards([exchange_card])[0]
    assert result["unit"] == "元/克"
    assert result["price"] == "6.6582"
    assert result["raw_card"] == exchange_card
    assert "pair" not in result


def test_fx_quote_is_not_mislabeled_as_metals(exchange_card) -> None:
    assert parse_market_cards([exchange_card]) == []


def test_retail_gold_preserves_brand_products_and_original_prices() -> None:
    card = {
        "data": {
            "cardName": "card-pc/card70099200",
            "vm": {
                "title": "实物黄金价格",
                "source": "金投网",
                "updateTime": "数据更新于12-02 10:13:13 北京时间",
                "tabs": [
                    {
                        "name": "金店",
                        "moreUrl": "https://quote.cngold.org/gjs/swhj_city_196.html",
                        "rows": [
                            {
                                "brand": "周大福",
                                "pcUrl": "https://quote.cngold.org/gjs/swhj_zdf/city_196.html",
                                "product": "黄金",
                                "price": "1077元/克",
                            }
                        ],
                    }
                ],
            },
        }
    }
    result = parse_market_cards([card])[0]
    assert result["title"] == "实物黄金价格"
    assert result["source_url"] is None
    assert result["upstream_time"] == "数据更新于12-02 10:13:13 北京时间"
    assert result["tabs"][0]["rows"][0]["price"] == "1077元/克"
    assert result["raw_card"] == card


def test_oil_preserves_no_timestamp_or_unit_invention() -> None:
    card = {
        "data": {
            "cardName": "card-common/card70022400",
            "vm": {
                "title": "北京今日油价",
                "url": "http://m.bj.bendibao.com/news/youjiachaxun/",
                "brand": "本地宝",
                "rows": [
                    {
                        "name": "92号汽油",
                        "todayPrice": "8.02",
                        "historyPrice": "8.37",
                        "trend": "down",
                    }
                ],
                "footnote": "数据为发改委发布的最高零售价，实际价格请以当地加油站报价为准",
            },
        }
    }
    result = parse_oil_cards([card])[0]
    assert result["title"] == "北京今日油价"
    assert result["source"] == "本地宝"
    assert result["upstream_time"] is None
    assert result["rows"][0]["todayPrice"] == "8.02"
    assert "unit" not in result
    assert result["raw_card"] == card


def test_calculator_returns_expression_without_fabricating_result() -> None:
    card = {
        "data": {
            "cardName": "card-common/card10539",
            "vm": {"calcExp": "123*456", "classId": "21339201"},
        }
    }
    result = parse_calculator_cards([card])[0]
    assert result["expression"] == "123*456"
    assert result["source_url"] is None
    assert result["upstream_time"] is None
    assert "result" not in result
    assert result["raw_card"] == card


def test_encyclopedia_extracts_header_and_verified_intro_source() -> None:
    containers = [
        {
            "type": "entity-header",
            "data": {"title": "艾萨克·牛顿", "subtitle": "英国物理学家、数学家、天文学家"},
        },
        {
            "type": "grid-layout",
            "slots": {
                "intro": {
                    "type": "poster",
                    "data": {
                        "title": "艾萨克·牛顿简介",
                        "description": "英国物理学家",
                        "h5Url": "https://baike.sogou.com/v88517.htm",
                    },
                },
                "attr1": {
                    "type": "baike-attribute",
                    "data": {"label": "代表作品", "values": [{"text": "自然哲学的数学原理"}]},
                },
            },
        },
    ]
    card = {"data": {"cardName": "card-common/card_bento_baike", "vm": {"containers": containers}}}
    result = parse_encyclopedia_cards([card])[0]
    assert result["title"] == "艾萨克·牛顿"
    assert result["source_url"] == "https://baike.sogou.com/v88517.htm"
    assert result["upstream_time"] is None
    assert result["containers"] == containers
    assert result["raw_card"] == card


@pytest.mark.parametrize(
    "parser,name",
    [
        (parse_market_cards, "card-pc/card70099200"),
        (parse_oil_cards, "card-common/card70022400"),
        (parse_calculator_cards, "card-common/card10539"),
        (parse_encyclopedia_cards, "card-common/card_bento_baike"),
    ],
)
def test_additional_matching_cards_missing_business_fields_fail(parser, name) -> None:
    with pytest.raises(UpstreamParseError):
        parser([{"data": {"cardName": name, "vm": {}}}])
