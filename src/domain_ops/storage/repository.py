"""SQLite access. Every query that returns customer data is scoped by customer_id."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import resources
from pathlib import Path


@dataclass(frozen=True)
class DomainRow:
    name: str
    zone_version: int
    record_count: int


@dataclass(frozen=True)
class RecordRow:
    id: str
    name: str
    type: str
    value: str
    ttl: int
    priority: int | None


@dataclass(frozen=True)
class ChangeRow:
    id: str
    customer_id: str
    domain: str
    status: str
    zone_version: int
    plan_json: str
    warnings_json: str
    created_at: str
    expires_at: str
    decided_at: str | None
    confirmation_outcome: str | None
    apply_result_json: str | None
    rollback_result_json: str | None


@dataclass(frozen=True)
class AuditRow:
    at: str
    customer_id: str
    change_id: str | None
    domain: str | None
    event: str
    outcome: str | None
    before_json: str | None
    after_json: str | None


def _sql(name: str) -> str:
    return resources.files("domain_ops.storage").joinpath(name).read_text(encoding="utf-8")


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
    return conn


class Repository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def close(self) -> None:
        self._conn.close()

    def init_schema(self, *, seed: bool = False) -> None:
        self._conn.executescript(_sql("schema.sql"))
        if seed:
            self._conn.executescript(_sql("seed.sql"))

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """`BEGIN IMMEDIATE`: takes the write lock up front, so check-then-write is consistent."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    # customers and tokens

    def customer_exists(self, customer_id: str) -> bool:
        row = self._conn.execute("SELECT 1 FROM customers WHERE id = ?", (customer_id,)).fetchone()
        return row is not None

    def replace_profile_token(self, token_hash: str, customer_id: str, profile: str, created_at: str) -> None:
        """Rotate: the profile keeps exactly one valid token. Old ones are removed atomically."""
        with self.transaction():
            self._conn.execute("DELETE FROM tokens WHERE profile = ?", (profile,))
            self._conn.execute(
                "INSERT INTO tokens (token_hash, customer_id, profile, created_at) VALUES (?, ?, ?, ?)",
                (token_hash, customer_id, profile, created_at),
            )

    def revoke_profile(self, profile: str) -> int:
        return self._conn.execute("DELETE FROM tokens WHERE profile = ?", (profile,)).rowcount

    def customer_for_token_hash(self, token_hash: str) -> str | None:
        row = self._conn.execute(
            "SELECT customer_id FROM tokens WHERE token_hash = ?", (token_hash,)
        ).fetchone()
        return None if row is None else str(row["customer_id"])

    # zones and records

    def list_domains(self, customer_id: str) -> list[DomainRow]:
        rows = self._conn.execute(
            """
            SELECT d.name, d.zone_version, COUNT(r.id) AS record_count
            FROM domains d LEFT JOIN records r ON r.domain = d.name
            WHERE d.customer_id = ?
            GROUP BY d.name, d.zone_version
            ORDER BY d.name
            """,
            (customer_id,),
        ).fetchall()
        return [DomainRow(r["name"], r["zone_version"], r["record_count"]) for r in rows]

    def owned_zone_version(self, customer_id: str, domain: str) -> int | None:
        """Zone version if the domain exists and belongs to the customer, else None."""
        row = self._conn.execute(
            "SELECT zone_version FROM domains WHERE name = ? AND customer_id = ?", (domain, customer_id)
        ).fetchone()
        return None if row is None else int(row["zone_version"])

    def list_records(self, domain: str) -> list[RecordRow]:
        rows = self._conn.execute(
            """
            SELECT id, name, type, value, ttl, priority FROM records
            WHERE domain = ?
            ORDER BY CASE WHEN name = '@' THEN 0 ELSE 1 END, name, type, value
            """,
            (domain,),
        ).fetchall()
        return [_record(r) for r in rows]

    def get_record(self, domain: str, record_id: str) -> RecordRow | None:
        row = self._conn.execute(
            "SELECT id, name, type, value, ttl, priority FROM records WHERE domain = ? AND id = ?",
            (domain, record_id),
        ).fetchone()
        return None if row is None else _record(row)

    def insert_record(self, domain: str, record: RecordRow) -> None:
        self._conn.execute(
            "INSERT INTO records (id, domain, name, type, value, ttl, priority) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (record.id, domain, record.name, record.type, record.value, record.ttl, record.priority),
        )

    def update_record(self, domain: str, record: RecordRow) -> None:
        self._conn.execute(
            "UPDATE records SET value = ?, ttl = ?, priority = ? WHERE domain = ? AND id = ?",
            (record.value, record.ttl, record.priority, domain, record.id),
        )

    def delete_record(self, domain: str, record_id: str) -> None:
        self._conn.execute("DELETE FROM records WHERE domain = ? AND id = ?", (domain, record_id))

    def bump_zone_version(self, domain: str) -> int:
        self._conn.execute("UPDATE domains SET zone_version = zone_version + 1 WHERE name = ?", (domain,))
        row = self._conn.execute("SELECT zone_version FROM domains WHERE name = ?", (domain,)).fetchone()
        return int(row["zone_version"])

    # changes

    def insert_change(self, change: ChangeRow) -> None:
        self._conn.execute(
            """
            INSERT INTO changes (id, customer_id, domain, status, zone_version, plan_json, warnings_json,
                                 created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                change.id,
                change.customer_id,
                change.domain,
                change.status,
                change.zone_version,
                change.plan_json,
                change.warnings_json,
                change.created_at,
                change.expires_at,
            ),
        )

    def get_change(self, change_id: str) -> ChangeRow | None:
        row = self._conn.execute("SELECT * FROM changes WHERE id = ?", (change_id,)).fetchone()
        return None if row is None else ChangeRow(**dict(row))

    def set_change_status(
        self,
        change_id: str,
        status: str,
        *,
        decided_at: str | None = None,
        confirmation_outcome: str | None = None,
        apply_result_json: str | None = None,
        rollback_result_json: str | None = None,
    ) -> None:
        self._conn.execute(
            """
            UPDATE changes SET status = ?,
                decided_at = COALESCE(?, decided_at),
                confirmation_outcome = COALESCE(?, confirmation_outcome),
                apply_result_json = COALESCE(?, apply_result_json),
                rollback_result_json = COALESCE(?, rollback_result_json)
            WHERE id = ?
            """,
            (status, decided_at, confirmation_outcome, apply_result_json, rollback_result_json, change_id),
        )

    # rate limits

    def increment_counter(self, customer_id: str, bucket: str, window_start: str) -> int:
        self._conn.execute(
            """
            INSERT INTO rate_limits (customer_id, bucket, window_start, count) VALUES (?, ?, ?, 1)
            ON CONFLICT (customer_id, bucket, window_start) DO UPDATE SET count = count + 1
            """,
            (customer_id, bucket, window_start),
        )
        return self.counter(customer_id, bucket, window_start)

    def counter(self, customer_id: str, bucket: str, window_start: str) -> int:
        row = self._conn.execute(
            "SELECT count FROM rate_limits WHERE customer_id = ? AND bucket = ? AND window_start = ?",
            (customer_id, bucket, window_start),
        ).fetchone()
        return 0 if row is None else int(row["count"])

    def prune_counters(self, customer_id: str, older_than: str) -> None:
        self._conn.execute(
            "DELETE FROM rate_limits WHERE customer_id = ? AND window_start < ?", (customer_id, older_than)
        )

    def recent_changes(self, customer_id: str, limit: int) -> list[ChangeRow]:
        rows = self._conn.execute(
            "SELECT * FROM changes WHERE customer_id = ? ORDER BY created_at DESC, id LIMIT ?",
            (customer_id, limit),
        ).fetchall()
        return [ChangeRow(**dict(r)) for r in rows]

    # audit

    def add_audit(self, row: AuditRow) -> None:
        self._conn.execute(
            """
            INSERT INTO audit_log
                (at, customer_id, change_id, domain, event, outcome, before_json, after_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row.at,
                row.customer_id,
                row.change_id,
                row.domain,
                row.event,
                row.outcome,
                row.before_json,
                row.after_json,
            ),
        )

    def audit_for_change(self, change_id: str) -> list[AuditRow]:
        rows = self._conn.execute(
            """
            SELECT at, customer_id, change_id, domain, event, outcome, before_json, after_json
            FROM audit_log WHERE change_id = ? ORDER BY id
            """,
            (change_id,),
        ).fetchall()
        return [AuditRow(**dict(r)) for r in rows]


def _record(r: sqlite3.Row) -> RecordRow:
    return RecordRow(r["id"], r["name"], r["type"], r["value"], r["ttl"], r["priority"])
