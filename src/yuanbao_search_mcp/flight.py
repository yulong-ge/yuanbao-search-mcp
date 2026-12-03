"""Read the JSON models and UTF-8 text rows used on public search result pages."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

from .client import UpstreamParseError

_HEADER = re.compile(rb"([0-9a-f]*):")


def objects(value: Any) -> Iterator[dict]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from objects(child)


def read_rows(payload: str) -> tuple[list, dict[str, str]]:
    data = payload.encode("utf-8")
    models = []
    strings = {}
    pos = 0
    while pos < len(data):
        match = _HEADER.match(data, pos)
        if not match:
            raise UpstreamParseError(f"Unrecognized Flight row at byte {pos}")
        pos = match.end()
        if data[pos : pos + 1] == b"T":
            # Flight counts bytes, so a text row can contain Chinese, newlines or JSON.
            length = re.compile(rb"T([0-9a-f]+),").match(data, pos)
            if not length:
                raise UpstreamParseError(f"Invalid Flight text length at byte {pos}")
            start = length.end()
            pos = start + int(length[1], 16)
            if pos > len(data):
                raise UpstreamParseError("Truncated Flight text row")
            try:
                strings["$" + match[1].decode()] = data[start:pos].decode()
            except UnicodeDecodeError as exc:
                raise UpstreamParseError("Invalid UTF-8 in Flight text row") from exc
        else:
            end = data.find(b"\n", pos)
            if end < 0:
                end = len(data)
            if data[pos : pos + 1] in (b"[", b"{"):
                try:
                    models.append(json.loads(data[pos:end]))
                except json.JSONDecodeError as exc:
                    raise UpstreamParseError(f"Invalid Flight JSON at byte {pos}") from exc
            pos = end + 1
    return models, strings


def resolve_text(value: Any, strings: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: resolve_text(item, strings) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_text(item, strings) for item in value]
    if isinstance(value, str):
        if value.startswith("$$"):
            return value[1:]
        return strings.get(value, value)
    return value
