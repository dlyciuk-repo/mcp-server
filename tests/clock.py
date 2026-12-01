"""Test clock: returns a set time until moved."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


class FixedClock:
    """Test clock: returns a set time until moved."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, **delta: float) -> None:
        self._now += timedelta(**delta)
