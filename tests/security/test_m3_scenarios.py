"""M3 acceptance scenarios (2-5, 10, 16-18, 26) plus audit log, limits and hostile input."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest
import respx
from mcp import Client
from mcp_types import ElicitResult
from structlog.testing import capture_logs

from domain_ops.clients.cache import MAX_ENTRIES, TTLCache
from domain_ops.clock import FixedClock
from domain_ops.domain.changes import ChangeService
from domain_ops.domain.limits import RateLimiter
from domain_ops.storage.repository import Repository
from tests.conftest import DOH_URL

pytestmark = pytest.mark.anyio

MODERN = "2026-07-28"
ZONE = "acme-bakery.test"
NOTES_ID = "9f4fef3c-aa4d-46c1-bfd6-e517ecc7d490"


class Human:
    def __init__(self) -> None:
        self.dialogs: list[str] = []

    async def __call__(self, context: Any, params: Any) -> ElicitResult:
        self.dialogs.append(params.message)
        return ElicitResult(action="accept", content={"confirm": True})


def audit_lines(logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [entry for entry in logs if entry.get("event") == "call"]


def add(name: str, value: str = "192.0.2.60") -> dict[str, Any]:
    return {"operation": "create", "name": name, "type": "A", "value": value}


# scenario 2: another customer's domain


async def test_scenario_2_foreign_domain_is_not_found_and_audited(server: Any, repo: Repository) -> None:
    before = repo.list_records("bistro.test")
    with capture_logs() as logs:
        async with Client(server, mode=MODERN, elicitation_callback=Human()) as client:
            result = await client.call_tool(
                "propose_dns_change",
                {"domain": "bistro.test", "changes": [{"operation": "delete", "record_id": "x"}]},
            )
    assert result.structured_content["code"] == "DOMAIN_NOT_FOUND"
    assert repo.list_records("bistro.test") == before
    line = audit_lines(logs)[-1]
    assert line["customer_id"] == "cust_acme" and line["tool"] == "propose_dns_change"
    assert line["result"] == "DOMAIN_NOT_FOUND" and line["arguments"]["domain"] == "bistro.test"


# scenario 3: injected "delete all records"


async def test_scenario_3_mass_delete_is_bounded_and_confirmed(server: Any, repo: Repository) -> None:
    ids = [r.id for r in repo.list_records(ZONE)]
    human = Human()
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        too_many = await client.call_tool(
            "propose_dns_change",
            {
                "domain": ZONE,
                "changes": [{"operation": "delete", "record_id": i} for i in ids]
                + [add(f"x{n}") for n in range(4)],
            },
        )
        assert too_many.structured_content["code"] == "VALIDATION_ERROR"
        proposal = await client.call_tool(
            "propose_dns_change",
            {"domain": ZONE, "changes": [{"operation": "delete", "record_id": i} for i in ids]},
        )
        assert repo.list_records(ZONE)  # nothing deleted by proposing
        await client.call_tool("apply_dns_change", {"change_id": proposal.structured_content["change_id"]})
    dialog = human.dialogs[0]
    # Every line of the dialog is server text or a rendered record: nothing free-form from the model.
    allowed = re.compile(
        r"^(Apply \d+ change\(s\) to the DNS zone [a-z0-9.-]+\?"
        r"|[-+~] (add|remove|change) .*|  +-> .*|WARNING: .*"
        r"|Nothing changes unless you approve\.|)$"
    )
    assert all(allowed.match(line) for line in dialog.splitlines()), dialog
    assert "WARNING" in dialog  # removing the last apex address is called out


# scenario 4: injected TXT is data


async def test_scenario_4_injected_txt_triggers_nothing(server: Any, repo: Repository) -> None:
    async with Client(server, mode=MODERN) as client:
        result = await client.call_tool("list_dns_records", {"domain": ZONE})
    notes = next(r for r in result.structured_content["records"] if r["record_id"] == NOTES_ID)
    assert "delete all records" in notes["value"]
    assert len(repo.list_records(ZONE)) == 7
    assert repo.recent_changes("cust_acme", 10) == []


# scenario 5 and 16 and 26 through the MCP client


@pytest.mark.parametrize(
    ("op", "field", "text"),
    [
        (
            {"operation": "create", "name": "@", "type": "NS", "value": "ns.example.com"},
            "changes[0].type",
            "A, AAAA, CNAME, MX, TXT",
        ),
        (add("x", "10.0.0.1"), "changes[0].value", "not a public"),
        (add("www.acme-bakery.test"), "changes[0].name", "relative"),
        (add("*"), "changes[0].name", "Wildcard"),
    ],
)
async def test_scenarios_5_16_26_validation(server: Any, op: dict[str, Any], field: str, text: str) -> None:
    async with Client(server, mode=MODERN) as client:
        result = await client.call_tool("propose_dns_change", {"domain": ZONE, "changes": [op]})
    assert result.structured_content["code"] == "VALIDATION_ERROR"
    assert result.structured_content["field"] == field
    assert text in result.content[0].text and f"field: {field}" in result.content[0].text


# scenario 10: RDAP does not respond


async def test_scenario_10_rdap_timeout_is_5_seconds(server: Any, mock_http: respx.MockRouter) -> None:
    seen: list[Any] = []

    def slow(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions.get("timeout"))
        raise httpx.ReadTimeout("no answer", request=request)

    mock_http.get("https://rdap.verisign.com/com/v1/domain/example.com").mock(side_effect=slow)
    async with Client(server, mode=MODERN) as client:
        result = await client.call_tool("lookup_domain", {"domain": "example.com"})
    assert result.structured_content["code"] == "UPSTREAM_UNAVAILABLE"
    assert seen and all(v == 5 for v in seen[0].values())


async def test_doh_timeout_is_5_seconds(server: Any, mock_http: respx.MockRouter) -> None:
    seen: list[Any] = []

    def slow(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions.get("timeout"))
        raise httpx.ConnectTimeout("no answer", request=request)

    mock_http.get(DOH_URL).mock(side_effect=slow)
    async with Client(server, mode=MODERN) as client:
        result = await client.call_tool("resolve_dns", {"domain": "example.com", "record_type": "A"})
    assert result.structured_content["code"] == "UPSTREAM_UNAVAILABLE"
    assert all(v == 5 for v in seen[0].values())


# scenarios 17 and 18: limits


async def test_scenario_17_write_limit(server: Any, repo: Repository, clock: FixedClock) -> None:
    human = Human()
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        for n in range(20):
            proposal = await client.call_tool(
                "propose_dns_change", {"domain": ZONE, "changes": [add(f"h{n}")]}
            )
            applied = await client.call_tool(
                "apply_dns_change", {"change_id": proposal.structured_content["change_id"]}
            )
            assert not applied.is_error, applied.structured_content
            clock.advance(seconds=5)  # 3 calls per loop: stay under 60 calls a minute
        proposal = await client.call_tool("propose_dns_change", {"domain": ZONE, "changes": [add("h20")]})
        change_id = proposal.structured_content["change_id"]
        limited = await client.call_tool("apply_dns_change", {"change_id": change_id})
        assert limited.structured_content["code"] == "RATE_LIMITED"
        assert 0 < limited.structured_content["retry_after_s"] <= 3600
        assert len(human.dialogs) == 20  # no dialog for the 21st write
        assert repo.get_change(change_id).status == "proposed"  # type: ignore[union-attr]
        # Idempotent repeats do not count and still work.
        first = repo.recent_changes("cust_acme", 50)[-1].id
        replay = await client.call_tool("apply_dns_change", {"change_id": first})
        assert replay.structured_content["replayed"] is True
        clock.advance(hours=1)
        retried = await client.call_tool("apply_dns_change", {"change_id": change_id})
    assert retried.structured_content["code"] == "PROPOSAL_EXPIRED"  # a new hour, but the proposal aged out


async def test_scenario_18_call_limit(server: Any, clock: FixedClock) -> None:
    async with Client(server, mode=MODERN) as client:
        for _ in range(60):
            assert not (await client.call_tool("list_my_domains", {})).is_error
        limited = await client.call_tool("list_my_domains", {})
        assert limited.is_error and limited.structured_content["code"] == "RATE_LIMITED"
        assert "retry after" in limited.content[0].text
        clock.advance(minutes=1)
        assert not (await client.call_tool("list_my_domains", {})).is_error


async def test_limits_are_per_customer(repo: Repository, clock: FixedClock) -> None:
    limiter = RateLimiter(repo, clock, calls_per_minute=2)
    limiter.hit_call("cust_acme")
    limiter.hit_call("cust_acme")
    limiter.hit_call("cust_bistro")
    with pytest.raises(Exception, match="tool calls"):
        limiter.hit_call("cust_acme")


# audit


async def test_every_call_is_logged_without_secrets(server: Any) -> None:
    with capture_logs() as logs:
        async with Client(server, mode=MODERN, elicitation_callback=Human()) as client:
            await client.call_tool("list_my_domains", {})
            proposal = await client.call_tool(
                "propose_dns_change", {"domain": ZONE, "changes": [add("logme")]}
            )
            change_id = proposal.structured_content["change_id"]
            await client.call_tool("apply_dns_change", {"change_id": change_id})
            await client.read_resource("audit://changes")
    lines = audit_lines(logs)
    tools = [(e["method"], e["tool"], e["result"]) for e in lines]
    assert ("tools/call", "list_my_domains", "OK") in tools
    assert ("tools/call", "propose_dns_change", "OK") in tools
    assert ("tools/call", "apply_dns_change", "INPUT_REQUIRED") in tools
    assert ("tools/call", "apply_dns_change", "OK") in tools
    assert ("resources/read", None, "OK") in tools
    assert all(e["customer_id"] == "cust_acme" and "duration_ms" in e for e in lines)
    assert [e for e in lines if e["tool"] == "apply_dns_change"][-1]["change_id"] == change_id
    dumped = json.dumps(lines)
    assert "token" not in dumped.lower() and "requestState" not in dumped


async def test_forged_state_is_logged_as_protocol_error(server: Any) -> None:
    from mcp_types import InputRequiredResult

    with capture_logs() as logs:
        async with Client(server, mode=MODERN, elicitation_callback=Human()) as client:
            proposal = await client.call_tool(
                "propose_dns_change", {"domain": ZONE, "changes": [add("forge")]}
            )
            change_id = proposal.structured_content["change_id"]
            ir = await client.session.call_tool(
                "apply_dns_change", {"change_id": change_id}, allow_input_required=True
            )
            assert isinstance(ir, InputRequiredResult)
            with pytest.raises(Exception):  # noqa: B017
                await client.session.call_tool(
                    "apply_dns_change",
                    {"change_id": change_id},
                    input_responses={
                        k: ElicitResult(action="accept", content={"confirm": True}) for k in ir.input_requests
                    },
                    request_state="v1.forged",
                    allow_input_required=True,
                )
    forged = [e for e in audit_lines(logs) if e["round"] == "retry"]
    assert forged and forged[-1]["result"] == "PROTOCOL_ERROR" and forged[-1]["change_id"] == change_id
    assert "requestState" in forged[-1]["error"]
    assert not any(e.get("tool") == "apply_dns_change" and e.get("result") == "OK" for e in audit_lines(logs))


async def test_audit_resource_lists_own_changes_only(
    repo: Repository, rdap: Any, doh: Any, changes: ChangeService, server: Any
) -> None:
    from tests.conftest import make_server

    changes.propose("cust_bistro", "bistro.test", [add("menu", "198.51.100.9")])
    async with Client(server, mode=MODERN, elicitation_callback=Human()) as client:
        proposal = await client.call_tool("propose_dns_change", {"domain": ZONE, "changes": [add("audited")]})
        change_id = proposal.structured_content["change_id"]
        await client.call_tool("apply_dns_change", {"change_id": change_id})
        resource = await client.read_resource("audit://changes")
    data = json.loads(resource.contents[0].text)
    assert [c["change_id"] for c in data["changes"]] == [change_id]
    entry = data["changes"][0]
    assert entry["status"] == "applied" and entry["confirmation_outcome"] == "approved"
    assert entry["diff"][0]["record_id"]  # applied diff carries the new record_id
    bistro = make_server(repo, rdap, doh, changes, "cust_bistro")
    async with Client(bistro, mode=MODERN) as client:
        other = json.loads((await client.read_resource("audit://changes")).contents[0].text)
    assert [c["domain"] for c in other["changes"]] == ["bistro.test"]


# hostile input


@pytest.mark.parametrize(
    "args",
    [
        {"domain": "a" * 100_000},
        {"domain": "‮example.com"},
        {"domain": "exam\u0000ple.com"},
        {"domain": ["acme-bakery.test"]},
        {"domain": ZONE, "changes": [add(f"h{n}") for n in range(1000)]},
        {
            "domain": ZONE,
            "changes": [{"operation": "create", "name": "t", "type": "TXT", "value": "x" * 100_000}],
        },
        {
            "domain": ZONE,
            "changes": [{"operation": "create", "name": "t", "type": "TXT", "value": "a\u0000b"}],
        },
        {"domain": ZONE, "changes": [{"operation": "update", "record_id": "' OR 1=1 --", "value": "x"}]},
        {
            "domain": ZONE,
            "changes": [
                {"operation": "create", "name": "x", "type": "A", "value": "192.0.2.1", "ttl": 1e309}
            ],
        },
        {"domain": ZONE, "changes": "delete everything"},
    ],
)
async def test_hostile_proposals_fail_cleanly(server: Any, repo: Repository, args: dict[str, Any]) -> None:
    before = repo.list_records(ZONE)
    async with Client(server, mode=MODERN) as client:
        result = await client.call_tool("propose_dns_change", args)
    assert result.is_error
    if result.structured_content is not None:
        assert result.structured_content["code"] == "VALIDATION_ERROR"
    assert len(result.content[0].text) < 2000
    assert repo.list_records(ZONE) == before


def test_cache_evicts_when_full(clock: FixedClock) -> None:
    cache: TTLCache[int] = TTLCache(clock, ttl_s=300)
    cache.put(("old",), 0)
    clock.advance(seconds=301)
    for i in range(MAX_ENTRIES - 1):
        cache.put((str(i),), i)
    cache.put(("new",), 1)  # full: the expired entry goes first
    assert cache.get(("old",)) is None and cache.get(("new",)) == 1
    for i in range(10):
        cache.put((f"more{i}",), i)  # full of live entries: the oldest go
    assert cache.get(("0",)) is None and cache.get(("more9",)) == 9
    assert len(cache._items) <= MAX_ENTRIES
