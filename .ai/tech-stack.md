# Tech stack: Domain Ops MCP

Version: 0.6 · Date: 2026-12-01 · Related document: `prd.md`

The stack is deliberately small: one library for MCP, one for validation, a standard database and standard quality tools. Every piece can be explained in one sentence in an interview.

## Core

| Area | Choice | Why |
| --- | --- | --- |
| Language | Python 3.13 | Stable, supported by every dependency, modern typing |
| Project manager | `uv` | One tool for the environment, dependencies, lockfile and running; fast in CI and Docker |
| MCP | Official `mcp` SDK 2.x (`MCPServer`), `mcp>=2.3,<3`, locked at 2.3.0 (M0) | Supports the 2026-07-28 specification (including Multi Round-Trip Requests) and older clients from the same server; stdio and Streamable HTTP. v2 was in beta when this document was written, so M0 confirms the API before any production code |
| Validation | Pydantic v2 (`ConfigDict(extra="forbid")`) | Tool input and output schemas, JSON Schema for the model, unknown fields rejected |
| Configuration | `pydantic-settings` | Typed configuration from environment variables and `.env` (non-sensitive settings only) |
| Secrets | `keyring` (macOS Keychain backend) | Encrypted OS storage with no extra service or cost; see Secrets |
| HTTP (RDAP, DoH) | `httpx` (async) | Timeouts, async, easy to mock in tests |
| DNS validation | `ipaddress` (stdlib), `idna` (UTS 46) | IP addresses with private ranges rejected; normalization of domains with non-ASCII characters |
| Database | SQLite via `sqlite3` (stdlib), schema in a SQL file, WAL and foreign keys enabled | No infrastructure; `BEGIN IMMEDIATE` on `apply` gives a consistent zone-version check and write |
| `requestState` protection | SDK `RequestStateSecurity` (AES-256-GCM via `cryptography`), key from configuration | The client echoes the state on retry, so the server must detect tampering. The SDK binds it to the tool, an arguments digest, the principal (`customer_id`), the audience and a TTL; no own HMAC (`docs/decisions.md`, D2) |
| Rate limits | Fixed-window counters in a SQLite table | Per customer, survive restarts and stateless HTTP requests; no Redis needed for a single instance |
| RDAP/DoH cache | Simple in-memory cache with a 5-minute TTL | Fewer requests to registries, no extra dependency |
| Logging and audit | `structlog` (JSON) + `audit_log` table in SQLite | Machine-readable logs, change audit with before and after state |

In SDK v1 the server class was called `FastMCP`; in v2 it is `MCPServer`. The separate `fastmcp` project (4.x) is not needed: the official SDK is enough and has fewer dependencies.

## External data sources

| Data | Source | Notes |
| --- | --- | --- |
| Domain registration | RDAP: the server listed in the IANA bootstrap file (`https://data.iana.org/rdap/dns.json`); for `.pl` that is `https://rdap.dns.pl/domain/<domain>` | The bootstrap file is fetched at startup and cached. NASK adds its own response extension (`nask0`), so the parser ignores unknown fields. Contact data is dropped. |
| DNS records on the internet | DNS-over-HTTPS, Cloudflare JSON API (`https://cloudflare-dns.com/dns-query`, header `accept: application/dns-json`) | Public, no key |
| "Hosting" zones | Local SQLite database with seed data | Fictional customers; `.test` and `example.*` domains only |

## Transport, identity and confirmations

| Mode | Transport | Customer identity |
| --- | --- | --- |
| Local (Claude Code, MCP Inspector) | stdio | Token read from the Keychain for the profile in `DOMAIN_OPS_PROFILE` (not a secret, safe in `.mcp.json`), hashed and mapped to `customer_id` at startup. `DOMAIN_OPS_TOKEN` only as a fallback in CI and Docker |
| Remote (M4) | Streamable HTTP, stateless | `Authorization: Bearer <token>` header on every request; tokens stored hashed in the database |

Missing or unknown Bearer token over HTTP: an ASGI middleware returns 401 with `WWW-Authenticate: Bearer` before the MCP layer.

