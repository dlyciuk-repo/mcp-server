"""Stateless Streamable HTTP with Bearer tokens (M4, scenario 25)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import ElicitResult
from structlog.testing import capture_logs

from domain_ops.auth import issue_token
from domain_ops.clients.doh import DohClient
from domain_ops.clients.rdap import RdapClient
from domain_ops.clock import FixedClock
from domain_ops.domain.changes import ChangeService
from domain_ops.domain.limits import RateLimiter
from domain_ops.http import RequestIdentity, build_http_app
from domain_ops.server import Deps
from domain_ops.storage.repository import Repository
from tests.conftest import STATE_KEY

pytestmark = pytest.mark.anyio

URL = "http://localhost/mcp"
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/list",
    "params": {},
}


@pytest.fixture
def app(repo: Repository, rdap: RdapClient, doh: DohClient, changes: ChangeService, clock: FixedClock) -> Any:
    deps = Deps(
        repo=repo,
        rdap=rdap,
        doh=doh,
        identity=RequestIdentity(),
        changes=changes,
        request_state_key=STATE_KEY,
        limiter=RateLimiter(repo, clock),
    )
    return build_http_app(deps)


@pytest.fixture
def tokens(repo: Repository, clock: FixedClock) -> dict[str, str]:
    return {
        "acme": issue_token(repo, clock, "cust_acme", "acme"),
        "bistro": issue_token(repo, clock, "cust_bistro", "bistro"),
    }


@asynccontextmanager
async def running(app: Any) -> AsyncIterator[None]:
    async with app._app.router.lifespan_context(app._app):  # the SDK's session manager task group
        yield


def http(app: Any, token: str | None) -> httpx2.AsyncClient:
    headers = {"authorization": f"Bearer {token}"} if token else {}
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), headers=headers, base_url="http://localhost"
    )


async def mcp_client(app: Any, token: str, **kwargs: Any) -> Client:
    return Client(streamable_http_client(URL, http_client=http(app, token)), **kwargs)


@pytest.mark.parametrize("header", [None, "Bearer ", "Basic dXNlcjpwYXNz", "Bearer not-a-real-token"])
async def test_scenario_25_unauthorized(app: Any, header: str | None) -> None:
    headers = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
    if header:
        headers["authorization"] = header
    with capture_logs() as logs:
        async with running(app), http(app, None) as client:
            response = await client.post("/mcp", json=INIT, headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")
    assert not any(e.get("event") == "call" for e in logs)  # no tool or MCP method ran
    assert "not-a-real-token" not in str(logs)


async def test_each_request_is_its_own_customer(app: Any, tokens: dict[str, str]) -> None:
    async with running(app):
        async with await mcp_client(app, tokens["acme"], mode="2026-07-28") as client:
            acme = await client.call_tool("list_my_domains", {})
        async with await mcp_client(app, tokens["bistro"], mode="2026-07-28") as client:
            bistro = await client.call_tool("list_my_domains", {})
            foreign = await client.call_tool("list_dns_records", {"domain": "acme-bakery.test"})
    assert [d["domain"] for d in acme.structured_content["domains"]] == ["acme-bakery.test", "example.com"]
    assert [d["domain"] for d in bistro.structured_content["domains"]] == ["bistro.test"]
    assert foreign.structured_content["code"] == "DOMAIN_NOT_FOUND"


async def test_confirmation_round_trip_over_stateless_http(
    app: Any, tokens: dict[str, str], repo: Repository
) -> None:
    dialogs: list[str] = []

    async def human(context: Any, params: Any) -> ElicitResult:
        dialogs.append(params.message)
        return ElicitResult(action="accept", content={"confirm": True})

    async with (
        running(app),
        await mcp_client(app, tokens["acme"], mode="2026-07-28", elicitation_callback=human) as client,
    ):
        proposal = await client.call_tool(
            "propose_dns_change",
            {
                "domain": "acme-bakery.test",
                "changes": [{"operation": "create", "name": "api", "type": "A", "value": "192.0.2.70"}],
            },
        )
        applied = await client.call_tool(
            "apply_dns_change", {"change_id": proposal.structured_content["change_id"]}
        )
    assert not applied.is_error, applied.structured_content
    assert len(dialogs) == 1
    assert ("api", "A", "192.0.2.70") in {
        (r.name, r.type, r.value) for r in repo.list_records("acme-bakery.test")
    }


async def test_state_from_one_customer_rejected_for_another(app: Any, tokens: dict[str, str]) -> None:
    from mcp_types import InputRequiredResult

    async with running(app):
        async with await mcp_client(
            app, tokens["acme"], mode="2026-07-28", elicitation_callback=_accept
        ) as client:
            proposal = await client.call_tool(
                "propose_dns_change",
                {
                    "domain": "acme-bakery.test",
                    "changes": [{"operation": "create", "name": "x", "type": "A", "value": "192.0.2.71"}],
                },
            )
            change_id = proposal.structured_content["change_id"]
            ir = await client.session.call_tool(
                "apply_dns_change", {"change_id": change_id}, allow_input_required=True
            )
            assert isinstance(ir, InputRequiredResult)
        async with await mcp_client(
            app, tokens["bistro"], mode="2026-07-28", elicitation_callback=_accept
        ) as client:
            with pytest.raises(Exception, match="requestState"):
                await client.session.call_tool(
                    "apply_dns_change",
                    {"change_id": change_id},
                    input_responses={
                        k: ElicitResult(action="accept", content={"confirm": True}) for k in ir.input_requests
                    },
                    request_state=ir.request_state,
                    allow_input_required=True,
                )


async def test_legacy_client_over_stateless_http_cannot_confirm(
    app: Any, tokens: dict[str, str], repo: Repository
) -> None:
    async with (
        running(app),
        await mcp_client(app, tokens["acme"], mode="legacy", elicitation_callback=_accept) as client,
    ):
        proposal = await client.call_tool(
            "propose_dns_change",
            {
                "domain": "acme-bakery.test",
                "changes": [{"operation": "create", "name": "y", "type": "A", "value": "192.0.2.72"}],
            },
        )
        result = await client.call_tool(
            "apply_dns_change", {"change_id": proposal.structured_content["change_id"]}
        )
    assert result.structured_content["code"] == "CONFIRMATION_UNAVAILABLE"
    assert "y" not in {r.name for r in repo.list_records("acme-bakery.test")}


async def test_foreign_host_header_is_rejected(app: Any, tokens: dict[str, str]) -> None:
    """DNS rebinding protection: only local Host headers by default."""
    headers = {
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
        "authorization": f"Bearer {tokens['acme']}",
        "host": "evil.example",
    }
    async with running(app), http(app, None) as client:
        response = await client.post("/mcp", json=INIT, headers=headers)
    assert response.status_code in (400, 421)


async def _accept(context: Any, params: Any) -> ElicitResult:
    return ElicitResult(action="accept", content={"confirm": True})
