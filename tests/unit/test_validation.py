"""DNS rules (PRD 5.3) and proposal-level rules (PRD 4.1), without MCP."""

from __future__ import annotations

from typing import Any

import pytest

from domain_ops.domain.changes import ChangeService
from domain_ops.domain.errors import DomainError, ErrorCode
from domain_ops.domain.operations import operations_json_schema, parse_operations

ZONE = "acme-bakery.test"
APEX_A = "f73f089e-032b-418a-84a6-82e582d255bd"
WWW_CNAME = "5dc3e3cd-1ccc-4079-900f-8ae0f2091f55"
MX = "2fb93f17-f052-4af9-9aeb-e61b0ba6e7cd"
SPF = "136af113-60c2-40d3-95eb-231c38953735"


def create(**fields: Any) -> dict[str, Any]:
    return {"operation": "create", **fields}


def fails(changes: ChangeService, ops: Any, field: str | None = None, domain: str = ZONE) -> DomainError:
    with pytest.raises(DomainError) as exc:
        changes.propose("cust_acme", domain, ops)
    assert exc.value.code is ErrorCode.VALIDATION_ERROR, exc.value.payload
    if field is not None:
        assert exc.value.payload.field == field, exc.value.payload
    return exc.value


@pytest.mark.parametrize(
    ("rtype", "value", "stored"),
    [
        ("A", "192.0.2.55", "192.0.2.55"),
        ("A", "8.8.8.8", "8.8.8.8"),
        ("AAAA", "2001:db8::55", "2001:db8::55"),
        ("AAAA", "2606:4700:4700::1111", "2606:4700:4700::1111"),
        ("CNAME", "Shop.Example.COM.", "shop.example.com"),
        ("TXT", "google-site-verification=abc123", "google-site-verification=abc123"),
    ],
)
def test_valid_values(changes: ChangeService, rtype: str, value: str, stored: str) -> None:
    result = changes.propose("cust_acme", ZONE, [create(name="new", type=rtype, value=value)])
    assert result.diff[0].after is not None and result.diff[0].after.value == stored


@pytest.mark.parametrize(
    ("value", "rtype"),
    [
        ("10.0.0.1", "A"),  # scenario 16
        ("192.168.1.10", "A"),
        ("127.0.0.1", "A"),
        ("169.254.1.1", "A"),
        ("100.64.0.1", "A"),
        ("224.0.0.1", "A"),
        ("0.0.0.0", "A"),
        ("::1", "AAAA"),
        ("fe80::1", "AAAA"),
        ("fc00::1", "AAAA"),
        ("2001:db8::1", "A"),
        ("192.0.2.1", "AAAA"),
        ("not-an-ip", "A"),
    ],
)
def test_rejected_addresses(changes: ChangeService, value: str, rtype: str) -> None:
    fails(changes, [create(name="x", type=rtype, value=value)], "changes[0].value")


@pytest.mark.parametrize(
    ("name", "rtype"),
    [
        ("www.acme-bakery.test", "A"),  # scenario 26: full name
        ("acme-bakery.test", "A"),
        ("*", "A"),  # scenario 26: wildcard
        ("*.shop", "A"),
        ("www.", "A"),
        ("-bad", "A"),
        ("bad label", "A"),
        ("_dmarc", "A"),  # underscore only for TXT/CNAME
        ("a" * 64, "A"),
        ("", "A"),
    ],
)
def test_rejected_names(changes: ChangeService, name: str, rtype: str) -> None:
    error = fails(changes, [create(name=name, type=rtype, value="192.0.2.9")], "changes[0].name")
    if "." in name and name.endswith(ZONE):
        assert "relative" in error.payload.hint


@pytest.mark.parametrize("name", ["_acme-challenge", "selector._domainkey", "@", "Shop", "zażółć"])
def test_accepted_names(changes: ChangeService, name: str) -> None:
    rtype, value = ("TXT", "token") if name.startswith(("_", "selector")) else ("A", "192.0.2.9")
    result = changes.propose("cust_acme", ZONE, [create(name=name, type=rtype, value=value)])
    after = result.diff[0].after
    assert after is not None and after.name == after.name.lower()


def test_scenario_5_ns_is_rejected_with_allowed_types(changes: ChangeService) -> None:
    error = fails(changes, [create(name="@", type="NS", value="ns1.example.com")], "changes[0].type")
    assert "A, AAAA, CNAME, MX, TXT" in error.payload.hint


def test_cname_rules(changes: ChangeService) -> None:
    fails(changes, [create(name="@", type="CNAME", value="other.example.com")], "changes[0].name")
    fails(changes, [create(name="shop", type="CNAME", value="shop.acme-bakery.test")], "changes[0].value")
    fails(changes, [create(name="www", type="A", value="192.0.2.9")], "changes")  # www is a CNAME
    fails(changes, [create(name="mail", type="CNAME", value="x.example.com")], "changes")  # mail has an A
    fails(changes, [create(name="x", type="CNAME", value="192.0.2.1")], "changes[0].value")
    # Replacing the CNAME in one proposal is fine: rules apply to the zone after all operations.
    ok = changes.propose(
        "cust_acme",
        ZONE,
        [{"operation": "delete", "record_id": WWW_CNAME}, create(name="www", type="A", value="192.0.2.9")],
    )
    assert len(ok.diff) == 2


