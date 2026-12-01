"""Minimal MCP client for testing the HTTP mode by hand, with a real confirmation prompt.

    DOMAIN_OPS_HTTP_TOKEN=<token from `make token`> uv run python scripts/http_client.py

It lists your domains, proposes an A record and applies it. The confirmation dialog is shown in the
terminal: type y to approve, anything else to refuse.
"""

from __future__ import annotations

import os
import sys
from typing import Any

import anyio
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import ElicitResult

URL = os.environ.get("DOMAIN_OPS_HTTP_URL", "http://localhost:8000/mcp")
ZONE = os.environ.get("DOMAIN_OPS_ZONE", "acme-bakery.test")


async def dialog(context: Any, params: Any) -> ElicitResult:
    print("\n--- confirmation dialog (text built by the server) ---")
    print(params.message)
    answer = await anyio.to_thread.run_sync(lambda: input("Approve? [y/N] ").strip().lower())
    if answer == "y":
        return ElicitResult(action="accept", content={"confirm": True})
    return ElicitResult(action="decline")


async def main() -> None:
    token = os.environ.get("DOMAIN_OPS_HTTP_TOKEN")
    if not token:
        sys.exit("Set DOMAIN_OPS_HTTP_TOKEN to a token from `make token CUSTOMER=cust_acme PROFILE=http`.")
    async with (
        httpx2.AsyncClient(headers={"authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(URL, http_client=http), elicitation_callback=dialog) as client,
    ):
        print("protocol:", client.protocol_version)
        domains = await client.call_tool("list_my_domains", {})
        print("my domains:", domains.content[0].text)
        name = f"http{os.getpid()}"
        proposal = await client.call_tool(
            "propose_dns_change",
            {
                "domain": ZONE,
                "changes": [{"operation": "create", "name": name, "type": "A", "value": "192.0.2.99"}],
            },
        )
        print("propose:", proposal.content[0].text)
        if proposal.is_error:
            return
        applied = await client.call_tool(
            "apply_dns_change", {"change_id": proposal.structured_content["change_id"]}
        )
        print("apply:", applied.content[0].text)


if __name__ == "__main__":
    anyio.run(main)
