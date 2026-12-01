"""DNS rules (PRD 5.3) and the plan of a proposal: per-record checks plus whole-zone checks."""

from __future__ import annotations

import ipaddress
import re
import uuid
from dataclasses import dataclass

import idna

from domain_ops.domain.errors import DomainError, validation_error
from domain_ops.domain.models import DiffEntry, RecordData
from domain_ops.domain.names import MAX_DOMAIN_LENGTH, normalize_domain
from domain_ops.domain.operations import CreateOp, DeleteOp, UpdateOp

MAX_RECORDS_PER_ZONE = 200
MAX_TXT_LENGTH = 1024

_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_UNDERSCORE_LABEL = re.compile(r"^_[a-z0-9-]{1,62}$")
_TXT_PRINTABLE = re.compile(r"^[\x20-\x7e]*$")
_DOC_NETS = tuple(
    ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")
)


@dataclass(frozen=True)
class Plan:
    entries: list[DiffEntry]
    warnings: list[str]


# single values


def validate_name(raw: str, *, zone: str, rtype: str, field: str) -> str:
    """Relative record name: '@' or labels without the zone suffix. Returns the normalized name."""
    name = raw.strip().lower()
    if name == "@":
        return name
    relative_hint = "Send the name relative to the zone, e.g. 'www' or '@' for the apex."
    if not name or name.endswith("."):
        raise validation_error(field, "Record name must be relative, without a trailing dot.", relative_hint)
    if name == zone or name.endswith("." + zone):
        raise validation_error(field, f"Record name {raw!r} includes the zone {zone}.", relative_hint)
    labels = []
    for label in name.split("."):
        if label == "*":
            raise validation_error(field, "Wildcard records are not supported.", relative_hint)
        if label.startswith("_"):
            if rtype not in ("TXT", "CNAME"):
                raise validation_error(field, "Labels starting with '_' are allowed for TXT and CNAME only.")
            if not _UNDERSCORE_LABEL.match(label):
                raise validation_error(field, f"Invalid label {label!r}.")
            labels.append(label)
            continue
        try:
            ascii_label = idna.encode(label, uts46=True, std3_rules=True).decode("ascii").lower()
        except idna.IDNAError:
            raise validation_error(field, f"Invalid label {label!r}.", relative_hint) from None
        if not _LABEL.match(ascii_label):
            raise validation_error(field, f"Invalid label {label!r}.", relative_hint)
        labels.append(ascii_label)
    normalized = ".".join(labels)
    if len(normalized) + 1 + len(zone) > MAX_DOMAIN_LENGTH:
        raise validation_error(field, f"Full record name is longer than {MAX_DOMAIN_LENGTH} characters.")
    return normalized


def validate_value(raw: str, *, rtype: str, field: str) -> str:
    if rtype in ("A", "AAAA"):
        return _ip(raw, rtype, field)
    if rtype in ("CNAME", "MX"):
        target = raw.strip()
        if target == ".":
            raise validation_error(field, "Null MX ('.') is not supported.")
        try:
            ipaddress.ip_address(target)
        except ValueError:
            pass
        else:
            raise validation_error(field, f"{rtype} must point at a host name, not an IP address.")
        try:
            return normalize_domain(target, field=field)
        except DomainError as exc:
            raise validation_error(
                field, f"{rtype} target must be a fully qualified host name.", exc.payload.hint
            ) from None
    # TXT
    if len(raw) > MAX_TXT_LENGTH:
        raise validation_error(field, f"TXT value is longer than {MAX_TXT_LENGTH} characters.")
    if not _TXT_PRINTABLE.match(raw):
        raise validation_error(field, "TXT value may contain printable ASCII characters only.")
    return raw


def _ip(raw: str, rtype: str, field: str) -> str:
    try:
        address = ipaddress.ip_address(raw.strip())
    except ValueError:
        raise validation_error(field, f"{rtype} value must be an IP address.") from None
    if (rtype == "A") != (address.version == 4):
        raise validation_error(field, f"{rtype} needs an IPv{4 if rtype == 'A' else 6} address.")
    documentation = any(address in net for net in _DOC_NETS)
    if (not address.is_global or address.is_multicast) and not documentation:
        raise validation_error(
            field,
            f"{address} is not a public unicast address (private, loopback, multicast or reserved).",
            "Use a publicly routable address.",
        )
    return str(address)


# whole proposal


