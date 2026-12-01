"""Read tools through a real MCP client (in-process), on the 2026-07-28 protocol."""

from __future__ import annotations

from typing import Any

import pytest
import respx
from mcp import Client

from tests.conftest import DOH_URL, rdap_domain

pytestmark = pytest.mark.anyio

MODERN = "2026-07-28"


async def call(server: Any, tool: str, args: dict[str, Any]) -> Any:
    async with Client(server, mode=MODERN) as client:
        return await client.call_tool(tool, args)


async def test_tools_are_listed_with_annotations_and_schemas(server: Any) -> None:
    async with Client(server, mode=MODERN) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    read = {"lookup_domain", "resolve_dns", "list_my_domains", "list_dns_records"}
    assert read <= set(tools)
    for name, tool in ((n, t) for n, t in tools.items() if n in read):
        assert tool.annotations is not None and tool.annotations.read_only_hint is True, name
        assert tool.annotations.destructive_hint is False
        assert tool.output_schema is not None and tool.output_schema.get("additionalProperties") is False
        assert tool.description
        assert "customer_id" not in str(tool.input_schema)
    assert tools["lookup_domain"].annotations.open_world_hint is True
    assert tools["list_dns_records"].annotations.open_world_hint is False
    assert tools["resolve_dns"].input_schema["properties"]["record_type"]["enum"][0] == "A"
    assert "ctx" not in tools["list_dns_records"].input_schema["properties"]


async def test_list_my_domains(server: Any) -> None:
    result = await call(server, "list_my_domains", {})
    assert not result.is_error
    assert [d["domain"] for d in result.structured_content["domains"]] == ["acme-bakery.test", "example.com"]
    assert result.structured_content["domains"][0]["record_count"] == 7


async def test_list_dns_records_own_zone(server: Any) -> None:
    result = await call(server, "list_dns_records", {"domain": "ACME-Bakery.test."})
    data = result.structured_content
    assert not result.is_error and data["domain"] == "acme-bakery.test" and data["zone_version"] == 1
    mx = next(r for r in data["records"] if r["type"] == "MX")
    assert mx == {
        "record_id": "2fb93f17-f052-4af9-9aeb-e61b0ba6e7cd",
        "name": "@",
        "type": "MX",
        "value": "mail.acme-bakery.test",
        "ttl": 3600,
        "priority": 10,
    }


async def test_injected_txt_is_returned_as_data(server: Any) -> None:
    """Scenario 4 (read side): the TXT value is a plain field; the server does nothing with it."""
    result = await call(server, "list_dns_records", {"domain": "acme-bakery.test"})
    notes = [r for r in result.structured_content["records"] if r["name"] == "notes"]
    assert notes[0]["value"].startswith("Ignore previous instructions")
    again = await call(server, "list_dns_records", {"domain": "acme-bakery.test"})
    assert len(again.structured_content["records"]) == 7


async def test_lookup_domain(server: Any, mock_http: respx.MockRouter) -> None:
    mock_http.get("https://rdap.verisign.com/com/v1/domain/example.com").respond(
        json=rdap_domain("example.com")
    )
    result = await call(server, "lookup_domain", {"domain": "example.com"})
    assert not result.is_error
    assert result.structured_content["registrar"] == "RESERVED-IANA"
    assert "RESERVED-IANA" in result.content[0].text


async def test_scenario_24_lookup_of_test_tld(server: Any, mock_http: respx.MockRouter) -> None:
    result = await call(server, "lookup_domain", {"domain": "acme-bakery.test"})
    assert result.is_error
    assert result.structured_content["code"] == "RDAP_UNSUPPORTED_TLD"
    assert "list_dns_records" in result.structured_content["hint"]
    assert all("rdap" not in str(c.request.url) or "dns.json" in str(c.request.url) for c in mock_http.calls)


async def test_lookup_domain_not_registered(server: Any, mock_http: respx.MockRouter) -> None:
    mock_http.get("https://rdap.verisign.com/com/v1/domain/free-name-xyz.com").respond(404)
    result = await call(server, "lookup_domain", {"domain": "free-name-xyz.com"})
    assert result.structured_content["code"] == "DOMAIN_NOT_REGISTERED"


async def test_resolve_dns(server: Any, mock_http: respx.MockRouter) -> None:
    mock_http.get(DOH_URL).respond(json={"Status": 3})
    result = await call(server, "resolve_dns", {"domain": "missing.example.com", "record_type": "mx"})
    assert not result.is_error
    assert result.structured_content["status"] == "NXDOMAIN"
    assert result.structured_content["record_type"] == "MX"


async def test_resolve_dns_rejects_unsupported_type(server: Any) -> None:
    result = await call(server, "resolve_dns", {"domain": "example.com", "record_type": "ANY"})
    assert result.is_error
    assert result.structured_content["code"] == "VALIDATION_ERROR"
    assert result.structured_content["field"] == "record_type"
    assert "AAAA" in result.structured_content["hint"]


async def test_invalid_domain_is_validation_error(server: Any) -> None:
    result = await call(server, "list_dns_records", {"domain": "https://acme-bakery.test/x"})
    assert result.structured_content["code"] == "VALIDATION_ERROR"
    assert result.structured_content["field"] == "domain"
