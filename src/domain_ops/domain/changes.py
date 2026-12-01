"""Propose / apply / rollback and the change lifecycle (PRD 4.3-4.4, 5.5). No dependency on MCP.

The `check_*` methods run before the human is asked (ownership, status, idempotency, zone version),
so a repeated or doomed call never shows a dialog. The write methods re-check everything inside
one `BEGIN IMMEDIATE` transaction after the human answered.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import TypeAdapter

from domain_ops.clock import Clock
from domain_ops.domain.confirmation import Outcome, apply_message, reverse, rollback_message
from domain_ops.domain.errors import DomainError, ErrorCode
from domain_ops.domain.limits import RateLimiter
from domain_ops.domain.models import ApplyResult, DiffEntry, ProposeResult, RecordData, RollbackResult
from domain_ops.domain.names import normalize_domain
from domain_ops.domain.operations import parse_operations
from domain_ops.domain.validation import build_plan, check_zone, new_record_id
from domain_ops.storage.repository import AuditRow, ChangeRow, RecordRow, Repository

PROPOSAL_TTL = timedelta(minutes=10)
_DIFF = TypeAdapter(list[DiffEntry])


class ChangeService:
    def __init__(
        self,
        repo: Repository,
        clock: Clock,
        *,
        limiter: RateLimiter | None = None,
        proposal_ttl: timedelta = PROPOSAL_TTL,
    ) -> None:
        self._repo = repo
        self._clock = clock
        self._limiter = limiter or RateLimiter(repo, clock)
        self._ttl = proposal_ttl

    # propose

    def propose(self, customer_id: str, domain: str, changes: Any) -> ProposeResult:
        zone = normalize_domain(domain)
        version = self._repo.owned_zone_version(customer_id, zone)
        if version is None:
            raise DomainError(ErrorCode.DOMAIN_NOT_FOUND, f"No zone for {zone} in your account.")
        ops = parse_operations(changes)
        plan = build_plan(zone, self._current(zone), ops)
        now = self._clock.now()
        change_id = str(uuid.uuid4())
        expires_at = now + self._ttl
        with self._repo.transaction():
            self._repo.insert_change(
                ChangeRow(
                    id=change_id,
                    customer_id=customer_id,
                    domain=zone,
                    status="proposed",
                    zone_version=version,
                    plan_json=_dump(plan.entries),
                    warnings_json=json.dumps(plan.warnings),
                    created_at=now.isoformat(),
                    expires_at=expires_at.isoformat(),
                    decided_at=None,
                    confirmation_outcome=None,
                    apply_result_json=None,
                    rollback_result_json=None,
                )
            )
            self._audit(customer_id, change_id, zone, "proposed", after=_dump(plan.entries))
        return ProposeResult(
            change_id=change_id,
            domain=zone,
            status="proposed",
            zone_version=version,
            expires_at=expires_at,
            diff=plan.entries,
            warnings=plan.warnings,
        )

    # apply

    def check_apply(self, customer_id: str, change_id: str) -> ApplyResult | str:
        """Replayed result, or the confirmation text to show. Raises when no dialog may be shown."""
        change = self._owned(customer_id, change_id)
        replay = self._apply_gate(change)
        if replay is not None:
            return replay
        self._limiter.check_write(customer_id)
        return apply_message(change.domain, _load(change.plan_json), json.loads(change.warnings_json))

    def apply(self, customer_id: str, change_id: str, outcome: Outcome) -> ApplyResult:
        declined = False
        with self._repo.transaction():
            change = self._owned(customer_id, change_id)
            replay = self._apply_gate(change)
            if replay is not None:
                return replay
            now = self._clock.now()
            if outcome != "approved":
                self._repo.set_change_status(
                    change.id, "declined", decided_at=now.isoformat(), confirmation_outcome=outcome
                )
                self._audit(customer_id, change.id, change.domain, "declined", outcome=outcome)
                declined = True
            else:
                self._limiter.check_write(customer_id)
                result = self._write_apply(change, now)
                self._limiter.record_write(customer_id)
        if declined:
            raise DomainError(
                ErrorCode.CONFIRMATION_DECLINED, "The change was not approved. Nothing changed."
            )
        return result

    def _apply_gate(self, change: ChangeRow) -> ApplyResult | None:
        if change.status == "applied" and change.apply_result_json:
            return ApplyResult.model_validate_json(change.apply_result_json).model_copy(
                update={"replayed": True}
            )
        if change.status == "declined":
            raise DomainError(
                ErrorCode.CONFIRMATION_DECLINED, "This change was already declined. Nothing changed."
            )
        if change.status == "rolled_back":
            raise _invalid_state(change.status, "It was applied and then rolled back.")
        if change.status == "expired" or self._expired(change):
            if change.status == "proposed":
                self._expire(change)
            raise DomainError(ErrorCode.PROPOSAL_EXPIRED, "The proposal expired after 10 minutes.")
        current_version = self._repo.owned_zone_version(change.customer_id, change.domain)
        if current_version != change.zone_version:
            raise DomainError(
                ErrorCode.ZONE_CHANGED, f"The zone {change.domain} changed after this proposal."
            )
        return None

    def _write_apply(self, change: ChangeRow, now: datetime) -> ApplyResult:
        applied: list[DiffEntry] = []
        for entry in _load(change.plan_json):
            if entry.operation == "create" and entry.after is not None:
                record_id = new_record_id()
                self._repo.insert_record(change.domain, _row(record_id, entry.after))
                applied.append(entry.model_copy(update={"record_id": record_id}))
            elif entry.operation == "update" and entry.after is not None and entry.record_id:
                self._repo.update_record(change.domain, _row(entry.record_id, entry.after))
                applied.append(entry)
            elif entry.record_id:
                self._repo.delete_record(change.domain, entry.record_id)
                applied.append(entry)
        version = self._repo.bump_zone_version(change.domain)
        result = ApplyResult(
            change_id=change.id,
            domain=change.domain,
            status="applied",
            applied_at=now,
            zone_version=version,
            diff=applied,
            replayed=False,
        )
        self._repo.set_change_status(
            change.id,
            "applied",
            decided_at=now.isoformat(),
            confirmation_outcome="approved",
            apply_result_json=result.model_dump_json(),
        )
        self._audit(
            change.customer_id,
            change.id,
            change.domain,
            "applied",
            outcome="approved",
            before=_dump([e for e in applied if e.before]),
            after=_dump(applied),
        )
        return result

    # rollback

    def check_rollback(self, customer_id: str, change_id: str) -> RollbackResult | str:
        change = self._owned(customer_id, change_id)
        replay = self._rollback_gate(change)
        if replay is not None:
            return replay
        applied = ApplyResult.model_validate_json(change.apply_result_json or "")
        self._check_rollback_possible(change.domain, applied.diff)
        self._limiter.check_write(customer_id)
        return rollback_message(change.domain, change.id, applied.diff)

    def rollback(self, customer_id: str, change_id: str, outcome: Outcome) -> RollbackResult:
        declined = False
        with self._repo.transaction():
            change = self._owned(customer_id, change_id)
            replay = self._rollback_gate(change)
            if replay is not None:
                return replay
            now = self._clock.now()
            if outcome != "approved":
                # The change stays applied; a later rollback request asks again (PRD 4.4).
                self._audit(customer_id, change.id, change.domain, "rollback_declined", outcome=outcome)
                declined = True
            else:
                applied = ApplyResult.model_validate_json(change.apply_result_json or "")
                self._check_rollback_possible(change.domain, applied.diff)
                self._limiter.check_write(customer_id)
                result = self._write_rollback(change, applied.diff, now)
                self._limiter.record_write(customer_id)
        if declined:
            raise DomainError(
                ErrorCode.CONFIRMATION_DECLINED, "The rollback was not approved. Nothing changed."
            )
        return result

    def _rollback_gate(self, change: ChangeRow) -> RollbackResult | None:
        if change.status == "rolled_back" and change.rollback_result_json:
            return RollbackResult.model_validate_json(change.rollback_result_json).model_copy(
                update={"replayed": True}
            )
        if change.status != "applied":
            status = "expired" if change.status == "proposed" and self._expired(change) else change.status
            raise _invalid_state(status, "Only an applied change can be rolled back.")
        return None

    def _check_rollback_possible(self, domain: str, applied: list[DiffEntry]) -> None:
        conflict = DomainError(
            ErrorCode.ROLLBACK_CONFLICT,
            "The records were changed after this change, so it cannot be rolled back safely.",
        )
        for entry in applied:
            assert entry.record_id is not None
            current = self._repo.get_record(domain, entry.record_id)
            if entry.after is None:
                if current is not None:
                    raise conflict
            elif current is None or _data(current) != entry.after:
                raise conflict
        restored = self._current(domain)
        for entry in reverse(applied):
            assert entry.record_id is not None
            if entry.after is None:
                restored.pop(entry.record_id, None)
            else:
                restored[entry.record_id] = entry.after
        try:
            check_zone(restored)
        except DomainError:
            raise conflict from None

    def _write_rollback(self, change: ChangeRow, applied: list[DiffEntry], now: datetime) -> RollbackResult:
        undo = reverse(applied)
        for entry in undo:
            assert entry.record_id is not None
            if entry.operation == "delete":
                self._repo.delete_record(change.domain, entry.record_id)
            elif entry.operation == "create" and entry.after is not None:
                self._repo.insert_record(change.domain, _row(entry.record_id, entry.after))
            elif entry.after is not None:
                self._repo.update_record(change.domain, _row(entry.record_id, entry.after))
        version = self._repo.bump_zone_version(change.domain)
        result = RollbackResult(
            change_id=change.id,
            domain=change.domain,
            status="rolled_back",
            rolled_back_at=now,
            zone_version=version,
            diff=undo,
            replayed=False,
        )
        self._repo.set_change_status(change.id, "rolled_back", rollback_result_json=result.model_dump_json())
        self._audit(
            change.customer_id,
            change.id,
            change.domain,
            "rolled_back",
            outcome="approved",
            before=_dump(applied),
            after=_dump(undo),
        )
        return result

    # helpers

    def _owned(self, customer_id: str, change_id: str) -> ChangeRow:
        change = self._repo.get_change(change_id) if isinstance(change_id, str) else None
        if change is None or change.customer_id != customer_id:
            # Same answer for "does not exist" and "belongs to someone else" (PRD 5.2).
            raise DomainError(ErrorCode.CHANGE_NOT_FOUND, "No such change in your account.")
        return change

    def _expired(self, change: ChangeRow) -> bool:
        return self._clock.now() >= datetime.fromisoformat(change.expires_at)

    def _expire(self, change: ChangeRow) -> None:
        self._repo.set_change_status(change.id, "expired", decided_at=self._clock.now().isoformat())
        self._audit(change.customer_id, change.id, change.domain, "expired")

    def _current(self, domain: str) -> dict[str, RecordData]:
        return {r.id: _data(r) for r in self._repo.list_records(domain)}

    def _audit(
        self,
        customer_id: str,
        change_id: str,
        domain: str,
        event: str,
        *,
        outcome: str | None = None,
        before: str | None = None,
        after: str | None = None,
    ) -> None:
        self._repo.add_audit(
            AuditRow(
                at=self._clock.now().isoformat(),
                customer_id=customer_id,
                change_id=change_id,
                domain=domain,
                event=event,
                outcome=outcome,
                before_json=before,
                after_json=after,
            )
        )


def _invalid_state(status: str, message: str) -> DomainError:
    return DomainError(
        ErrorCode.INVALID_CHANGE_STATE, f"The change is {status}. {message}", current_status=status
    )


def _data(r: RecordRow) -> RecordData:
    return RecordData(name=r.name, type=r.type, value=r.value, ttl=r.ttl, priority=r.priority)


def _row(record_id: str, data: RecordData) -> RecordRow:
    return RecordRow(record_id, data.name, data.type, data.value, data.ttl, data.priority)


def _dump(entries: list[DiffEntry]) -> str:
    return _DIFF.dump_json(entries).decode()


def _load(raw: str) -> list[DiffEntry]:
    return _DIFF.validate_json(raw)
