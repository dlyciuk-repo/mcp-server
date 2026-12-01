"""RDAP lookups: server from the IANA bootstrap file, contacts dropped, output bounded."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx

from domain_ops.clients.cache import TTLCache
from domain_ops.clients.sanitize import MAX_NAMESERVERS, MAX_STATUSES, cap, clean, clean_text
from domain_ops.clock import Clock
from domain_ops.domain.errors import DomainError, ErrorCode
from domain_ops.domain.models import DomainLookup
from domain_ops.domain.names import tld_of

MAX_BODY_BYTES = 1_000_000
BOOTSTRAP_TTL = timedelta(hours=24)
RDAP_ACCEPT = "application/rdap+json, application/json"


def _upstream(message: str) -> DomainError:
    return DomainError(ErrorCode.UPSTREAM_UNAVAILABLE, message)


class RdapClient:
    def __init__(
        self, http: httpx.AsyncClient, clock: Clock, *, bootstrap_url: str, cache_ttl_s: int, timeout_s: float
    ) -> None:
        self._http = http
        self._clock = clock
        self._bootstrap_url = bootstrap_url
        self._timeout = timeout_s
        self._cache: TTLCache[DomainLookup] = TTLCache(clock, cache_ttl_s)
        self._servers: dict[str, str] | None = None
        self._servers_loaded_at: datetime | None = None

    async def lookup(self, domain: str) -> DomainLookup:
        cached = self._cache.get(("rdap", domain))
        if cached is not None:
            return cached.model_copy(update={"cached": True})
        base = await self._server_for(tld_of(domain))
        data = await self._get_json(f"{base}domain/{domain}", not_found_is_unregistered=True)
        result = self._parse(domain, data, source=base)
        self._cache.put(("rdap", domain), result)
        return result

    async def _server_for(self, tld: str) -> str:
        servers = await self._bootstrap()
        base = servers.get(tld)
        if base is None:
            raise DomainError(
                ErrorCode.RDAP_UNSUPPORTED_TLD, f"No RDAP server is registered for the .{tld} TLD."
            )
        return base

    async def _bootstrap(self) -> dict[str, str]:
        now = self._clock.now()
        if (
            self._servers is not None
            and self._servers_loaded_at is not None
            and now - self._servers_loaded_at < BOOTSTRAP_TTL
        ):
            return self._servers
        data = await self._get_json(self._bootstrap_url, not_found_is_unregistered=False)
        self._servers = parse_bootstrap(data)
        self._servers_loaded_at = now
        return self._servers

    async def _get_json(self, url: str, *, not_found_is_unregistered: bool) -> dict[str, Any]:
        try:
            response = await self._http.get(
                url, headers={"accept": RDAP_ACCEPT}, timeout=self._timeout, follow_redirects=True
            )
        except httpx.HTTPError:
            raise _upstream("The RDAP server did not respond in time.") from None
        if response.url.scheme != "https":
            raise _upstream("The RDAP server redirected to a non-HTTPS address.")
        if response.status_code == 404 and not_found_is_unregistered:
            raise DomainError(ErrorCode.DOMAIN_NOT_REGISTERED, "The registry has no record of this domain.")
        if response.status_code != 200:
            raise _upstream(f"The RDAP server answered with HTTP {response.status_code}.")
        if len(response.content) > MAX_BODY_BYTES:
            raise _upstream("The RDAP response is too large.")
        try:
            data = response.json()
        except ValueError:
            raise _upstream("The RDAP server returned invalid JSON.") from None
        if not isinstance(data, dict):
            raise _upstream("The RDAP server returned an unexpected document.")
        return data

    def _parse(self, domain: str, data: dict[str, Any], *, source: str) -> DomainLookup:
        events = {
            str(e.get("eventAction", "")).lower(): e.get("eventDate")
            for e in _list(data.get("events"))
            if isinstance(e, dict)
        }
        statuses, cut_s = cap([clean_text(s, 64) for s in _list(data.get("status"))], MAX_STATUSES)
        nameservers, cut_n = cap(
            [
                clean_text(ns.get("ldhName", ""), 253).lower()
                for ns in _list(data.get("nameservers"))
                if isinstance(ns, dict) and ns.get("ldhName")
            ],
            MAX_NAMESERVERS,
        )
        registrar, cut_r = _registrar(data)
        secure = data.get("secureDNS")
        dnssec = secure.get("delegationSigned") if isinstance(secure, dict) else None
        return DomainLookup(
            domain=domain,
            registrar=registrar,
            created_at=_date(events.get("registration")),
            updated_at=_date(events.get("last changed")),
            expires_at=_date(events.get("expiration")),
            statuses=statuses,
            nameservers=nameservers,
            dnssec=dnssec if isinstance(dnssec, bool) else None,
            source=source,
            fetched_at=self._clock.now(),
            cached=False,
            truncated=cut_s or cut_n or cut_r,
        )


def parse_bootstrap(data: dict[str, Any]) -> dict[str, str]:
    """Map TLD -> first HTTPS base URL (with a trailing slash) from the IANA dns.json file."""
    servers: dict[str, str] = {}
    for service in _list(data.get("services")):
        if not (isinstance(service, list) and len(service) == 2):
            continue
        tlds, urls = service
        https = [u for u in _list(urls) if isinstance(u, str) and u.startswith("https://")]
        if not https:
            continue
        base = https[0] if https[0].endswith("/") else https[0] + "/"
        for tld in _list(tlds):
            if isinstance(tld, str):
                servers[tld.lower()] = base
    if not servers:
        raise _upstream("The IANA RDAP bootstrap file has no usable services.")
    return servers


def _registrar(data: dict[str, Any]) -> tuple[str | None, bool]:
    """Registrar name only (vCard `fn`). Every other contact detail is dropped."""
    for entity in _list(data.get("entities")):
        if not isinstance(entity, dict) or "registrar" not in _list(entity.get("roles")):
            continue
        vcard = _list(entity.get("vcardArray"))
        if len(vcard) == 2:
            for prop in _list(vcard[1]):
                if isinstance(prop, list) and len(prop) == 4 and prop[0] == "fn":
                    name, cut = clean(prop[3], 256)
                    return name, cut
    return None, False


def _date(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []
