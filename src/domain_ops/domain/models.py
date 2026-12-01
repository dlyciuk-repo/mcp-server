"""Tool output models (PRD 4.7). Extra fields are forbidden so the output schema is exact."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DomainLookup(_Strict):
    domain: str
    registrar: str | None
    created_at: datetime | None
    updated_at: datetime | None
    expires_at: datetime | None
    statuses: list[str]
    nameservers: list[str]
    dnssec: bool | None
    source: str
    fetched_at: datetime
    cached: bool
    truncated: bool


class DnsAnswer(_Strict):
    name: str
    type: str
    ttl: int
    value: str
    truncated: bool


class DnsResolution(_Strict):
    domain: str
    record_type: str
    status: Literal["NOERROR", "NXDOMAIN", "SERVFAIL"]
    answers: list[DnsAnswer]
    fetched_at: datetime
    cached: bool
    truncated: bool


class MyDomain(_Strict):
    domain: str
    zone_version: int
    record_count: int


class MyDomains(_Strict):
    domains: list[MyDomain]


class DnsRecord(_Strict):
    record_id: str
    name: str
    type: str
    value: str
    ttl: int
    priority: int | None


class ZoneRecords(_Strict):
    domain: str
    zone_version: int
    records: list[DnsRecord]
