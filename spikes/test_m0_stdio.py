"""M0 spike: same confirmation flow over a real stdio subprocess (JSON-RPC framing)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp_types import ElicitResult

pytestmark = pytest.mark.anyio
SERVER = Path(__file__).with_name("m0_confirm_server.py")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_stdio_apply_with_confirmation(mode: str) -> None:
    seen: list[str] = []

    async def cb(context: Any, params: Any) -> ElicitResult:
        seen.append(params.message)
        return ElicitResult(action="accept", content={"confirm": True})

    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)])
    async with Client(params, mode=mode, elicitation_callback=cb) as c:
        r = await c.call_tool("apply_dns_change", {"change_id": "chg-1"})
        print("stdio", mode, c.protocol_version, r.is_error, r.structured_content, seen)
        assert not r.is_error and r.structured_content["status"] == "applied"
        assert len(seen) == 1
