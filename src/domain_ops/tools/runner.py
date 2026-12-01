"""Thin layer every tool goes through: argument guard, identity, error mapping.

M3 adds audit logging and rate limits here, so every tool gets them at once.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from typing import Any, Protocol

from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel

from domain_ops.domain.errors import DomainError, ErrorPayload, validation_error

Handler = Callable[[str], Awaitable[tuple[BaseModel, str]]]

# Customer of the request being handled; set by the audit middleware for every audited request.
_CURRENT_CUSTOMER: ContextVar[str | None] = ContextVar("domain_ops_customer", default=None)


def set_current_customer(customer_id: str | None) -> object:
    return _CURRENT_CUSTOMER.set(customer_id)


def reset_current_customer(token: object) -> None:
    _CURRENT_CUSTOMER.reset(token)  # type: ignore[arg-type]


def current_customer() -> str:
    customer_id = _CURRENT_CUSTOMER.get()
    if customer_id is None:
        raise RuntimeError("No customer bound to this request.")  # fail closed
    return customer_id


class Identity(Protocol):
    """Resolves the customer of the current request. Never from tool arguments."""

    def customer_id(self, ctx: Context) -> str: ...

    def principal(self, ctx: Any) -> str:
        """Same customer, from the low-level request context (used to bind requestState)."""
        ...


class StaticIdentity:
    """stdio: one customer per server process, resolved from the token at startup."""

    def __init__(self, customer_id: str) -> None:
        self._customer_id = customer_id

    def customer_id(self, ctx: Context) -> str:
        return self._customer_id

    def principal(self, ctx: Any) -> str:
        return self._customer_id


def ok(model: BaseModel, text: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=model.model_dump(mode="json"),
    )


def error(exc: DomainError | ErrorPayload) -> CallToolResult:
    payload = exc.payload if isinstance(exc, DomainError) else exc
    return CallToolResult(
        content=[TextContent(type="text", text=error_text(payload))],
        structured_content=payload.model_dump(mode="json", exclude_none=True),
        is_error=True,
    )


def error_text(payload: ErrorPayload) -> str:
    """Everything the model needs, in the text too: some clients show only the text part."""
    details = []
    if payload.field is not None:
        details.append(f"field: {payload.field}")
    if payload.retry_after_s is not None:
        details.append(f"retry after: {payload.retry_after_s} s")
    if payload.current_status is not None:
        details.append(f"current status: {payload.current_status}")
    suffix = f" ({'; '.join(details)})" if details else ""
    return f"{payload.code}{suffix}: {payload.message} {payload.hint}"


def raw_arguments(ctx: Context) -> Mapping[str, Any]:
    params = ctx.request_context.params or {}
    args = params.get("arguments")
    return args if isinstance(args, Mapping) else {}


class ToolRunner:
    def __init__(self, identity: Identity) -> None:
        self._identity = identity

    def customer_id(self, ctx: Context) -> str:
        return self._identity.customer_id(ctx)

    def guard_arguments(self, ctx: Context, allowed: frozenset[str]) -> None:
        unknown = sorted(set(raw_arguments(ctx)) - allowed)
        if unknown:
            # The SDK silently drops unknown top-level arguments (docs/decisions.md, D2).
            raise validation_error(
                unknown[0],
                f"Unknown argument: {unknown[0]}.",
                hint=f"Allowed arguments: {', '.join(sorted(allowed)) or 'none'}.",
            )

    async def run(self, ctx: Context, allowed: frozenset[str], handler: Handler) -> CallToolResult:
        try:
            self.guard_arguments(ctx, allowed)
            model, text = await handler(self.customer_id(ctx))
        except DomainError as exc:
            return error(exc)
        return ok(model, text)
