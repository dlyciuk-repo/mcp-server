"""Read-only resources: audit://changes (PRD 4.5)."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from domain_ops.domain.models import ApplyResult, RollbackResult
from domain_ops.storage.repository import ChangeRow, Repository
from domain_ops.tools.runner import current_customer

RECENT_CHANGES = 50


def register(mcp: MCPServer, repo: Repository) -> None:
    @mcp.resource(
        "audit://changes",
        name="recent_changes",
        description="The current customer's last 50 DNS changes, newest first.",
        mime_type="application/json",
    )
    def recent_changes() -> str:
        # Static resources get no Context in SDK 2.3; the audit middleware sets the customer.
        customer_id = current_customer()
        entries = [_entry(c) for c in repo.recent_changes(customer_id, RECENT_CHANGES)]
        return json.dumps({"changes": entries})


def _entry(change: ChangeRow) -> dict[str, object]:
    if change.rollback_result_json:
        diff = RollbackResult.model_validate_json(change.rollback_result_json).model_dump(mode="json")["diff"]
    elif change.apply_result_json:
        diff = ApplyResult.model_validate_json(change.apply_result_json).model_dump(mode="json")["diff"]
    else:
        diff = json.loads(change.plan_json)
    return {
        "change_id": change.id,
        "domain": change.domain,
        "status": change.status,
        "created_at": change.created_at,
        "decided_at": change.decided_at,
        "confirmation_outcome": change.confirmation_outcome,
        "diff": diff,
    }
