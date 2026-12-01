"""M0 spike tests: run with `uv run pytest spikes -q`."""

from __future__ import annotations

from typing import Any

import pytest
from mcp import Client
from mcp_types import ElicitResult, InputRequiredResult

import m0_confirm_server as srv

pytestmark = pytest.mark.anyio

MODERN = "2026-07-28"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _reset() -> None:
    srv.reset()


def answer(action: str, confirm: bool | None = None) -> Any:
    seen: list[str] = []

    async def cb(context: Any, params: Any) -> ElicitResult:
        seen.append(params.message)
        content = None if confirm is None else {"confirm": confirm}
        return ElicitResult(action=action, content=content)

    cb.seen = seen  # type: ignore[attr-defined]
    return cb


@pytest.mark.parametrize("mode", [MODERN, "legacy"])
async def test_accept_applies(mode: str) -> None:
    cb = answer("accept", True)
    async with Client(srv.mcp, mode=mode, elicitation_callback=cb) as c:
        r = await c.call_tool("apply_dns_change", {"change_id": "chg-1"})
        print(mode, c.protocol_version, r.is_error, r.structured_content, cb.seen)
        assert not r.is_error
        assert r.structured_content["status"] == "applied"
        assert cb.seen and "server-built text" in cb.seen[0]


@pytest.mark.parametrize("mode", [MODERN, "legacy"])
async def test_replay_does_not_ask_again(mode: str) -> None:
    cb = answer("accept", True)
    async with Client(srv.mcp, mode=mode, elicitation_callback=cb) as c:
        await c.call_tool("apply_dns_change", {"change_id": "chg-1"})
        r = await c.call_tool("apply_dns_change", {"change_id": "chg-1"})
        assert r.structured_content["replayed"] is True
        assert len(cb.seen) == 1


@pytest.mark.parametrize("mode", [MODERN, "legacy"])
@pytest.mark.parametrize(("action", "confirm"), [("decline", None), ("cancel", None), ("accept", False)])
async def test_decline_variants(mode: str, action: str, confirm: bool | None) -> None:
    async with Client(srv.mcp, mode=mode, elicitation_callback=answer(action, confirm)) as c:
        r = await c.call_tool("apply_dns_change", {"change_id": "chg-1"})
        print(mode, action, confirm, r.is_error, r.content)
        assert r.is_error
        assert srv.CHANGES["chg-1"]["status"] != "applied"


async def test_foreign_change_fails_before_dialog() -> None:
    cb = answer("accept", True)
    async with Client(srv.mcp, mode=MODERN, elicitation_callback=cb) as c:
        r = await c.call_tool("apply_dns_change", {"change_id": "chg-other"})
        assert r.is_error and "CHANGE_NOT_FOUND" in r.content[0].text
        assert cb.seen == []


async def test_no_elicitation_capability() -> None:
    for mode in (MODERN, "legacy"):
        srv.reset()
        async with Client(srv.mcp, mode=mode) as c:
            r = await c.call_tool("apply_dns_change", {"change_id": "chg-1"})
            print("no-cap", mode, r.is_error, r.content)
            assert r.is_error and "CONFIRMATION_UNAVAILABLE" in r.content[0].text
            assert srv.CHANGES["chg-1"]["status"] == "proposed"


async def _first_round(c: Client, tool: str, change_id: str) -> InputRequiredResult:
    r = await c.session.call_tool(tool, {"change_id": change_id}, allow_input_required=True)
    assert isinstance(r, InputRequiredResult), r
    return r


def _accept_all(ir: InputRequiredResult) -> dict[str, Any]:
    return {k: ElicitResult(action="accept", content={"confirm": True}) for k in ir.input_requests}


async def test_manual_round_trip_ok() -> None:
    async with Client(srv.mcp, mode=MODERN, elicitation_callback=answer("accept", True)) as c:
        ir = await _first_round(c, "apply_dns_change", "chg-1")
        print("state len", len(ir.request_state or ""), "keys", list(ir.input_requests))
        r = await c.session.call_tool(
            "apply_dns_change", {"change_id": "chg-1"},
            input_responses=_accept_all(ir), request_state=ir.request_state, allow_input_required=True,
        )
        assert not r.is_error, r


async def test_tampered_state_rejected() -> None:
    async with Client(srv.mcp, mode=MODERN, elicitation_callback=answer("accept", True)) as c:
        ir = await _first_round(c, "apply_dns_change", "chg-1")
        bad = ir.request_state[:-2] + ("AA" if not ir.request_state.endswith("AA") else "BB")
        with pytest.raises(Exception) as exc:
            r = await c.session.call_tool(
                "apply_dns_change", {"change_id": "chg-1"},
                input_responses=_accept_all(ir), request_state=bad, allow_input_required=True,
            )
            print("tampered result", r)
            raise AssertionError("not rejected")
        print("tampered:", type(exc.value).__name__, exc.value)
        assert srv.CHANGES["chg-1"]["status"] == "proposed"


async def test_state_for_apply_rejected_on_rollback() -> None:
    srv.CHANGES["chg-1"]["status"] = "applied"
    async with Client(srv.mcp, mode=MODERN, elicitation_callback=answer("accept", True)) as c:
        ir = await _first_round(c, "rollback_dns_change", "chg-1")
        # Reuse rollback state on apply of another change id, and on another tool.
        for tool, args in (("apply_dns_change", {"change_id": "chg-1"}), ("rollback_dns_change", {"change_id": "chg-2"})):
            with pytest.raises(Exception) as exc:
                await c.session.call_tool(
                    tool, args, input_responses=_accept_all(ir), request_state=ir.request_state,
                    allow_input_required=True,
                )
            print("cross-use:", tool, args, type(exc.value).__name__, exc.value)


async def test_listing_annotations_and_schema() -> None:
    async with Client(srv.mcp, mode=MODERN) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        t = tools["apply_dns_change"]
        print("annotations", t.annotations)
        print("input", t.input_schema)
        print("output", t.output_schema)
        assert "confirmation" not in t.input_schema.get("properties", {})
        assert t.annotations and t.annotations.destructive_hint is True
        assert t.output_schema and "replayed" in t.output_schema["properties"]


async def test_structured_error_result() -> None:
    async with Client(srv.mcp, mode=MODERN) as c:
        r = await c.call_tool("structured_error", {})
        print("error", r.is_error, r.structured_content, r.content)
        assert r.is_error and r.structured_content == {"code": "DOMAIN_NOT_FOUND", "hint": "Use list_my_domains"}
