"""Operations of a proposal (PRD 4.1): a discriminated union, unknown fields rejected."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from domain_ops.domain.errors import DomainError, validation_error

WRITABLE_TYPES = ("A", "AAAA", "CNAME", "MX", "TXT")
MAX_OPERATIONS = 10
MIN_TTL = 300
MAX_TTL = 86400
DEFAULT_TTL = 3600

RecordType = Literal["A", "AAAA", "CNAME", "MX", "TXT"]
Ttl = Annotated[int, Field(ge=MIN_TTL, le=MAX_TTL, description="Seconds, 300-86400.")]
Priority = Annotated[int, Field(ge=0, le=65535, description="MX only, 0-65535.")]


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CreateOp(_Op):
    operation: Literal["create"]
    name: str = Field(description="Relative name: '@' for the apex, or e.g. 'www', '_dmarc'.")
    type: RecordType
    value: str
    ttl: Ttl = DEFAULT_TTL
    priority: Priority | None = None


class UpdateOp(_Op):
    """Replaces the value; omitted ttl/priority keep the current ones. name and type cannot change."""

    operation: Literal["update"]
    record_id: str = Field(description="record_id from list_dns_records.")
    value: str
    ttl: Ttl | None = None
    priority: Priority | None = None


class DeleteOp(_Op):
    operation: Literal["delete"]
    record_id: str = Field(description="record_id from list_dns_records.")


Operation = Annotated[CreateOp | UpdateOp | DeleteOp, Field(discriminator="operation")]

_ADAPTER: TypeAdapter[list[Operation]] = TypeAdapter(list[Operation])
_TAGS = {"create", "update", "delete"}


def parse_operations(raw: Any) -> list[CreateOp | UpdateOp | DeleteOp]:
    """Validate the `changes` argument; every failure is VALIDATION_ERROR with a field path."""
    if not isinstance(raw, list):
        raise validation_error("changes", "changes must be a list of operations.")
    if not 1 <= len(raw) <= MAX_OPERATIONS:
        raise validation_error("changes", f"A proposal holds 1-{MAX_OPERATIONS} operations; got {len(raw)}.")
    try:
        return _ADAPTER.validate_python(raw)
    except ValidationError as exc:
        raise _from_pydantic(exc) from None


def operations_json_schema() -> dict[str, Any]:
    """JSON Schema of the `changes` list with $refs inlined, for the tool's input schema."""
    schema = _ADAPTER.json_schema()
    defs = schema.pop("$defs", {})
    inlined = _inline(schema, defs)
    assert isinstance(inlined, dict)
    return inlined


def _inline(node: Any, defs: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            return _inline(defs[ref.removeprefix("#/$defs/")], defs)
        return {k: _inline(v, defs) for k, v in node.items()}
    if isinstance(node, list):
        return [_inline(v, defs) for v in node]
    return node


def _from_pydantic(exc: ValidationError) -> DomainError:
    first = exc.errors()[0]
    loc = list(first.get("loc", ()))
    path = "changes"
    for i, part in enumerate(loc):
        if isinstance(part, int):
            path += f"[{part}]"
        elif i == 1 and part in _TAGS:
            continue  # discriminator tag pydantic adds to the location
        else:
            path += f".{part}"
    kind = first.get("type", "")
    if kind == "extra_forbidden":
        message = f"Unknown field {path}."
        hint = "update changes only value, ttl and priority; to change name or type, delete and create."
    elif kind in ("union_tag_invalid", "union_tag_not_found"):
        path += ".operation"
        message = f"{path}: operation must be one of create, update, delete."
        hint = None
    elif kind == "literal_error" and path.endswith(".type"):
        message = f"{path}: unsupported record type."
        hint = f"Allowed types: {', '.join(WRITABLE_TYPES)}. NS and SOA cannot be changed."
    else:
        message = f"{path}: {first.get('msg', 'invalid value')}."
        hint = None
    return validation_error(path, message, hint)
