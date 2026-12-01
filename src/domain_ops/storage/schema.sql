-- Domain Ops schema.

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

-- M2: change proposals and their lifecycle (PRD 4.4).
CREATE TABLE IF NOT EXISTS changes (
    id                   TEXT PRIMARY KEY,
    customer_id          TEXT NOT NULL REFERENCES customers(id),
    domain               TEXT NOT NULL REFERENCES domains(name),
    status               TEXT NOT NULL
                         CHECK (status IN ('proposed', 'applied', 'declined', 'expired', 'rolled_back')),
    zone_version         INTEGER NOT NULL,
    plan_json            TEXT NOT NULL,
    warnings_json        TEXT NOT NULL,
    created_at           TEXT NOT NULL,
    expires_at           TEXT NOT NULL,
    decided_at           TEXT,
    confirmation_outcome TEXT,
    apply_result_json    TEXT,
    rollback_result_json TEXT
);

CREATE INDEX IF NOT EXISTS changes_customer ON changes(customer_id, created_at);

-- Change audit: every lifecycle transition and every confirmation outcome.
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    change_id   TEXT,
    domain      TEXT,
    event       TEXT NOT NULL,
    outcome     TEXT,
    before_json TEXT,
    after_json  TEXT
);

CREATE INDEX IF NOT EXISTS audit_customer ON audit_log(customer_id, at);

-- M3: per-customer fixed-window counters (PRD 5.6). Survive restarts and stateless HTTP.
CREATE TABLE IF NOT EXISTS rate_limits (
    customer_id  TEXT NOT NULL,
    bucket       TEXT NOT NULL CHECK (bucket IN ('calls', 'writes')),
    window_start TEXT NOT NULL,
    count        INTEGER NOT NULL,
    PRIMARY KEY (customer_id, bucket, window_start)
);
