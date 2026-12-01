-- Domain Ops schema (M1: customers, tokens, zones, records).
-- Changes, audit and rate limits are added in M2/M3.

CREATE TABLE IF NOT EXISTS customers (
    id   TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

-- Only SHA-256 hashes of tokens are stored.
CREATE TABLE IF NOT EXISTS tokens (
    token_hash  TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(id),
    profile     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS domains (
    name         TEXT PRIMARY KEY,
    customer_id  TEXT NOT NULL REFERENCES customers(id),
    zone_version INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS domains_customer ON domains(customer_id);

CREATE TABLE IF NOT EXISTS records (
    id       TEXT PRIMARY KEY,
    domain   TEXT NOT NULL REFERENCES domains(name),
    name     TEXT NOT NULL,
    type     TEXT NOT NULL CHECK (type IN ('A', 'AAAA', 'CNAME', 'MX', 'TXT')),
    value    TEXT NOT NULL,
    ttl      INTEGER NOT NULL CHECK (ttl BETWEEN 300 AND 86400),
    priority INTEGER CHECK (priority IS NULL OR priority BETWEEN 0 AND 65535)
);

CREATE INDEX IF NOT EXISTS records_domain ON records(domain);
