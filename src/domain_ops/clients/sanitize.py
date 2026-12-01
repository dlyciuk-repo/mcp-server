"""Limits for external data (PRD 5.7): data, never instructions, and never unbounded."""

from __future__ import annotations

import re

MAX_STRING = 1024
MAX_ITEMS = 50
MAX_STATUSES = 20
MAX_NAMESERVERS = 13

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(value: object, limit: int = MAX_STRING) -> tuple[str, bool]:
    """Strip control characters (tab/newline become spaces) and cut to `limit`."""
    text = _CONTROL.sub("", str(value)).replace("\t", " ").replace("\n", " ").replace("\r", " ")
    if len(text) > limit:
        return text[:limit], True
    return text, False


def clean_text(value: object, limit: int = MAX_STRING) -> str:
    return clean(value, limit)[0]


def cap[T](items: list[T], limit: int = MAX_ITEMS) -> tuple[list[T], bool]:
    if len(items) > limit:
        return items[:limit], True
    return items, False
