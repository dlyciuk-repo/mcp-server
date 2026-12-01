"""M2 acceptance scenarios through a real MCP client (PRD section 6)."""

from __future__ import annotations

from typing import Any

import pytest
from mcp import Client
from mcp_types import ElicitResult, InputRequiredResult

from domain_ops.clients.doh import DohClient
from domain_ops.clients.rdap import RdapClient
from domain_ops.clock import FixedClock
from domain_ops.domain.changes import ChangeService
from domain_ops.storage.repository import Repository
from tests.conftest import make_server

pytestmark = pytest.mark.anyio

MODERN = "2026-07-28"
ZONE = "acme-bakery.test"
WWW_ID = "5dc3e3cd-1ccc-4079-900f-8ae0f2091f55"  # www CNAME acme-bakery.test
APEX_A_ID = "f73f089e-032b-418a-84a6-82e582d255bd"
MAIL_A_ID = "74051445-541e-49de-8a84-2bf5077a0164"


class Human:
    """Elicitation callback that records every dialog and answers as configured."""

    def __init__(self, action: str = "accept", confirm: bool | None = True) -> None:
        self.action = action
        self.confirm = confirm
        self.dialogs: list[str] = []

    async def __call__(self, context: Any, params: Any) -> ElicitResult:
        self.dialogs.append(params.message)
        content = None if self.confirm is None else {"confirm": self.confirm}
        return ElicitResult(action=self.action, content=content)


async def propose(client: Client, changes: list[dict[str, Any]], domain: str = ZONE) -> str:
    result = await client.call_tool("propose_dns_change", {"domain": domain, "changes": changes})
    assert not result.is_error, result.structured_content
    return str(result.structured_content["change_id"])


def add_mail2() -> list[dict[str, Any]]:
    return [{"operation": "create", "name": "mail2", "type": "A", "value": "192.0.2.30"}]


def records(repo: Repository) -> dict[str, tuple[str, str, str]]:
    return {r.id: (r.name, r.type, r.value) for r in repo.list_records(ZONE)}


def events(repo: Repository, change_id: str) -> list[tuple[str, str | None]]:
    return [(a.event, a.outcome) for a in repo.audit_for_change(change_id)]


@pytest.mark.parametrize("mode", [MODERN, "legacy"])
async def test_scenario_1_and_22_propose_confirm_apply(server: Any, repo: Repository, mode: str) -> None:
    human = Human()
    async with Client(server, mode=mode, elicitation_callback=human) as client:
        proposal = await client.call_tool(
            "propose_dns_change",
            {
                "domain": ZONE,
                "changes": [{"operation": "create", "name": "shop", "type": "A", "value": "192.0.2.50"}],
            },
        )
        data = proposal.structured_content
        assert data["status"] == "proposed" and data["zone_version"] == 1
        assert data["diff"] == [
            {
                "operation": "create",
                "record_id": None,
                "before": None,
                "after": {"name": "shop", "type": "A", "value": "192.0.2.50", "ttl": 3600, "priority": None},
            }
        ]
        assert ("shop", "A", "192.0.2.50") not in records(repo).values()  # propose changes nothing

        applied = await client.call_tool("apply_dns_change", {"change_id": data["change_id"]})
    assert not applied.is_error, applied.structured_content
    result = applied.structured_content
    assert result["status"] == "applied" and result["zone_version"] == 2 and result["replayed"] is False
    new_id = result["diff"][0]["record_id"]
    assert records(repo)[new_id] == ("shop", "A", "192.0.2.50")
    assert len(human.dialogs) == 1
    assert f"DNS zone {ZONE}" in human.dialogs[0] and "shop A 192.0.2.50 (TTL 3600)" in human.dialogs[0]
    assert events(repo, data["change_id"]) == [("proposed", None), ("applied", "approved")]


async def test_scenario_6_expired_proposal(server: Any, repo: Repository, clock: FixedClock) -> None:
    human = Human()
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        change_id = await propose(client, add_mail2())
        clock.advance(minutes=10)
        result = await client.call_tool("apply_dns_change", {"change_id": change_id})
    assert result.structured_content["code"] == "PROPOSAL_EXPIRED"
    assert human.dialogs == []
    assert repo.get_change(change_id).status == "expired"  # type: ignore[union-attr]


