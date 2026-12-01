"""Streamable HTTP (stateless) with static Bearer tokens (PRD 5.1, M4).

A pure ASGI middleware checks `Authorization: Bearer <token>` before the MCP layer: a missing or
unknown token gets HTTP 401 with `WWW-Authenticate: Bearer`, and no tool runs. The customer is put on
the request scope, where `RequestIdentity` reads it. The token itself is never logged.

Full MCP OAuth is out of scope (PRD 8); static tokens are a documented simplification.
"""

from __future__ import annotations

import json
from typing import Any

import structlog
from mcp.server.mcpserver import Context
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

from domain_ops.auth import hash_token
from domain_ops.server import Deps, build_server
from domain_ops.storage.repository import Repository

LOCAL_HOSTS = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]", "[::1]:*"]


class RequestIdentity:
    """HTTP: the customer of each request, as set by `BearerAuthMiddleware`."""

    def customer_id(self, ctx: Context) -> str:
        return _customer_from(ctx.request_context.request)

    def principal(self, ctx: Any) -> str:
        return _customer_from(getattr(ctx, "request", None))


def _customer_from(request: Any) -> str:
    state = getattr(request, "state", None)
    customer_id = getattr(state, "customer_id", None) if state is not None else None
    if not isinstance(customer_id, str):
        raise RuntimeError("Request has no authenticated customer.")  # fail closed
    return customer_id


class BearerAuthMiddleware:
    def __init__(self, app: ASGIApp, repo: Repository) -> None:
        self._app = app
        self._repo = repo
        self._log = structlog.get_logger("domain_ops.http")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)  # lifespan
            return
        token = _bearer(scope)
        customer_id = self._repo.customer_for_token_hash(hash_token(token)) if token else None
        if customer_id is None:
            self._log.info(
                "http_auth_failed",
                path=scope.get("path"),
                reason="missing token" if token is None else "unknown token",
            )
            await _unauthorized(send)
            return
        scope.setdefault("state", {})["customer_id"] = customer_id
        await self._app(scope, receive, send)


def _bearer(scope: Scope) -> str | None:
    headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
    for name, value in headers:
        if name.lower() == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return token.strip()
            return None
    return None


async def _unauthorized(send: Send) -> None:
    body = json.dumps({"error": "unauthorized", "message": "A valid Bearer token is required."}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"www-authenticate", b'Bearer realm="domain-ops"'),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def build_http_app(deps: Deps, *, host: str = "127.0.0.1", allowed_hosts: list[str] | None = None) -> ASGIApp:
    """Stateless Streamable HTTP app behind Bearer auth. `deps.identity` must be a RequestIdentity."""
    mcp = build_server(deps, stateless=True)
    security = TransportSecuritySettings(allowed_hosts=allowed_hosts or LOCAL_HOSTS)
    app = mcp.streamable_http_app(
        stateless_http=True, json_response=True, host=host, transport_security=security
    )
    return BearerAuthMiddleware(app, deps.repo)
