from __future__ import annotations

import httpx
import pytest
import respx

from domain_ops.clients.cache import TTLCache
from domain_ops.clients.doh import DohClient
from domain_ops.clients.rdap import RdapClient, parse_bootstrap
from domain_ops.clients.sanitize import cap, clean
from domain_ops.clock import FixedClock
from domain_ops.domain.errors import DomainError, ErrorCode
from tests.conftest import BOOTSTRAP, BOOTSTRAP_URL, DOH_URL, rdap_domain

pytestmark = pytest.mark.anyio

VERISIGN = "https://rdap.verisign.com/com/v1/domain/"


# sanitize and cache


def test_clean_strips_control_and_truncates() -> None:
    assert clean("a\x00b\nc\x1bd") == ("ab cd", False)
    assert clean("x" * 1030) == ("x" * 1024, True)
    assert cap(list(range(60))) == (list(range(50)), True)


def test_cache_expires(clock: FixedClock) -> None:
    cache: TTLCache[int] = TTLCache(clock, ttl_s=300)
    cache.put(("k",), 1)
    clock.advance(seconds=299)
    assert cache.get(("k",)) == 1
    clock.advance(seconds=1)
    assert cache.get(("k",)) is None


# RDAP


def test_bootstrap_keeps_https_only() -> None:
    servers = parse_bootstrap(BOOTSTRAP)
    assert servers["com"] == "https://rdap.verisign.com/com/v1/"
    assert servers["org"] == "https://rdap.publicinterestregistry.org/rdap/"
    with pytest.raises(DomainError):
        parse_bootstrap({"services": [[["x"], ["http://only-http/"]]]})


async def test_lookup_parses_and_drops_contacts(rdap: RdapClient, mock_http: respx.MockRouter) -> None:
    mock_http.get(VERISIGN + "example.com").respond(json=rdap_domain("example.com"))
    result = await rdap.lookup("example.com")
    assert result.registrar == "RESERVED-IANA"
    assert result.nameservers == ["a.iana-servers.net", "b.iana-servers.net"]
    assert result.dnssec is True
    assert result.expires_at is not None and result.expires_at.year == 2027
    assert result.statuses == ["client transfer prohibited", "active"]
    dumped = result.model_dump_json()
    assert "Jane" not in dumped and "private.example" not in dumped


async def test_lookup_is_cached(rdap: RdapClient, mock_http: respx.MockRouter, clock: FixedClock) -> None:
    route = mock_http.get(VERISIGN + "example.com").respond(json=rdap_domain("example.com"))
    assert (await rdap.lookup("example.com")).cached is False
    assert (await rdap.lookup("example.com")).cached is True
    assert route.call_count == 1
    clock.advance(minutes=5)
    assert (await rdap.lookup("example.com")).cached is False
    assert route.call_count == 2


async def test_lookup_bounds_lists(rdap: RdapClient, mock_http: respx.MockRouter) -> None:
    body = rdap_domain("example.com")
    body["status"] = [f"s{i}" for i in range(40)]
    body["nameservers"] = [{"ldhName": f"ns{i}.example.net"} for i in range(30)]
    mock_http.get(VERISIGN + "example.com").respond(json=body)
    result = await rdap.lookup("example.com")
    assert len(result.statuses) == 20 and len(result.nameservers) == 13 and result.truncated


async def test_unsupported_tld_makes_no_domain_query(rdap: RdapClient, mock_http: respx.MockRouter) -> None:
    with pytest.raises(DomainError) as exc:
        await rdap.lookup("acme-bakery.test")
    assert exc.value.code is ErrorCode.RDAP_UNSUPPORTED_TLD
    assert [c.request.url for c in mock_http.calls] == [httpx.URL(BOOTSTRAP_URL)]


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(404), ErrorCode.DOMAIN_NOT_REGISTERED),
        (httpx.Response(503), ErrorCode.UPSTREAM_UNAVAILABLE),
        (httpx.Response(200, text="not json"), ErrorCode.UPSTREAM_UNAVAILABLE),
        (httpx.Response(200, json=[1, 2]), ErrorCode.UPSTREAM_UNAVAILABLE),
    ],
)
async def test_lookup_error_mapping(
    rdap: RdapClient, mock_http: respx.MockRouter, response: httpx.Response, code: ErrorCode
) -> None:
    mock_http.get(VERISIGN + "nope.com").mock(return_value=response)
    with pytest.raises(DomainError) as exc:
        await rdap.lookup("nope.com")
    assert exc.value.code is code


