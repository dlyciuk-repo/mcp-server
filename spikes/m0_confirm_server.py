"""M0 spike: confirmation flow on mcp SDK 2.3 (throwaway, not shipped).

Questions answered by spikes/test_m0_confirm.py:
- Can a tool elicit via Resolve/Elicit on both 2026-07-28 (MRTR) and legacy clients?
- Is requestState sealed and bound to the tool name + arguments (= operation + change_id)?
- Can a resolver skip elicitation (idempotent replay) and raise ToolError before asking?
- Annotations, structured output and error results with a stable code.
"""

from __future__ import annotations

import os
from typing import Annotated, Any

from mcp.server.elicitation import (
    AcceptedElicitation,
    CancelledElicitation,
    DeclinedElicitation,
    ElicitationResult,
)
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resolve import Elicit, Resolve
from mcp.server.request_state import RequestStateSecurity
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

CUSTOMER = "cust_acme"

# change_id -> {"owner", "status", "result"}
CHANGES: dict[str, dict[str, Any]] = {}
ELICIT_COUNT = {"n": 0}


def reset() -> None:
    CHANGES.clear()
    CHANGES["chg-1"] = {"owner": CUSTOMER, "status": "proposed", "result": None}
    CHANGES["chg-other"] = {"owner": "cust_bistro", "status": "proposed", "result": None}
    ELICIT_COUNT["n"] = 0


class Confirm(BaseModel):
    confirm: bool = Field(default=False, description="I approve this change")


class ApplyResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    change_id: str
    status: str
    replayed: bool


def _owned(change_id: str) -> dict[str, Any]:
    change = CHANGES.get(change_id)
    if change is None or change["owner"] != CUSTOMER:
        raise ToolError("CHANGE_NOT_FOUND")
    return change


def _require_form_elicitation(ctx: Context) -> None:
    caps = ctx.client_capabilities
    el = caps.elicitation if caps is not None else None
    if el is None or (el.form is None and el.url is not None):
        raise ToolError("CONFIRMATION_UNAVAILABLE")


def ask_apply(change_id: str, ctx: Context) -> Elicit[Confirm] | ElicitationResult[Confirm]:
    """Runs before the tool body: checks first, asks only when needed."""
    change = _owned(change_id)
    if change["status"] == "applied":
        # Idempotent replay: no dialog. Return a synthetic outcome the tool recognises.
        return AcceptedElicitation(data=Confirm(confirm=True))
    _require_form_elicitation(ctx)
    ELICIT_COUNT["n"] += 1
    return Elicit(f"Apply change {change_id} to acme-bakery.test? (server-built text)", Confirm)


def ask_rollback(change_id: str, ctx: Context) -> Elicit[Confirm]:
    _owned(change_id)
    _require_form_elicitation(ctx)
    return Elicit(f"Roll back change {change_id}?", Confirm)


mcp = MCPServer(
    "domain-ops-spike",
    request_state_security=RequestStateSecurity(
        keys=[os.urandom(32)],
        ttl=300,
        bind_principal=lambda ctx: CUSTOMER,
    ),
)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
    ),
)
def apply_dns_change(
    change_id: str,
    confirmation: Annotated[ElicitationResult[Confirm], Resolve(ask_apply)],
) -> ApplyResult:
    """Apply a proposed DNS change after human confirmation."""
    change = _owned(change_id)
    if change["status"] == "applied":
        return ApplyResult(change_id=change_id, status="applied", replayed=True)
    if isinstance(confirmation, DeclinedElicitation | CancelledElicitation) or not (
        isinstance(confirmation, AcceptedElicitation) and confirmation.data.confirm
    ):
        change["status"] = "declined"
        raise ToolError("CONFIRMATION_DECLINED")
    change["status"] = "applied"
    return ApplyResult(change_id=change_id, status="applied", replayed=False)


@mcp.tool()
def rollback_dns_change(
    change_id: str,
    confirmation: Annotated[ElicitationResult[Confirm], Resolve(ask_rollback)],
) -> ApplyResult:
    """Roll back an applied change."""
    return ApplyResult(change_id=change_id, status="rolled_back", replayed=False)


@mcp.tool()
def structured_error() -> CallToolResult:
    """Return an error result with a stable code in structured content."""
    return CallToolResult(
        content=[TextContent(type="text", text="Domain not found. Use list_my_domains.")],
        structured_content={"code": "DOMAIN_NOT_FOUND", "hint": "Use list_my_domains"},
        is_error=True,
    )


if __name__ == "__main__":
    reset()
    mcp.run()