async def test_scenario_7_apply_twice(server: Any, repo: Repository) -> None:
    human = Human()
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        change_id = await propose(client, add_mail2())
        first = await client.call_tool("apply_dns_change", {"change_id": change_id})
        before = records(repo)
        second = await client.call_tool("apply_dns_change", {"change_id": change_id})
    assert second.structured_content["replayed"] is True
    assert {k: v for k, v in second.structured_content.items() if k != "replayed"} == {
        k: v for k, v in first.structured_content.items() if k != "replayed"
    }
    assert records(repo) == before and len(human.dialogs) == 1
    assert repo.owned_zone_version("cust_acme", ZONE) == 2


@pytest.mark.parametrize("mode", [MODERN, "legacy"])
async def test_scenario_8_client_without_elicitation(server: Any, repo: Repository, mode: str) -> None:
    async with Client(server, mode=mode, elicitation_callback=Human()) as setup:
        change_id = await propose(setup, add_mail2())
    async with Client(server, mode=mode) as client:  # no elicitation capability
        result = await client.call_tool("apply_dns_change", {"change_id": change_id})
    assert result.structured_content["code"] == "CONFIRMATION_UNAVAILABLE"
    assert repo.get_change(change_id).status == "proposed"  # type: ignore[union-attr]


async def test_scenario_9_rollback(server: Any, repo: Repository) -> None:
    original = records(repo)
    human = Human()
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        change_id = await propose(
            client,
            [
                {"operation": "update", "record_id": MAIL_A_ID, "value": "192.0.2.21"},
                {"operation": "delete", "record_id": WWW_ID},
                {"operation": "create", "name": "shop", "type": "A", "value": "192.0.2.50"},
            ],
        )
        await client.call_tool("apply_dns_change", {"change_id": change_id})
        assert records(repo) != original
        rolled = await client.call_tool("rollback_dns_change", {"change_id": change_id})
        again = await client.call_tool("rollback_dns_change", {"change_id": change_id})
    assert not rolled.is_error, rolled.structured_content
    assert rolled.structured_content["status"] == "rolled_back"
    assert records(repo) == original  # deleted record restored with its original record_id
    assert repo.owned_zone_version("cust_acme", ZONE) == 3
    assert again.structured_content["replayed"] is True and len(human.dialogs) == 2
    assert "Roll back change" in human.dialogs[1]
    assert [e for e, _ in events(repo, change_id)] == ["proposed", "applied", "rolled_back"]


async def test_scenario_11_zone_changed(server: Any, repo: Repository) -> None:
    human = Human()
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        first = await propose(client, add_mail2())
        second = await propose(
            client, [{"operation": "create", "name": "blog", "type": "A", "value": "192.0.2.40"}]
        )
        await client.call_tool("apply_dns_change", {"change_id": second})
        result = await client.call_tool("apply_dns_change", {"change_id": first})
    assert result.structured_content["code"] == "ZONE_CHANGED"
    assert len(human.dialogs) == 1  # no dialog for the stale proposal
    assert ("mail2", "A", "192.0.2.30") not in records(repo).values()


async def test_zone_changed_while_dialog_is_open(
    server: Any, repo: Repository, changes: ChangeService
) -> None:
    """The version is re-checked inside the write transaction, after the human answered."""

    class SneakyHuman(Human):
        async def __call__(self, context: Any, params: Any) -> ElicitResult:
            other = changes.propose("cust_acme", ZONE, [{"operation": "delete", "record_id": APEX_A_ID}])
            changes.apply("cust_acme", other.change_id, "approved")
            return await super().__call__(context, params)

    async with Client(server, mode=MODERN, elicitation_callback=SneakyHuman()) as client:
        change_id = await propose(client, add_mail2())
        result = await client.call_tool("apply_dns_change", {"change_id": change_id})
    assert result.structured_content["code"] == "ZONE_CHANGED"
    assert ("mail2", "A", "192.0.2.30") not in records(repo).values()


