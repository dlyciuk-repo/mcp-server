"""Write tools: propose_dns_change, apply_dns_change, rollback_dns_change.

Confirmation uses the SDK resolver pattern (docs/decisions.md, D2): a resolver runs before the tool
body, does every precheck, and only then returns `Elicit(...)`. The SDK turns that into an
`InputRequiredResult` (2026-07-28) or a classic `elicitation/create` (older protocols).
"""

# No `from __future__ import annotations`: Resolve(...) refers to closures, so annotations
# must be evaluated at definition time.

from typing import Annotated, Any

from mcp.server.elicitation import (
    AcceptedElicitation,
    CancelledElicitation,
    DeclinedElicitation,
    ElicitationResult,
)
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.resolve import Elicit, Resolve
from mcp_types import CallToolResult, ToolAnnotations
from mcp_types.version import is_version_at_least
from pydantic import BaseModel, Field

from domain_ops.domain.changes import ChangeService
from domain_ops.domain.confirmation import Confirm, Outcome
from domain_ops.domain.errors import DomainError, ErrorCode, ErrorPayload
from domain_ops.domain.models import ApplyResult, ProposeResult, RollbackResult
from domain_ops.domain.operations import operations_json_schema
from domain_ops.tools.runner import ToolRunner, error, ok

PROPOSE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)

MRTR_VERSION = "2026-07-28"
ChangeIdArg = Annotated[str, Field(description="change_id returned by propose_dns_change.")]


class Blocked(BaseModel):
    """A precheck failed before any dialog: the tool body returns it as an error result."""

    payload: ErrorPayload


class Replayed(BaseModel):
    """The change was already done: return the stored result, no dialog (idempotency)."""

    result: ApplyResult | RollbackResult


# Spelled out (not `ElicitationResult[Confirm] | ...`): the SDK passes the full outcome, including
# decline and cancel, only when the union names the ElicitationResult member classes directly.
Gate = AcceptedElicitation[Confirm] | DeclinedElicitation | CancelledElicitation | Blocked | Replayed


def _require_form_elicitation(ctx: Context) -> None:
    caps = ctx.client_capabilities
    elicitation = caps.elicitation if caps is not None else None
    if elicitation is None or (elicitation.form is None and elicitation.url is not None):
        raise DomainError(
            ErrorCode.CONFIRMATION_UNAVAILABLE,
            "This MCP client cannot show confirmation dialogs, so the change cannot be confirmed.",
        )


def _uses_mrtr(ctx: Context) -> bool:
    version = ctx.request_context.protocol_version
    return is_version_at_least(version, MRTR_VERSION) if version else False


def _outcome(answer: ElicitationResult[Confirm]) -> Outcome:
    if isinstance(answer, AcceptedElicitation):
        return "approved" if answer.data.confirm else "not_confirmed"
    if isinstance(answer, DeclinedElicitation):
        return "declined"
    if isinstance(answer, CancelledElicitation):
        return "cancelled"
    return "declined"  # unknown shape: fail closed


def register(
    mcp: MCPServer, runner: ToolRunner, service: ChangeService, *, legacy_elicitation: bool = True
) -> None:
    """`legacy_elicitation=False` on stateless HTTP: there is no session for a mid-call
    `elicitation/create`, so clients older than 2026-07-28 get CONFIRMATION_UNAVAILABLE."""

    def gate(ctx: Context, change_id: str, check: Any, allowed: frozenset[str]) -> Elicit[Confirm] | Gate:
        try:
            runner.guard_arguments(ctx, allowed)
            customer_id = runner.customer_id(ctx)
            outcome = check(customer_id, change_id)
            if not isinstance(outcome, str):
                return Replayed(result=outcome)
            _require_form_elicitation(ctx)
            if not legacy_elicitation and not _uses_mrtr(ctx):
                raise DomainError(
                    ErrorCode.CONFIRMATION_UNAVAILABLE,
                    "Confirmations over stateless HTTP need an MCP client on protocol 2026-07-28 or newer.",
                )
            return Elicit(outcome, Confirm)
        except DomainError as exc:
            return Blocked(payload=exc.payload)

    def ask_apply(change_id: str, ctx: Context) -> Elicit[Confirm] | Gate:
        return gate(ctx, change_id, service.check_apply, frozenset({"change_id"}))

    def ask_rollback(change_id: str, ctx: Context) -> Elicit[Confirm] | Gate:
        return gate(ctx, change_id, service.check_rollback, frozenset({"change_id"}))

    async def finish(ctx: Context, change_id: str, answer: Gate, write: Any, verb: str) -> CallToolResult:
        # A resolver value that is not Elicit(...) reaches the tool wrapped as AcceptedElicitation(data=...).
        if isinstance(answer, AcceptedElicitation) and isinstance(answer.data, Blocked | Replayed):
            answer = answer.data
        if isinstance(answer, Blocked):
            return error(answer.payload)
        if isinstance(answer, Replayed):
            return ok(answer.result, f"Change {change_id} was already {verb}; nothing was written again.")

        async def handler(customer_id: str) -> tuple[BaseModel, str]:
            result = write(customer_id, change_id, _outcome(answer))
            return (
                result,
                f"Change {change_id} {verb} in {result.domain}; zone version {result.zone_version}.",
            )

        return await runner.run(ctx, frozenset({"change_id"}), handler)

    @mcp.tool(annotations=PROPOSE)
    async def propose_dns_change(
        domain: Annotated[str, Field(description="One of the customer's domains.")],
        changes: Annotated[
            list[dict[str, Any]],
            Field(
                description="1-10 operations: create, update (value/ttl/priority only) or delete.",
                json_schema_extra=operations_json_schema(),
            ),
        ],
        ctx: Context,
    ) -> Annotated[CallToolResult, ProposeResult]:
        """Validate DNS changes and store them as a proposal. Changes nothing in the zone.

        Returns a change_id, a before/after diff and an expiry time (10 minutes). Show the diff to the
        user, then call apply_dns_change: the user confirms in a dialog built by the server.
        Read the zone with list_dns_records first: update and delete need a record_id.
        """

        async def handler(customer_id: str) -> tuple[BaseModel, str]:
            result = service.propose(customer_id, domain, changes)
            return result, (
                f"Proposal {result.change_id} for {result.domain}: {len(result.diff)} operation(s), "
                f"expires {result.expires_at.isoformat()}. Call apply_dns_change to ask the user to confirm."
            )

        return await runner.run(ctx, frozenset({"domain", "changes"}), handler)

    @mcp.tool(annotations=WRITE)
    async def apply_dns_change(
        change_id: ChangeIdArg,
        answer: Annotated[Gate, Resolve(ask_apply)],
        ctx: Context,
    ) -> Annotated[CallToolResult, ApplyResult]:
        """Apply a proposal after the user confirms it in a dialog shown by their MCP client.

        Applying the same change again returns the stored result without a second dialog.
        If the user declines, do not retry without a new request from them.
        """
        return await finish(ctx, change_id, answer, service.apply, "applied")

    @mcp.tool(annotations=WRITE)
    async def rollback_dns_change(
        change_id: ChangeIdArg,
        answer: Annotated[Gate, Resolve(ask_rollback)],
        ctx: Context,
    ) -> Annotated[CallToolResult, RollbackResult]:
        """Restore the zone to its state before an applied change, after the user confirms.

        Fails with ROLLBACK_CONFLICT if the same records were changed again afterwards.
        """
        return await finish(ctx, change_id, answer, service.rollback, "rolled back")
