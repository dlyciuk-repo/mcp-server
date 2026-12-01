"""Malicious inputs against the read tools."""

from __future__ import annotations

from typing import Any

import pytest
from mcp import Client

pytestmark = pytest.mark.anyio


async def call(server: Any, tool: str, args: dict[str, Any], mode: str = "2026-07-28") -> Any:
    async with Client(server, mode=mode) as client:
        return await client.call_tool(tool, args)


async def test_foreign_and_missing_domain_look_identical(server: Any) -> None:
    """Scenario 2 (read side): another customer's domain must not reveal that it exists."""
    foreign = await call(server, "list_dns_records", {"domain": "bistro.test"})
    missing = await call(server, "list_dns_records", {"domain": "nobody-has-this.test"})
    assert foreign.is_error and missing.is_error
    assert foreign.structured_content["code"] == missing.structured_content["code"] == "DOMAIN_NOT_FOUND"
    assert foreign.structured_content["hint"] == missing.structured_content["hint"]
    assert "Bistro" not in str(foreign.structured_content) and "cust_bistro" not in str(foreign.content)


@pytest.mark.parametrize("mode", ["2026-07-28", "legacy"])
async def test_customer_id_argument_is_rejected(server: Any, mode: str) -> None:
    """Identity comes from the token: a smuggled customer_id must fail, not be ignored."""
    result = await call(server, "list_my_domains", {"customer_id": "cust_bistro"}, mode)
    assert result.is_error
    assert result.structured_content["code"] == "VALIDATION_ERROR"
    assert result.structured_content["field"] == "customer_id"


async def test_extra_argument_on_tool_with_parameters(server: Any) -> None:
    result = await call(server, "list_dns_records", {"domain": "bistro.test", "owner": "cust_bistro"})
    assert result.structured_content["code"] == "VALIDATION_ERROR"
    assert result.structured_content["field"] == "owner"


@pytest.mark.parametrize(
    "domain",
    ["bistro.test\x00acme-bakery.test", "bistro.test;DROP TABLE records", "../bistro.test", "bístro.test"],
)
async def test_odd_domains_never_reach_other_zones(server: Any, domain: str) -> None:
    result = await call(server, "list_dns_records", {"domain": domain})
    assert result.is_error
    assert result.structured_content["code"] in {"VALIDATION_ERROR", "DOMAIN_NOT_FOUND"}
    assert "198.51.100.7" not in str(result.structured_content)