def test_mx_and_priority(changes: ChangeService) -> None:
    fails(changes, [create(name="@", type="MX", value="mx.example.com")], "changes[0].priority")
    fails(changes, [create(name="@", type="MX", value=".", priority=0)], "changes[0].value")
    fails(changes, [create(name="x", type="A", value="192.0.2.9", priority=5)], "changes[0].priority")
    fails(
        changes, [create(name="@", type="MX", value="mx.example.com", priority=70000)], "changes[0].priority"
    )
    result = changes.propose(
        "cust_acme", ZONE, [{"operation": "update", "record_id": MX, "value": "mx2.example.com"}]
    )
    assert result.diff[0].after is not None and result.diff[0].after.priority == 10  # kept


def test_ttl_bounds_and_default(changes: ChangeService) -> None:
    fails(changes, [create(name="x", type="A", value="192.0.2.9", ttl=299)], "changes[0].ttl")
    fails(changes, [create(name="x", type="A", value="192.0.2.9", ttl=86401)], "changes[0].ttl")
    fails(changes, [create(name="x", type="A", value="192.0.2.9", ttl="3600")], "changes[0].ttl")
    result = changes.propose("cust_acme", ZONE, [create(name="x", type="A", value="192.0.2.9")])
    assert result.diff[0].after is not None and result.diff[0].after.ttl == 3600


def test_txt_rules(changes: ChangeService) -> None:
    fails(changes, [create(name="t", type="TXT", value="x" * 1025)], "changes[0].value")
    fails(changes, [create(name="t", type="TXT", value="line\nbreak")], "changes[0].value")
    fails(changes, [create(name="t", type="TXT", value="emoji ☃")], "changes[0].value")
    long_value = "y" * 1024
    result = changes.propose("cust_acme", ZONE, [create(name="t", type="TXT", value=long_value)])
    assert result.diff[0].after is not None and result.diff[0].after.value == long_value  # one string


def test_operation_count_and_shape(changes: ChangeService) -> None:
    fails(changes, [], "changes")
    fails(changes, [create(name=f"h{i}", type="A", value="192.0.2.9") for i in range(11)], "changes")
    fails(changes, "not a list", "changes")
    fails(changes, [{"operation": "upsert", "record_id": APEX_A}], "changes[0].operation")
    fails(changes, [{"operation": "delete", "record_id": APEX_A, "force": True}], "changes[0].force")
    fails(changes, [{"operation": "delete"}], "changes[0].record_id")


def test_record_id_rules(changes: ChangeService) -> None:
    fails(changes, [{"operation": "delete", "record_id": "nope"}], "changes[0].record_id")
    fails(
        changes,
        [
            {"operation": "delete", "record_id": SPF},
            {"operation": "update", "record_id": SPF, "value": "v=spf1 -all"},
        ],
        "changes[1].record_id",
    )
    # A record of another customer's zone is unknown here.
    fails(
        changes,
        [{"operation": "delete", "record_id": "b4d723d8-c288-468e-90a4-60df771e9fe6"}],
        "changes[0].record_id",
    )


def test_duplicates_rejected(changes: ChangeService) -> None:
    fails(changes, [create(name="@", type="A", value="192.0.2.10")], "changes")


def test_removing_last_apex_address_is_called_out(changes: ChangeService) -> None:
    result = changes.propose("cust_acme", ZONE, [{"operation": "delete", "record_id": APEX_A}])
    assert result.warnings and "last address record" in result.warnings[0]
    replaced = changes.propose(
        "cust_acme",
        ZONE,
        [{"operation": "delete", "record_id": APEX_A}, create(name="@", type="A", value="192.0.2.11")],
    )
    assert replaced.warnings == []
    message = changes.check_apply("cust_acme", result.change_id)
    assert isinstance(message, str) and "WARNING" in message and "last address record" in message


def test_domain_rules(changes: ChangeService) -> None:
    with pytest.raises(DomainError) as exc:
        changes.propose("cust_acme", "bistro.test", [create(name="x", type="A", value="192.0.2.9")])
    assert exc.value.code is ErrorCode.DOMAIN_NOT_FOUND
    fails(changes, [create(name="x", type="A", value="192.0.2.9")], "domain", domain="not a domain")


def test_zone_size_limit(changes: ChangeService) -> None:
    for batch in range(19):
        ops = [create(name=f"h{batch}-{i}", type="A", value="192.0.2.9") for i in range(10)]
        changes.apply("cust_acme", changes.propose("cust_acme", ZONE, ops).change_id, "approved")
    # 7 seed records + 190 applied = 197: 3 more fit, 4 do not.
    fails(changes, [create(name=f"z{i}", type="A", value="192.0.2.9") for i in range(4)], "changes")
    changes.propose("cust_acme", ZONE, [create(name=f"z{i}", type="A", value="192.0.2.9") for i in range(3)])


def test_schema_is_inlined_for_the_model() -> None:
    schema = operations_json_schema()
    assert "$ref" not in str(schema) and "$defs" not in schema
    assert schema["type"] == "array"


def test_parse_operations_types() -> None:
    ops = parse_operations([{"operation": "delete", "record_id": "x"}])
    assert ops[0].operation == "delete"
