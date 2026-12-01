"""Tiny in-memory TTL cache keyed by tuples. One process, so no locking beyond the event loop."""

from __future__ import annotations

from datetime import datetime, timedelta

from domain_ops.clock import Clock

MAX_ENTRIES = 1000


class TTLCache[V]:
    def __init__(self, clock: Clock, ttl_s: int) -> None:
        self._clock = clock
        self._ttl = timedelta(seconds=ttl_s)
        self._items: dict[tuple[str, ...], tuple[datetime, V]] = {}

    def get(self, key: tuple[str, ...]) -> V | None:
        entry = self._items.get(key)
        if entry is None:
            return None
        expires, value = entry
        if self._clock.now() >= expires:
            del self._items[key]
            return None
        return value

    def put(self, key: tuple[str, ...], value: V) -> None:
        if len(self._items) >= MAX_ENTRIES:
            self._evict()
        self._items[key] = (self._clock.now() + self._ttl, value)

    def _evict(self) -> None:
        now = self._clock.now()
        for key in [k for k, (exp, _) in self._items.items() if exp <= now]:
            del self._items[key]
        while len(self._items) >= MAX_ENTRIES:
            self._items.pop(next(iter(self._items)))