async def test_scenario_12_foreign_change_id(
    repo: Repository, rdap: RdapClient, doh: DohClient, changes: ChangeService
) -> None:
    acme = make_server(repo, rdap, doh, changes, "cust_acme")
    bistro = make_server(repo, rdap, doh, changes, "cust_bistro")
    human = Human()
    async with Client(bistro, mode=MODERN, elicitation_callback=human) as client:
        bistro_change = await propose(
            client,
            [{"operation": "create", "name": "menu", "type": "A", "value": "198.51.100.8"}],
            "bistro.test",
        )
    async with Client(acme, mode=MODERN, elicitation_callback=human) as client:
        foreign = await client.call_tool("apply_dns_change", {"change_id": bistro_change})
        missing = await client.call_tool(
            "apply_dns_change", {"change_id": "00000000-0000-4000-8000-000000000000"}
        )
        rollback = await client.call_tool("rollback_dns_change", {"change_id": bistro_change})
    assert foreign.structured_content == missing.structured_content
    assert foreign.structured_content["code"] == "CHANGE_NOT_FOUND"
    assert rollback.structured_content["code"] == "CHANGE_NOT_FOUND"
    assert human.dialogs == []
    assert repo.get_change(bistro_change).status == "proposed"  # type: ignore[union-attr]


async def test_scenario_13_rollback_conflict(server: Any, repo: Repository) -> None:
    human = Human()
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        first = await propose(
            client, [{"operation": "update", "record_id": MAIL_A_ID, "value": "192.0.2.21"}]
        )
        await client.call_tool("apply_dns_change", {"change_id": first})
        second = await propose(
            client, [{"operation": "update", "record_id": MAIL_A_ID, "value": "192.0.2.22"}]
        )
        await client.call_tool("apply_dns_change", {"change_id": second})
        result = await client.call_tool("rollback_dns_change", {"change_id": first})
    assert result.structured_content["code"] == "ROLLBACK_CONFLICT"
    assert records(repo)[MAIL_A_ID] == ("mail", "A", "192.0.2.22")
    assert len(human.dialogs) == 2  # no dialog for the impossible rollback


@pytest.mark.parametrize(
    ("action", "confirm", "outcome"),
    [("decline", None, "declined"), ("cancel", None, "cancelled"), ("accept", False, "not_confirmed")],
)
async def test_scenarios_14_21_23_declined(
    server: Any, repo: Repository, action: str, confirm: bool | None, outcome: str
) -> None:
    before = records(repo)
    human = Human(action, confirm)
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        change_id = await propose(client, add_mail2())
        first = await client.call_tool("apply_dns_change", {"change_id": change_id})
        second = await client.call_tool("apply_dns_change", {"change_id": change_id})
    assert first.structured_content["code"] == "CONFIRMATION_DECLINED"
    assert second.structured_content["code"] == "CONFIRMATION_DECLINED"
    assert len(human.dialogs) == 1  # scenario 21: no new dialog
    assert records(repo) == before
    change = repo.get_change(change_id)
    assert change is not None and change.status == "declined" and change.confirmation_outcome == outcome
    assert events(repo, change_id)[-1] == ("declined", outcome)


async def test_declined_rollback_keeps_change_applied(server: Any, repo: Repository) -> None:
    async with Client(server, mode=MODERN, elicitation_callback=Human()) as client:
        change_id = await propose(client, add_mail2())
        await client.call_tool("apply_dns_change", {"change_id": change_id})
    async with Client(server, mode=MODERN, elicitation_callback=Human("decline", None)) as client:
        result = await client.call_tool("rollback_dns_change", {"change_id": change_id})
    assert result.structured_content["code"] == "CONFIRMATION_DECLINED"
    assert repo.get_change(change_id).status == "applied"  # type: ignore[union-attr]
    assert events(repo, change_id)[-1] == ("rollback_declined", "declined")


async def first_round(client: Client, tool: str, change_id: str) -> InputRequiredResult:
    result = await client.session.call_tool(tool, {"change_id": change_id}, allow_input_required=True)
    assert isinstance(result, InputRequiredResult), result
    return result