def build_plan(zone: str, current: dict[str, RecordData], ops: list[CreateOp | UpdateOp | DeleteOp]) -> Plan:
    """Validate every operation against the current zone and the zone as it would be afterwards."""
    seen_ids: set[str] = set()
    entries: list[DiffEntry] = []
    after_zone: dict[str, RecordData] = dict(current)

    for i, op in enumerate(ops):
        base = f"changes[{i}]"
        if isinstance(op, CreateOp):
            name = validate_name(op.name, zone=zone, rtype=op.type, field=f"{base}.name")
            value = validate_value(op.value, rtype=op.type, field=f"{base}.value")
            priority = _priority(op.type, op.priority, required=True, field=f"{base}.priority")
            if op.type == "CNAME" and name == "@":
                raise validation_error(f"{base}.name", "A CNAME cannot sit at the zone apex (@).")
            record = RecordData(name=name, type=op.type, value=value, ttl=op.ttl, priority=priority)
            _check_cname_self(zone, record, f"{base}.value")
            after_zone[f"new:{i}"] = record
            entries.append(DiffEntry(operation="create", record_id=None, before=None, after=record))
            continue

        if op.record_id in seen_ids:
            raise validation_error(f"{base}.record_id", "A record_id may appear only once per proposal.")
        seen_ids.add(op.record_id)
        before = current.get(op.record_id)
        if before is None:
            raise validation_error(
                f"{base}.record_id",
                "Unknown record_id for this zone.",
                "Read the zone with list_dns_records and use one of its record_id values.",
            )
        if isinstance(op, DeleteOp):
            del after_zone[op.record_id]
            entries.append(DiffEntry(operation="delete", record_id=op.record_id, before=before, after=None))
            continue

        value = validate_value(op.value, rtype=before.type, field=f"{base}.value")
        if op.priority is not None:
            priority = _priority(before.type, op.priority, required=False, field=f"{base}.priority")
        else:
            priority = before.priority
        updated = RecordData(
            name=before.name,
            type=before.type,
            value=value,
            ttl=op.ttl if op.ttl is not None else before.ttl,
            priority=priority,
        )
        _check_cname_self(zone, updated, f"{base}.value")
        after_zone[op.record_id] = updated
        entries.append(DiffEntry(operation="update", record_id=op.record_id, before=before, after=updated))

    check_zone(after_zone)
    warnings = []
    if _has_apex_address(current) and not _has_apex_address(after_zone):
        warnings.append(
            f"This change removes the last address record (A/AAAA) at @: {zone} will stop resolving."
        )
    return Plan(entries=entries, warnings=warnings)


def check_zone(zone_records: dict[str, RecordData]) -> None:
    """Rules on the resulting zone. Raises VALIDATION_ERROR (field 'changes')."""
    if len(zone_records) > MAX_RECORDS_PER_ZONE:
        raise validation_error("changes", f"A zone holds at most {MAX_RECORDS_PER_ZONE} records.")
    keys: set[tuple[str, str, str, int | None]] = set()
    by_name: dict[str, list[RecordData]] = {}
    for record in zone_records.values():
        key = (record.name, record.type, record.value, record.priority)
        if key in keys:
            raise validation_error(
                "changes", f"Duplicate record: {record.name} {record.type} {record.value}."
            )
        keys.add(key)
        by_name.setdefault(record.name, []).append(record)
    for name, group in by_name.items():
        if any(r.type == "CNAME" for r in group) and len(group) > 1:
            raise validation_error(
                "changes",
                f"A CNAME at {name!r} cannot coexist with other records of the same name.",
            )


def new_record_id() -> str:
    return str(uuid.uuid4())


def _priority(rtype: str, priority: int | None, *, required: bool, field: str) -> int | None:
    if rtype == "MX":
        if priority is None and required:
            raise validation_error(field, "MX records need a priority (0-65535).")
        return priority
    if priority is not None:
        raise validation_error(field, "priority is allowed for MX records only.")
    return None


def _check_cname_self(zone: str, record: RecordData, field: str) -> None:
    if record.type != "CNAME":
        return
    own = zone if record.name == "@" else f"{record.name}.{zone}"
    if record.value == own:
        raise validation_error(field, "A CNAME cannot point at its own name.")


def _has_apex_address(zone_records: dict[str, RecordData]) -> bool:
    return any(r.name == "@" and r.type in ("A", "AAAA") for r in zone_records.values())
