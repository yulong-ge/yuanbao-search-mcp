"""Coordinate polite access to the public Yuanbao search host."""

from __future__ import annotations

import asyncio
import math
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from time import time
from typing import Never
from urllib.parse import urlparse

from bs4 import BeautifulSoup


class UpstreamError(RuntimeError):
    """Base class for upstream failures."""


class UpstreamBlockedError(UpstreamError):
    """A search page requested verification or a break between requests."""


def retry_seconds(value: str | None) -> int:
    if not value:
        return 0
    if value.isascii() and value.isdigit():
        return int(value)
    try:
        until = parsedate_to_datetime(value)
    except (ValueError, TypeError, OverflowError):
        return 0
    if until is None or until.tzinfo is None:
        return 0
    return max(0, math.ceil((until - datetime.now(UTC)).total_seconds()))


def blocked_reason(html: str, *, payload_markers: tuple[str, ...] = ()) -> str | None:
    if "seccodeForm" in html:
        soup = BeautifulSoup(html, "lxml")
        if soup.select_one("form#seccodeForm #seccodeInput") is not None:
            for script in soup.find_all("script", src=True):
                url = urlparse(str(script["src"]))
                if url.hostname == "captcha.gtimg.com" and url.path == "/TCaptcha.js":
                    return "Tencent returned a human-verification page"
    if any(marker in html for marker in payload_markers):
        return None
    if any(
        text in html
        for text in (
            "环境异常",
            "请输入验证码",
            "访问过于频繁",
            "操作频繁",
            "请在微信客户端打开链接",
        )
    ):
        return "Tencent returned an access restriction"
    return None


class SearchBudget:
    """Keep only two timestamps. A shared file coordinates independent stdio servers."""

    def __init__(self, interval: float, path: Path | None) -> None:
        self.interval = interval
        self.path = path
        self._state = (0.0, 0.0)
        if path is not None:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY, next_at REAL, blocked_until REAL)"
                )
                db.execute("INSERT OR IGNORE INTO budget VALUES (1, 0, 0)")

    def _step(self, state: tuple[float, float], pause: float) -> tuple[float, float, float, float]:
        now = time()
        next_at, blocked_until = state
        if pause:
            blocked_until = max(blocked_until, now + pause)
        blocked = max(0.0, blocked_until - now)
        delay = max(0.0, next_at - now)
        if not blocked and not delay:
            next_at = now + self.interval
        return next_at, blocked_until, delay, blocked

    def _file_step(self, path: Path, pause: float) -> tuple[float, float]:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = db.execute("SELECT next_at, blocked_until FROM budget WHERE id=1").fetchone()
            next_at, until, delay, blocked = self._step(state, pause)
            db.execute("UPDATE budget SET next_at=?, blocked_until=? WHERE id=1", (next_at, until))
        return delay, blocked

    async def _change(self, pause: float = 0.0) -> tuple[float, float]:
        if self.path is not None:
            return await asyncio.to_thread(self._file_step, self.path, pause)
        next_at, until, delay, blocked = self._step(self._state, pause)
        self._state = next_at, until
        return delay, blocked

    async def wait(self) -> None:
        while True:
            delay, blocked = await self._change()
            if blocked:
                raise UpstreamBlockedError(
                    f"Local so.qq.com cooldown: {math.ceil(blocked)}s remaining. No request sent."
                )
            if not delay:
                return
            await asyncio.sleep(delay)

    async def block(self, seconds: float, reason: str) -> Never:
        _, remaining = await self._change(seconds)
        raise UpstreamBlockedError(
            f"{reason}. Local so.qq.com cooldown: {math.ceil(remaining)}s. Try later."
        )