def approve(ir: InputRequiredResult) -> dict[str, Any]:
    return {key: ElicitResult(action="accept", content={"confirm": True}) for key in ir.input_requests}


async def test_scenario_15_forged_request_state(server: Any, repo: Repository) -> None:
    before = records(repo)
    async with Client(server, mode=MODERN, elicitation_callback=Human()) as client:
        change_id = await propose(client, add_mail2())
        ir = await first_round(client, "apply_dns_change", change_id)
        assert ir.request_state
        forged = ir.request_state[:-4] + ("AAAA" if not ir.request_state.endswith("AAAA") else "BBBB")
        with pytest.raises(Exception, match="requestState"):
            await client.session.call_tool(
                "apply_dns_change",
                {"change_id": change_id},
                input_responses=approve(ir),
                request_state=forged,
                allow_input_required=True,
            )
    assert records(repo) == before


async def test_scenario_15_state_from_another_customer(
    repo: Repository, rdap: RdapClient, doh: DohClient, changes: ChangeService
) -> None:
    acme = make_server(repo, rdap, doh, changes, "cust_acme")
    bistro = make_server(repo, rdap, doh, changes, "cust_bistro")
    async with Client(acme, mode=MODERN, elicitation_callback=Human()) as client:
        change_id = await propose(client, add_mail2())
        ir = await first_round(client, "apply_dns_change", change_id)
    async with Client(bistro, mode=MODERN, elicitation_callback=Human()) as client:
        with pytest.raises(Exception, match="requestState"):
            await client.session.call_tool(
                "apply_dns_change",
                {"change_id": change_id},
                input_responses=approve(ir),
                request_state=ir.request_state,
                allow_input_required=True,
            )
    assert repo.get_change(change_id).status == "proposed"  # type: ignore[union-attr]


async def test_scenario_19_apply_state_used_for_rollback(server: Any, repo: Repository) -> None:
    async with Client(server, mode=MODERN, elicitation_callback=Human()) as client:
        applied_id = await propose(client, add_mail2())
        await client.call_tool("apply_dns_change", {"change_id": applied_id})
        pending_id = await propose(
            client, [{"operation": "create", "name": "blog", "type": "A", "value": "192.0.2.40"}]
        )
        ir = await first_round(client, "apply_dns_change", pending_id)
        for tool, target in (("rollback_dns_change", pending_id), ("rollback_dns_change", applied_id)):
            with pytest.raises(Exception, match="requestState"):
                await client.session.call_tool(
                    tool,
                    {"change_id": target},
                    input_responses=approve(ir),
                    request_state=ir.request_state,
                    allow_input_required=True,
                )
    assert repo.get_change(applied_id).status == "applied"  # type: ignore[union-attr]


@pytest.mark.parametrize("state", ["proposed", "declined", "expired"])
async def test_scenario_20_rollback_of_unapplied_change(
    server: Any, repo: Repository, clock: FixedClock, state: str
) -> None:
    human = Human("decline", None) if state == "declined" else Human()
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        change_id = await propose(client, add_mail2())
        if state == "declined":
            await client.call_tool("apply_dns_change", {"change_id": change_id})
        if state == "expired":
            clock.advance(minutes=11)
        dialogs_before = len(human.dialogs)
        result = await client.call_tool("rollback_dns_change", {"change_id": change_id})
    assert result.structured_content["code"] == "INVALID_CHANGE_STATE"
    assert result.structured_content["current_status"] == state
    assert len(human.dialogs) == dialogs_before


async def test_apply_of_rolled_back_change(server: Any) -> None:
    async with Client(server, mode=MODERN, elicitation_callback=Human()) as client:
        change_id = await propose(client, add_mail2())
        await client.call_tool("apply_dns_change", {"change_id": change_id})
        await client.call_tool("rollback_dns_change", {"change_id": change_id})
        result = await client.call_tool("apply_dns_change", {"change_id": change_id})
    assert result.structured_content["code"] == "INVALID_CHANGE_STATE"
    assert result.structured_content["current_status"] == "rolled_back"


