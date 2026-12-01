"""SQLite access. Every query that returns customer data is scoped by customer_id."""

from __future__ import annotations

import sqlite3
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


def _sql(name: str) -> str:
    return resources.files("domain_ops.storage").joinpath(name).read_text(encoding="utf-8")


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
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

    # customers and tokens

    def customer_exists(self, customer_id: str) -> bool:
        row = self._conn.execute("SELECT 1 FROM customers WHERE id = ?", (customer_id,)).fetchone()
        return row is not None

    def replace_profile_token(self, token_hash: str, customer_id: str, profile: str, created_at: str) -> None:
        """Rotate: the profile keeps exactly one valid token. Old ones are removed atomically."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute("DELETE FROM tokens WHERE profile = ?", (profile,))
            self._conn.execute(
                "INSERT INTO tokens (token_hash, customer_id, profile, created_at) VALUES (?, ?, ?, ?)",
                (token_hash, customer_id, profile, created_at),
            )
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def revoke_profile(self, profile: str) -> int:
        return self._conn.execute("DELETE FROM tokens WHERE profile = ?", (profile,)).rowcount

    def customer_for_token_hash(self, token_hash: str) -> str | None:
        row = self._conn.execute(
            "SELECT customer_id FROM tokens WHERE token_hash = ?", (token_hash,)
        ).fetchone()
        return None if row is None else str(row["customer_id"])

    # zones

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
        return [RecordRow(r["id"], r["name"], r["type"], r["value"], r["ttl"], r["priority"]) for r in rows]
