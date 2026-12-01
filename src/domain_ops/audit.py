"""Call audit (PRD 5.9) and the per-minute call limit, as one SDK middleware around every request.

Every `tools/call` and `resources/read` is logged as one JSON line: time, customer_id, method, tool or
resource, arguments, result code, change_id, duration. Tokens never pass through here: identity is
resolved from the connection, not from arguments.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Mapping
from typing import Any, TextIO

import structlog
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp_types import CallToolResult, InputRequiredResult, TextContent

from domain_ops.clients.sanitize import clean_text
from domain_ops.domain.errors import DomainError
from domain_ops.domain.limits import RateLimiter
from domain_ops.tools.runner import Identity, error_text, reset_current_customer, set_current_customer

AUDITED_METHODS = frozenset({"tools/call", "resources/read"})
MAX_LOGGED_VALUE = 200


def configure_logging(stream: TextIO = sys.stderr) -> None:
    """JSON lines on stderr (stdout belongs to the stdio transport)."""
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.PrintLoggerFactory(stream),
        cache_logger_on_first_use=True,
    )


class AuditMiddleware:
    def __init__(self, identity: Identity, limiter: RateLimiter) -> None:
        self._identity = identity
        self._limiter = limiter
        self._log = structlog.get_logger("domain_ops.audit")

    async def __call__(self, ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
        if ctx.method not in AUDITED_METHODS:
            return await call_next(ctx)
        params: Mapping[str, Any] = ctx.params or {}
        arguments = params.get("arguments") if ctx.method == "tools/call" else {"uri": params.get("uri")}
        entry: dict[str, Any] = {
            "method": ctx.method,
            "tool": params.get("name") if ctx.method == "tools/call" else None,
            "arguments": summarize(arguments),
            "round": "retry" if params.get("requestState") or params.get("request_state") else "first",
        }
        started = time.monotonic()
        bound: object | None = None
        try:
            customer_id = self._identity.principal(ctx)
            entry["customer_id"] = customer_id
            bound = set_current_customer(customer_id)
            if ctx.method == "tools/call":
                try:
                    self._limiter.hit_call(customer_id)
                except DomainError as exc:
                    entry["result"] = exc.code.value
                    return CallToolResult(
                        content=[TextContent(type="text", text=error_text(exc.payload))],
                        structured_content=exc.payload.model_dump(mode="json", exclude_none=True),
                        is_error=True,
                    )
            result = await call_next(ctx)
            entry["result"], change_id = outcome(result)
            entry["change_id"] = change_id or _change_id_from(arguments)
            return result
        except Exception as exc:
            entry["result"] = "PROTOCOL_ERROR"
            entry["error"] = clean_text(str(exc), MAX_LOGGED_VALUE)
            entry["change_id"] = _change_id_from(arguments)
            raise
        finally:
            if bound is not None:
                reset_current_customer(bound)
            entry["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
            self._log.info("call", **entry)


def outcome(result: HandlerResult) -> tuple[str, str | None]:
    """(result code, change_id) of a handler result, which may be a model or a plain dict."""
    if isinstance(result, InputRequiredResult):
        return "INPUT_REQUIRED", None
    if isinstance(result, CallToolResult):
        data: Mapping[str, Any] = result.structured_content or {}
        is_error = bool(result.is_error)
    elif isinstance(result, Mapping):
        if "inputRequests" in result or "input_requests" in result:
            return "INPUT_REQUIRED", None
        raw = result.get("structuredContent") or result.get("structured_content") or {}
        data = raw if isinstance(raw, Mapping) else {}
        is_error = bool(result.get("isError") or result.get("is_error"))
    else:
        return "OK", None
    change_id = data.get("change_id")
    code = str(data.get("code", "ERROR")) if is_error else "OK"
    return code, change_id if isinstance(change_id, str) else None


def summarize(value: Any, depth: int = 0) -> Any:
    """Arguments for the log: bounded strings, lists and nesting, control characters removed."""
    if depth > 3:
        return "..."
    if isinstance(value, Mapping):
        return {clean_text(k, 64): summarize(v, depth + 1) for k, v in list(value.items())[:20]}
    if isinstance(value, list):
        items = [summarize(v, depth + 1) for v in value[:10]]
        return [*items, f"... {len(value) - 10} more"] if len(value) > 10 else items
    if isinstance(value, str):
        return clean_text(value, MAX_LOGGED_VALUE)
    if value is None or isinstance(value, bool | int | float):
        return value
    return clean_text(repr(value), MAX_LOGGED_VALUE)


def _change_id_from(arguments: Any) -> str | None:
    if isinstance(arguments, Mapping):
        value = arguments.get("change_id")
        return clean_text(value, 64) if isinstance(value, str) else None
    return None
