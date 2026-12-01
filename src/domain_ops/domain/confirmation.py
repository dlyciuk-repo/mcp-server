"""Confirmation text built by the server from the validated plan. No model text reaches the dialog."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from domain_ops.domain.models import DiffEntry, RecordData

Outcome = Literal["approved", "declined", "cancelled", "not_confirmed"]


class Confirm(BaseModel):
    """The only field of the confirmation form (PRD 5.4).

    Defaults to true, so pressing accept approves (one deliberate action). Declining or cancelling
    refuses; an unticked field refuses too, but clients differ in whether they let the user untick
    it. With a false default, real users pressed accept and were refused (docs/decisions.md, D5).
    """

    confirm: bool = Field(
        default=True, title="Apply this change", description="To refuse, decline or cancel this dialog."
    )


def describe(entry: DiffEntry) -> str:
    if entry.operation == "create" and entry.after is not None:
        return f"+ add     {_record(entry.after)}"
    if entry.operation == "delete" and entry.before is not None:
        return f"- remove  {_record(entry.before)}"
    if entry.before is not None and entry.after is not None:
        return f"~ change  {_record(entry.before)}\n          -> {_record(entry.after)}"
    raise ValueError("incomplete diff entry")


def apply_message(domain: str, entries: list[DiffEntry], warnings: list[str]) -> str:
    lines = [f"Apply {len(entries)} change(s) to the DNS zone {domain}?", ""]
    lines += [describe(e) for e in entries]
    if warnings:
        lines += ["", *(f"WARNING: {w}" for w in warnings)]
    lines += ["", "Nothing changes unless you approve."]
    return "\n".join(lines)


def rollback_message(domain: str, change_id: str, entries: list[DiffEntry]) -> str:
    lines = [f"Roll back change {change_id} in the DNS zone {domain}?", "This will:", ""]
    lines += [describe(e) for e in reverse(entries)]
    lines += ["", "Nothing changes unless you approve."]
    return "\n".join(lines)


def reverse(entries: list[DiffEntry]) -> list[DiffEntry]:
    """The diff that undoes `entries`, in reverse order."""
    undo: list[DiffEntry] = []
    for e in reversed(entries):
        if e.operation == "create":
            undo.append(DiffEntry(operation="delete", record_id=e.record_id, before=e.after, after=None))
        elif e.operation == "delete":
            undo.append(DiffEntry(operation="create", record_id=e.record_id, before=None, after=e.before))
        else:
            undo.append(DiffEntry(operation="update", record_id=e.record_id, before=e.after, after=e.before))
    return undo


def _record(r: RecordData) -> str:
    value = f'"{r.value}"' if r.type == "TXT" else r.value
    priority = f" {r.priority}" if r.priority is not None else ""
    return f"{r.name} {r.type}{priority} {value} (TTL {r.ttl})"
