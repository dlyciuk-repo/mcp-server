"""Per-customer limits (PRD 5.6): 60 tool calls per minute, 20 zone writes per hour.

Fixed windows stored in SQLite, so limits hold across restarts and stateless HTTP requests.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

from domain_ops.clock import Clock
from domain_ops.domain.errors import DomainError, ErrorCode
from domain_ops.storage.repository import Repository

CALLS_PER_MINUTE = 60
WRITES_PER_HOUR = 20


class RateLimiter:
    def __init__(
        self,
        repo: Repository,
        clock: Clock,
        *,
        calls_per_minute: int = CALLS_PER_MINUTE,
        writes_per_hour: int = WRITES_PER_HOUR,
    ) -> None:
        self._repo = repo
        self._clock = clock
        self._calls = calls_per_minute
        self._writes = writes_per_hour

    def hit_call(self, customer_id: str) -> None:
        """Count a tool call; over the limit raises RATE_LIMITED (the rejected call still counts)."""
        now = self._clock.now()
        start = now.replace(second=0, microsecond=0)
        count = self._repo.increment_counter(customer_id, "calls", start.isoformat())
        if count == 1:
            self._repo.prune_counters(customer_id, (now - timedelta(hours=2)).isoformat())
        if count > self._calls:
            raise _limited(
                f"More than {self._calls} tool calls in a minute.", start + timedelta(minutes=1), now
            )

    def check_write(self, customer_id: str) -> None:
        """Raise RATE_LIMITED if the hourly write budget is spent. Does not count."""
        now = self._clock.now()
        start = _hour(now)
        if self._repo.counter(customer_id, "writes", start.isoformat()) >= self._writes:
            raise _limited(
                f"More than {self._writes} DNS changes in an hour.", start + timedelta(hours=1), now
            )

    def record_write(self, customer_id: str) -> None:
        self._repo.increment_counter(customer_id, "writes", _hour(self._clock.now()).isoformat())


def _hour(now: datetime) -> datetime:
    return now.replace(minute=0, second=0, microsecond=0)


def _limited(message: str, window_end: datetime, now: datetime) -> DomainError:
    retry = max(1, math.ceil((window_end - now).total_seconds()))
    return DomainError(ErrorCode.RATE_LIMITED, message, retry_after_s=retry)