async def test_lookup_timeout_is_upstream_unavailable(rdap: RdapClient, mock_http: respx.MockRouter) -> None:
    mock_http.get(VERISIGN + "slow.com").mock(side_effect=httpx.ConnectTimeout("timeout"))
    with pytest.raises(DomainError) as exc:
        await rdap.lookup("slow.com")
    assert exc.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


async def test_redirect_to_http_rejected(rdap: RdapClient, mock_http: respx.MockRouter) -> None:
    mock_http.get(VERISIGN + "redir.com").respond(301, headers={"location": "http://evil.example/x"})
    mock_http.get("http://evil.example/x").respond(json=rdap_domain("redir.com"))
    with pytest.raises(DomainError) as exc:
        await rdap.lookup("redir.com")
    assert exc.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


async def test_bootstrap_unavailable(http: httpx.AsyncClient, clock: FixedClock) -> None:
    client = RdapClient(
        http, clock, bootstrap_url="https://down.example/dns.json", cache_ttl_s=300, timeout_s=5
    )
    with respx.mock() as router:
        router.get("https://down.example/dns.json").respond(500)
        with pytest.raises(DomainError) as exc:
            await client.lookup("example.com")
    assert exc.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


# DoH


async def test_resolve_parses_answers(doh: DohClient, mock_http: respx.MockRouter) -> None:
    route = mock_http.get(DOH_URL).respond(
        json={
            "Status": 0,
            "Answer": [
                {"name": "www.example.com.", "type": 5, "TTL": 60, "data": "example.com."},
                {"name": "example.com.", "type": 1, "TTL": 300, "data": "93.184.215.14"},
                {"name": "example.com.", "type": 99, "TTL": -1, "data": "x\x00y"},
            ],
        }
    )
    result = await doh.resolve("www.example.com", "A")
    assert result.status == "NOERROR"
    assert [(a.type, a.value) for a in result.answers] == [
        ("CNAME", "example.com."),
        ("A", "93.184.215.14"),
        ("99", "xy"),
    ]
    assert result.answers[2].ttl == 0
    request = route.calls[0].request
    assert request.url.params["name"] == "www.example.com" and request.url.params["type"] == "A"
    assert request.headers["accept"] == "application/dns-json"


@pytest.mark.parametrize(("rcode", "status"), [(3, "NXDOMAIN"), (2, "SERVFAIL"), (5, "SERVFAIL")])
async def test_resolve_status_is_data(
    doh: DohClient, mock_http: respx.MockRouter, rcode: int, status: str
) -> None:
    mock_http.get(DOH_URL).respond(json={"Status": rcode})
    result = await doh.resolve("missing.example.com", "A")
    assert result.status == status and result.answers == []


async def test_resolve_bounds_and_caches(doh: DohClient, mock_http: respx.MockRouter) -> None:
    answers = [{"name": "t.example.com.", "type": 16, "TTL": 60, "data": "y" * 2000} for _ in range(60)]
    route = mock_http.get(DOH_URL).respond(json={"Status": 0, "Answer": answers})
    first = await doh.resolve("t.example.com", "TXT")
    assert len(first.answers) == 50 and first.truncated and first.answers[0].truncated
    assert len(first.answers[0].value) == 1024
    assert (await doh.resolve("t.example.com", "TXT")).cached is True
    assert route.call_count == 1


@pytest.mark.parametrize(
    "side_effect",
    [
        httpx.ReadTimeout("slow"),
        httpx.Response(502),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"no": "status"}),
    ],
)
async def test_resolve_upstream_errors(
    doh: DohClient, mock_http: respx.MockRouter, side_effect: object
) -> None:
    if isinstance(side_effect, httpx.Response):
        mock_http.get(DOH_URL).mock(return_value=side_effect)
    else:
        mock_http.get(DOH_URL).mock(side_effect=side_effect)
    with pytest.raises(DomainError) as exc:
        await doh.resolve("example.com", "A")
    assert exc.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