Confirmations: form-mode elicitation behind one `Confirmer` interface (`domain/confirmation.py`) with two implementations:

| Negotiated protocol | Mechanism | State |
| --- | --- | --- |
| 2026-07-28 | Multi Round-Trip Requests (`InputRequiredResult` in SDK v2) | None in memory: the `change_id` lives in the database and `requestState` is sealed by the SDK |
| Older, client declared `elicitation`, session available (stdio, stateful HTTP) | Classic `elicitation/create` request inside the tool call | Held by the open call |
| Older, stateless HTTP or no `elicitation` capability | None | `CONFIRMATION_UNAVAILABLE` |

Clients for testing:

| Client | Elicitation | Notes |
| --- | --- | --- |
| Claude Code in the terminal (CLI) | Yes, since v2.1.76 | Main demo client |
| Claude Code in the VS Code extension | Auto-decline was reported | Check on the current version before the demo |
| MCP Inspector | To be checked (2026-07-28 support) | Manual tool testing |
| `mcp` SDK client in tests | Yes (`elicitation_callback`) | Automated tests for accept, decline and forged state |

## Secrets

Secrets (request-state key, Bearer tokens) are never stored in plain-text files on disk. Locally they live in the macOS Keychain, which is encrypted and unlocked with the user's login.

| Environment | Where secrets live | How the app reads them |
| --- | --- | --- |
| Local (macOS) | macOS Keychain, service `domain-ops-mcp` | `keyring` library in `config.py`. Request-state key created once with `uv run domain-ops secrets init` (`secrets.token_hex(32)`, account `request-state-key`). Customer tokens created with `uv run domain-ops tokens create --customer <id> --profile <name>` (`secrets.token_urlsafe(32)`, account `token:<profile>`) |
| Docker | Keychain on the host, passed in at start | `make up` runs `scripts/compose-up.sh`, which reads them with `security find-generic-password -w`, exports them as environment variables and starts `docker compose up`; `docker-compose.yml` only lists the variable names. Nothing is written to the image or to a file. A bare `docker compose up` without the script fails at startup (missing secret) |
| CI (GitHub Actions) | GitHub Actions encrypted secrets | Environment variables; tests use throwaway keys generated per run |

- `config.py` reads the Keychain first and falls back to environment variables (Docker, CI). A missing secret stops the server at startup (fail closed).
- `.env.example` lists variable names only, with no values. `.env` is in `.gitignore` and holds no secrets, only non-sensitive settings.
- Tokens are stored in the database as SHA-256 hashes only (enough for random 256-bit tokens; no slow hash needed); the plain token is shown once when created and kept in the Keychain for local use.
- `gitleaks` in pre-commit and CI catches a secret committed by mistake.

## Quality and testing

| Area | Tool |
| --- | --- |
| Tests | `pytest`, `anyio` (pytest plugin; the SDK uses the same async library), `pytest-cov` |
| Time in tests | Injected clock (`Clock` in code) instead of `datetime.now()` |
| HTTP mocking | `respx` for `httpx` |
| Protocol-level tests | `mcp` SDK client in integration tests, with `elicitation_callback` |
| Lint and formatting | `ruff` (lint + format) |
| Types | `mypy --strict` for `src/` |
| Hooks | `pre-commit`: ruff, mypy, `gitleaks` |
| Manual testing | MCP Inspector (`npx @modelcontextprotocol/inspector`) |

## Delivery

| Area | Choice |
| --- | --- |
| Container | Multi-stage `Dockerfile` on `python:3.13-slim` (pinned by digest) with `uv`, non-root user, read-only root filesystem, database in a volume, port published on 127.0.0.1 |
| Local | `uv run domain-ops` for stdio; `make up` for HTTP mode in Docker (secrets from the Keychain, see Secrets) |
| CI | GitHub Actions: `uv sync --locked`, ruff, mypy, pytest with coverage (floor 85%), gitleaks on the full history (container image pinned by digest), image build and a 401 smoke test. Actions pinned to commit SHAs. |
| Dependencies | `uv.lock` committed, Dependabot for updates |

