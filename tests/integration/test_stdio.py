"""End to end over a real stdio subprocess: `domain-ops` started like an MCP client would."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from domain_ops.auth import issue_token
from domain_ops.clock import FixedClock
from domain_ops.storage.repository import Repository, connect

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_stdio_server_serves_the_token_owner(tmp_path: Path, mode: str) -> None:
    db = tmp_path / "e2e.db"
    repo = Repository(connect(db))
    repo.init_schema(seed=True)
    token = issue_token(repo, FixedClock(), "cust_bistro", "bistro")
    repo.close()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "DOMAIN_OPS_DB_PATH": str(db),
        "DOMAIN_OPS_TOKEN": token,
        "DOMAIN_OPS_REQUEST_STATE_KEY": "ab" * 32,
        "HOME": str(tmp_path),  # no access to the developer's Keychain from this test
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "domain_ops.cli", "serve"], env=env, cwd=str(tmp_path)
    )
    async with Client(params, mode=mode) as client:
        result = await client.call_tool("list_my_domains", {})
    assert not result.is_error
    assert [d["domain"] for d in result.structured_content["domains"]] == ["bistro.test"]