async def test_scenario_27_update_cannot_change_name_or_type(server: Any) -> None:
    async with Client(server, mode=MODERN) as client:
        for extra in ({"name": "shop"}, {"type": "AAAA"}):
            result = await client.call_tool(
                "propose_dns_change",
                {
                    "domain": ZONE,
                    "changes": [
                        {"operation": "update", "record_id": MAIL_A_ID, "value": "192.0.2.21", **extra}
                    ],
                },
            )
            assert result.structured_content["code"] == "VALIDATION_ERROR"
            assert result.structured_content["field"] == f"changes[0].{next(iter(extra))}"


async def test_write_tools_listing(server: Any) -> None:
    async with Client(server, mode=MODERN) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    for name in ("apply_dns_change", "rollback_dns_change"):
        tool = tools[name]
        assert tool.annotations is not None and tool.annotations.destructive_hint is True
        assert tool.annotations.idempotent_hint is True
        assert set(tool.input_schema["properties"]) == {"change_id"}
    propose_tool = tools["propose_dns_change"]
    assert propose_tool.annotations is not None and propose_tool.annotations.destructive_hint is False
    items = propose_tool.input_schema["properties"]["changes"]["items"]
    assert "oneOf" in items or "anyOf" in items
    assert "$ref" not in str(propose_tool.input_schema)


async def test_unknown_argument_on_apply_blocks_before_dialog(server: Any, repo: Repository) -> None:
    human = Human()
    async with Client(server, mode=MODERN, elicitation_callback=human) as client:
        change_id = await propose(client, add_mail2())
        result = await client.call_tool(
            "apply_dns_change", {"change_id": change_id, "customer_id": "cust_bistro"}
        )
    assert result.structured_content["code"] == "VALIDATION_ERROR"
    assert human.dialogs == []
    assert repo.get_change(change_id).status == "proposed"  # type: ignore[union-attr]


async def test_accept_with_default_form_values_approves(server: Any, repo: Repository) -> None:
    """A client that submits the form without touching the field sends the default (true)."""

    seen_schema: list[dict[str, Any]] = []

    async def press_accept(context: Any, params: Any) -> ElicitResult:
        seen_schema.append(params.requested_schema)
        defaults = {k: v.get("default") for k, v in params.requested_schema["properties"].items()}
        return ElicitResult(action="accept", content=defaults)

    async with Client(server, mode=MODERN, elicitation_callback=press_accept) as client:
        change_id = await propose(client, add_mail2())
        result = await client.call_tool("apply_dns_change", {"change_id": change_id})
    assert not result.is_error, result.structured_content
    assert seen_schema[0]["properties"]["confirm"]["default"] is True
    assert ("mail2", "A", "192.0.2.30") in records(repo).values()


async def test_accept_without_content_approves(server: Any, repo: Repository) -> None:
    async def bare_accept(context: Any, params: Any) -> ElicitResult:
        return ElicitResult(action="accept", content={})

    async with Client(server, mode=MODERN, elicitation_callback=bare_accept) as client:
        change_id = await propose(client, add_mail2())
        result = await client.call_tool("apply_dns_change", {"change_id": change_id})
    assert not result.is_error, result.structured_content


async def test_error_text_carries_field_for_clients_that_hide_structured_content(server: Any) -> None:
    async with Client(server, mode=MODERN) as client:
        result = await client.call_tool(
            "propose_dns_change",
            {
                "domain": ZONE,
                "changes": [{"operation": "create", "name": "x", "type": "A", "value": "10.0.0.1"}],
            },
        )
    text = result.content[0].text
    assert text.startswith("VALIDATION_ERROR (field: changes[0].value):")
    assert "'field'" not in text


async def test_error_text_carries_current_status(server: Any) -> None:
    async with Client(server, mode=MODERN, elicitation_callback=Human()) as client:
        change_id = await propose(client, add_mail2())
        result = await client.call_tool("rollback_dns_change", {"change_id": change_id})
    assert "(current status: proposed)" in result.content[0].text