## Repository layout

```text
mcp-server/                 # repository root; Python package: domain_ops
├── .ai/
│   ├── prd.md
│   └── tech-stack.md
├── docs/
│   ├── threat-model.md
│   ├── decisions.md
│   └── demo.md
├── spikes/                 # M0 throwaway proofs of concept; not packaged, excluded from coverage
├── src/domain_ops/
│   ├── server.py           # MCPServer, tool/resource registration and annotations
│   ├── config.py           # pydantic-settings
│   ├── cli.py              # domain-ops: serve [--http], db init, secrets init, tokens create/revoke
│   ├── auth.py             # token → customer_id (hashing, rotation)
│   ├── http.py             # stateless Streamable HTTP, Bearer 401 middleware
│   ├── audit.py            # JSON call log and per-minute limit (middleware)
│   ├── clock.py            # injectable clock
│   ├── tools/
│   │   ├── lookup.py       # lookup_domain, resolve_dns
│   │   ├── zones.py        # list_my_domains, list_dns_records
│   │   ├── changes.py      # propose / apply / rollback, confirmation resolvers
│   │   ├── resources.py    # audit://changes
│   │   └── runner.py       # argument guard, identity, error results
│   ├── domain/
│   │   ├── models.py       # output models
│   │   ├── operations.py   # operation union, schema, error mapping
│   │   ├── changes.py      # ChangeService: lifecycle, apply, rollback
│   │   ├── names.py        # domain normalization (IDNA)
│   │   ├── validation.py   # DNS rules (types, values, CNAME, TTL, IP)
│   │   ├── errors.py       # error codes from the PRD
│   │   ├── confirmation.py # confirmation form and server-built text
│   │   └── limits.py       # per-customer limits
│   ├── clients/
│   │   ├── rdap.py         # IANA bootstrap + queries
│   │   ├── doh.py
│   │   ├── cache.py
│   │   └── sanitize.py     # bounds for external data
│   ├── storage/
│   │   ├── schema.sql
│   │   ├── seed.sql
│   │   └── repository.py
├── .github/              # CI workflow, Dependabot
├── tests/
│   ├── unit/
│   ├── integration/        # through the MCP client
│   └── security/           # malicious scenarios from the PRD
├── scripts/
│   └── compose-up.sh       # Keychain → env vars → docker compose up
├── Makefile                # make up
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── uv.lock
├── .env.example
└── README.md
```

## Conventions for AI agents writing code

- Every tool: Pydantic input and output models, MCP annotations, a docstring telling the model when to use it, and one positive and one negative test.
- Domain logic lives in `domain/` with no dependency on MCP. Tools in `tools/` are a thin layer only.
- `customer_id` never appears in a tool signature.
- Errors only use the codes in `domain/errors.py`; a new code must be added to the PRD first.
- No changes outside the task's scope. A new dependency needs a justification in the PR description.
- Before handing off a task: `uv run ruff check`, `uv run mypy src`, `uv run pytest`.

## To verify at project start (milestone M0)

Each item is proven with a spike in `spikes/`; the outcome goes to `docs/decisions.md`.

- A tool (not only a prompt or resource) on `MCPServer` returning `InputRequiredResult` with an elicitation request and our own signed `requestState`, and reading the answer on the retry (https://py.sdk.modelcontextprotocol.io/v2/handlers/multi-round-trip/).
- The legacy `elicitation/create` path from a tool when the client negotiates an older protocol version, and how the server detects the negotiated version and the client's `elicitation` capability.
- Tool annotations and structured output (output schema from a Pydantic model) in `MCPServer`.
- Returning a tool error result (`isError`) with structured content carrying our error code.
- Which protocol version Claude Code CLI, the VS Code extension and MCP Inspector negotiate, and whether each shows the elicitation form. The answer picks the demo client.
- Bearer middleware in front of the Streamable HTTP app in stateless mode.
- The exact `mcp` version to pin.
