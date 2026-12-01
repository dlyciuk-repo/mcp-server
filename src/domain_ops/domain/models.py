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


# M2: changes


class RecordData(_Strict):
    """A record without its ID, as it appears in a diff."""

    name: str
    type: str
    value: str
    ttl: int
    priority: int | None


class DiffEntry(_Strict):
    operation: Literal["create", "update", "delete"]
    record_id: str | None
    before: RecordData | None
    after: RecordData | None


class ProposeResult(_Strict):
    change_id: str
    domain: str
    status: Literal["proposed"]
    zone_version: int
    expires_at: datetime
    diff: list[DiffEntry]
    warnings: list[str]


class ApplyResult(_Strict):
    change_id: str
    domain: str
    status: Literal["applied"]
    applied_at: datetime
    zone_version: int
    diff: list[DiffEntry]
    replayed: bool


class RollbackResult(_Strict):
    change_id: str
    domain: str
    status: Literal["rolled_back"]
    rolled_back_at: datetime
    zone_version: int
    diff: list[DiffEntry]
    replayed: bool
