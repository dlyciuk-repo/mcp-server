"""M0 spike: structured error codes from resolvers, output schema with error union, extra args."""

from __future__ import annotations

from typing import Annotated, Any, Literal

import pytest
from mcp import Client
from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.resolve import Elicit, Resolve
from mcp_types import CallToolResult, ElicitResult, TextContent
from pydantic import BaseModel, ConfigDict

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Confirm(BaseModel):
    confirm: bool = False


class Blocked(BaseModel):
    code: str


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool


class Op(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["delete"]
    record_id: str


mcp = MCPServer("errors-spike")


def gate(change_id: str) -> Elicit[Confirm] | ElicitationResult[Confirm] | Blocked:
    if change_id == "foreign":
        return Blocked(code="CHANGE_NOT_FOUND")
    if change_id == "done":
        return AcceptedElicitation(data=Confirm(confirm=True))
    return Elicit("confirm?", Confirm)


def err(code: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=code)], structured_content={"code": code}, is_error=True
    )


@mcp.tool()
def apply(
    change_id: str, confirmation: Annotated[ElicitationResult[Confirm] | Blocked, Resolve(gate)]
) -> Annotated[CallToolResult, Out]:
    if isinstance(confirmation, Blocked):
        return err(confirmation.code)
    return CallToolResult(content=[TextContent(type="text", text="ok")], structured_content={"ok": True})


@mcp.tool()
def propose(domain: str, changes: list[Op]) -> Out:
    return Out(ok=True)


async def cb(context: Any, params: Any) -> ElicitResult:
    return ElicitResult(action="accept", content={"confirm": True})


async def test_blocked_marker_gives_structured_error_without_dialog() -> None:
    async with Client(mcp, mode="2026-07-28", elicitation_callback=cb) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        print("apply output schema:", tools["apply"].output_schema)
        r = await c.call_tool("apply", {"change_id": "foreign"})
        print("blocked:", r.is_error, r.structured_content)
        assert r.is_error and r.structured_content == {"code": "CHANGE_NOT_FOUND"}
        r = await c.call_tool("apply", {"change_id": "x"})
        print("ok:", r.is_error, r.structured_content)
        assert not r.is_error


async def test_unknown_arguments_and_invalid_nested() -> None:
    async with Client(mcp, mode="2026-07-28") as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        print("propose input schema:", tools["propose"].input_schema)
        r = await c.call_tool("propose", {"domain": "a.test", "changes": [], "customer_id": "cust_bistro"})
        print("extra top-level arg:", r.is_error, r.content[0].text if r.content else None)
        r = await c.call_tool(
            "propose", {"domain": "a.test", "changes": [{"operation": "delete", "record_id": "1", "name": "x"}]}
        )
        print("extra nested field:", r.is_error, r.structured_content, r.content[0].text[:200])
        assert r.is_error
