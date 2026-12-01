"""DNS-over-HTTPS (Cloudflare JSON API). NXDOMAIN and SERVFAIL are data, not errors."""

from __future__ import annotations

from typing import Any, Literal

import httpx

from domain_ops.clients.cache import TTLCache
from domain_ops.clients.sanitize import cap, clean
from domain_ops.clock import Clock
from domain_ops.domain.errors import DomainError, ErrorCode
from domain_ops.domain.models import DnsAnswer, DnsResolution

READABLE_TYPES = ("A", "AAAA", "CNAME", "MX", "TXT", "NS", "SOA")
_TYPE_NAMES = {1: "A", 2: "NS", 5: "CNAME", 6: "SOA", 15: "MX", 16: "TXT", 28: "AAAA"}
MAX_BODY_BYTES = 256_000

Status = Literal["NOERROR", "NXDOMAIN", "SERVFAIL"]


def _upstream(message: str) -> DomainError:
    return DomainError(ErrorCode.UPSTREAM_UNAVAILABLE, message)


class DohClient:
    def __init__(
        self, http: httpx.AsyncClient, clock: Clock, *, url: str, cache_ttl_s: int, timeout_s: float
    ) -> None:
        self._http = http
        self._clock = clock
        self._url = url
        self._timeout = timeout_s
        self._cache: TTLCache[DnsResolution] = TTLCache(clock, cache_ttl_s)

    async def resolve(self, domain: str, record_type: str) -> DnsResolution:
        key = ("doh", domain, record_type)
        cached = self._cache.get(key)
        if cached is not None:
            return cached.model_copy(update={"cached": True})
        try:
            response = await self._http.get(
                self._url,
                params={"name": domain, "type": record_type},
                headers={"accept": "application/dns-json"},
                timeout=self._timeout,
            )
        except httpx.HTTPError:
            raise _upstream("The DNS-over-HTTPS resolver did not respond in time.") from None
        if response.status_code != 200:
            raise _upstream(f"The DNS-over-HTTPS resolver answered with HTTP {response.status_code}.")
        if len(response.content) > MAX_BODY_BYTES:
            raise _upstream("The DNS-over-HTTPS response is too large.")
        try:
            data = response.json()
        except ValueError:
            raise _upstream("The DNS-over-HTTPS resolver returned invalid JSON.") from None
        if not isinstance(data, dict) or not isinstance(data.get("Status"), int):
            raise _upstream("The DNS-over-HTTPS resolver returned an unexpected document.")
        result = self._parse(domain, record_type, data)
        self._cache.put(key, result)
        return result

    def _parse(self, domain: str, record_type: str, data: dict[str, Any]) -> DnsResolution:
        answers: list[DnsAnswer] = []
        raw = data.get("Answer")
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            value, cut = clean(item.get("data", ""))
            name, _ = clean(str(item.get("name", "")).rstrip("."), 253)
            rtype = item.get("type")
            ttl = item.get("TTL")
            answers.append(
                DnsAnswer(
                    name=name,
                    type=_TYPE_NAMES.get(rtype, str(rtype)) if isinstance(rtype, int) else "UNKNOWN",
                    ttl=ttl if isinstance(ttl, int) and ttl >= 0 else 0,
                    value=value,
                    truncated=cut,
                )
            )
        answers, cut_list = cap(answers)
        return DnsResolution(
            domain=domain,
            record_type=record_type,
            status=_status(data["Status"]),
            answers=answers,
            fetched_at=self._clock.now(),
            cached=False,
            truncated=cut_list,
        )


def _status(rcode: int) -> Status:
    if rcode == 0:
        return "NOERROR"
    if rcode == 3:
        return "NXDOMAIN"
    return "SERVFAIL"
