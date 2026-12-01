from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import respx

from domain_ops.clients.doh import DohClient
from domain_ops.clients.rdap import RdapClient
from domain_ops.clock import FixedClock
from domain_ops.domain.changes import ChangeService
from domain_ops.domain.limits import RateLimiter
from domain_ops.server import Deps, build_server
from domain_ops.storage.repository import Repository, connect
from domain_ops.tools.runner import StaticIdentity

BOOTSTRAP_URL = "https://data.iana.org/rdap/dns.json"
DOH_URL = "https://cloudflare-dns.com/dns-query"
BOOTSTRAP = {
    "version": "1.0",
    "services": [
        [["com", "net"], ["https://rdap.verisign.com/com/v1/"]],
        [["pl"], ["https://rdap.dns.pl/"]],
        [["org"], ["http://insecure.example/", "https://rdap.publicinterestregistry.org/rdap/"]],
    ],
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def repo() -> Iterator[Repository]:
    r = Repository(connect(":memory:"))
    r.init_schema(seed=True)
    yield r
    r.close()


@pytest.fixture
def mock_http() -> respx.MockRouter:
    with respx.mock(assert_all_called=False) as router:
        router.get(BOOTSTRAP_URL).respond(json=BOOTSTRAP)
        yield router


@pytest.fixture
async def http(mock_http: respx.MockRouter) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


@pytest.fixture
def rdap(http: httpx.AsyncClient, clock: FixedClock) -> RdapClient:
    return RdapClient(http, clock, bootstrap_url=BOOTSTRAP_URL, cache_ttl_s=300, timeout_s=5)


@pytest.fixture
def doh(http: httpx.AsyncClient, clock: FixedClock) -> DohClient:
    return DohClient(http, clock, url=DOH_URL, cache_ttl_s=300, timeout_s=5)


STATE_KEY = bytes(range(32))


@pytest.fixture
def limiter(repo: Repository, clock: FixedClock) -> RateLimiter:
    return RateLimiter(repo, clock)


@pytest.fixture
def changes(repo: Repository, clock: FixedClock, limiter: RateLimiter) -> ChangeService:
    return ChangeService(repo, clock, limiter=limiter)


def make_server(
    repo: Repository,
    rdap: RdapClient,
    doh: DohClient,
    changes: ChangeService,
    customer: str = "cust_acme",
    limiter: RateLimiter | None = None,
) -> Any:
    return build_server(
        Deps(
            repo=repo,
            rdap=rdap,
            doh=doh,
            identity=StaticIdentity(customer),
            changes=changes,
            request_state_key=STATE_KEY,
            limiter=limiter or RateLimiter(repo, FixedClock()),
        )
    )


@pytest.fixture
def server(
    repo: Repository, rdap: RdapClient, doh: DohClient, changes: ChangeService, limiter: RateLimiter
) -> Any:
    return make_server(repo, rdap, doh, changes, limiter=limiter)


def rdap_domain(name: str) -> dict[str, Any]:
    """A realistic RDAP domain response including contacts that must be dropped."""
    return {
        "objectClassName": "domain",
        "ldhName": name.upper(),
        "status": ["client transfer prohibited", "active"],
        "events": [
            {"eventAction": "registration", "eventDate": "1995-08-14T04:00:00Z"},
            {"eventAction": "last changed", "eventDate": "2026-08-14T07:01:38Z"},
            {"eventAction": "expiration", "eventDate": "2027-08-13T04:00:00Z"},
        ],
        "nameservers": [{"ldhName": "A.IANA-SERVERS.NET"}, {"ldhName": "B.IANA-SERVERS.NET"}],
        "secureDNS": {"delegationSigned": True},
        "entities": [
            {
                "roles": ["registrar"],
                "vcardArray": [
                    "vcard",
                    [["version", {}, "text", "4.0"], ["fn", {}, "text", "RESERVED-IANA"]],
                ],
            },
            {
                "roles": ["registrant"],
                "vcardArray": [
                    "vcard",
                    [["fn", {}, "text", "Jane Secret"], ["email", {}, "text", "jane@private.example"]],
                ],
            },
        ],
        "nask0_extension": {"ignored": True},
    }
