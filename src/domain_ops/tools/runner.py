"""Thin layer every tool goes through: argument guard, identity, error mapping.

M3 adds audit logging and rate limits here, so every tool gets them at once.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel

from domain_ops.domain.errors import DomainError, validation_error

Handler = Callable[[str], Awaitable[tuple[BaseModel, str]]]


class Identity(Protocol):
    """Resolves the customer of the current request. Never from tool arguments."""

    def customer_id(self, ctx: Context) -> str: ...


class StaticIdentity:
    """stdio: one customer per server process, resolved from the token at startup."""

    def __init__(self, customer_id: str) -> None:
        self._customer_id = customer_id

    def customer_id(self, ctx: Context) -> str:
        return self._customer_id


def ok(model: BaseModel, text: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=model.model_dump(mode="json"),
    )


def error(exc: DomainError) -> CallToolResult:
    payload = exc.payload
    return CallToolResult(
        content=[TextContent(type="text", text=f"{payload.code}: {payload.message} {payload.hint}")],
        structured_content=payload.model_dump(mode="json", exclude_none=True),
        is_error=True,
    )


def raw_arguments(ctx: Context) -> Mapping[str, Any]:
    params = ctx.request_context.params or {}
    args = params.get("arguments")
    return args if isinstance(args, Mapping) else {}


class ToolRunner:
    def __init__(self, identity: Identity) -> None:
        self._identity = identity

    async def run(self, ctx: Context, allowed: frozenset[str], handler: Handler) -> CallToolResult:
        try:
            unknown = sorted(set(raw_arguments(ctx)) - allowed)
            if unknown:
                # The SDK silently drops unknown top-level arguments (docs/decisions.md, D2).
                raise validation_error(
                    unknown[0],
                    f"Unknown argument: {unknown[0]}.",
                    hint=f"Allowed arguments: {', '.join(sorted(allowed)) or 'none'}.",
                )
            customer_id = self._identity.customer_id(ctx)
            model, text = await handler(customer_id)
        except DomainError as exc:
            return error(exc)
        return ok(model, text)
