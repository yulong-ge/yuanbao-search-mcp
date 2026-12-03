"""Exercise the public search tools over MCP. Pass --article-url to test reading independently."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

CASES = [
    ("get_weather", {"query": "北京天气"}),
    ("get_stock_quotes", {"query": "腾讯股票"}),
    ("get_exchange_rate", {"query": "美元人民币汇率"}),
    ("search_images", {"query": "人工智能", "limit": 1}),
    ("search_videos", {"query": "人工智能", "limit": 2}),
    ("search_structured", {"query": "北京油价", "kind": "oil"}),
    ("search_cards", {"query": "123*456", "normalize": True}),
    ("search_web", {"query": "人工智能", "limit": 3}),
    ("search_academic", {"query": "大模型推理", "limit": 3, "include_summary": False}),
    ("search_weixin_articles", {"query": "自进化", "limit": 1}),
]


async def main(article_url: str | None) -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "yuanbao_search_mcp"],
        cwd=str(Path(__file__).resolve().parents[1]),
        env={"YUANBAO_MAX_RETRIES": "0"},
    )
    failures = 0
    async with Client(params, read_timeout_seconds=120) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        expected = {"yuanbao_" + name for name, _ in CASES} | {"yuanbao_read_weixin_article"}
        if names != expected:
            raise RuntimeError(
                f"Unexpected tool set: missing={expected - names}, extra={names - expected}"
            )
        print(f"Discovered {len(names)} MCP tools", flush=True)
        for name, args in [*CASES, ("read_weixin_article", {})]:
            if name == "read_weixin_article":
                if not article_url:
                    print(f"{name}: no article URL available to test", flush=True)
                    failures += 1
                    continue
                args = {"url": article_url, "max_chars": 2000}
            response = await client.call_tool("yuanbao_" + name, args)
            if response.is_error:
                print(f"{name}: {response.content[0].text}", flush=True)
                failures += 1
                continue
            data = response.structured_content
            if name == "search_academic":
                counts = {
                    "papers": len(data["core_papers"]),
                    "sub_questions": len(data["sub_questions"]),
                }
            elif name == "read_weixin_article":
                counts = {"characters": data["char_count"]}
            else:
                counts = {"count": data["count"]}
                if "total_available" in data:
                    counts["available"] = data["total_available"]
            if name == "search_weixin_articles" and data["results"] and not article_url:
                article_url = data["results"][0]["url"]
            print(name, counts, flush=True)
            if not all(counts.values()):
                failures += 1
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--article-url")
    raise SystemExit(asyncio.run(main(parser.parse_args().article_url)))
