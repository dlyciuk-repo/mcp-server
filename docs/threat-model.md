# Threat model

Scope: the Domain Ops MCP server (stdio and stateless HTTP), its SQLite database and its calls to RDAP and DNS-over-HTTPS. The MCP client and the model are outside the trust boundary: the server treats every tool argument as attacker-controlled.

## Assets

- Customers' DNS zones (integrity, availability of their websites and mail)
- Which domains belong to which customer (confidentiality)
- Customer tokens and the request-state key
- The audit trail (who changed what, and whether a human approved)

## Actors

| Actor | Can |
| --- | --- |
| The model | Call any tool with any arguments; be steered by text in a ticket, a web page or a DNS record |
| A customer (human) | Use their own token; approve or refuse dialogs; configure their client |
| Another customer | Hold a valid token for their own account |
| Network attacker | Reach the HTTP port if exposed; replay or tamper with requests |
| Upstream services | RDAP servers and the DoH resolver return arbitrary content or nothing |

## Threats and mitigations

| # | Threat | Mitigation | Where |
| --- | --- | --- | --- |
| T1 | Prompt injection (ticket, TXT record, RDAP text) makes the model change or delete records | No write without a human confirmation in a client dialog; the dialog text is built by the server from the validated diff; max. 10 operations; removing the last apex address is called out. External data is returned as fields, never acted on | `domain/confirmation.py`, `tools/changes.py`; scenarios 3, 4 |
| T2 | The model acts for another customer | Identity comes from the token (stdio: at start; HTTP: per request), never from arguments; unknown arguments such as `customer_id` are rejected | `tools/runner.py`, `http.py`; security tests |
| T3 | Enumerating other customers' domains or changes | Someone else's domain, record or `change_id` gives the same error as a missing one; IDs are random UUIDv4 | `domain/changes.py`, `tools/zones.py`; scenarios 2, 12 |
| T4 | Forged or replayed confirmation state (`requestState`) | Encrypted and authenticated by the SDK (AES-256-GCM), bound to the tool, an arguments digest, the customer and a 5-minute TTL; rejected otherwise; forged attempts are logged | `server.py`; scenarios 15, 19 |
| T5 | Applying a stale proposal over a zone that changed | Optimistic locking on the zone version, re-checked inside `BEGIN IMMEDIATE` after the human answered; proposals expire after 10 minutes | scenarios 6, 11 |
| T6 | Double application, double rollback | Stored results are replayed without a second dialog or write | scenario 7 |
| T7 | Rollback destroys later changes | Allowed only if the records still hold the change's "after" state and the restored zone passes all rules | scenario 13 |
| T8 | Harmful record values (private or loopback IPs, CNAME loops, `NS`/`SOA` takeover, wildcard, oversized TXT) | Strict validation with field paths; only `A`, `AAAA`, `CNAME`, `MX`, `TXT` writable | `domain/validation.py`; scenarios 5, 16, 26 |
| T9 | Resource exhaustion by a looping agent | 60 calls a minute and 20 writes an hour per customer (SQLite counters); bounded inputs (10 ops, 1024-char TXT, 200 records a zone); bounded external responses | `domain/limits.py`; scenarios 17, 18 |
| T10 | Slow or hostile upstreams | 5 s timeout, HTTPS only (redirects to HTTP refused), size caps, control characters stripped, 5-minute cache | `clients/`; scenario 10 |
| T11 | Token theft from files or logs | Tokens and the key live in the macOS Keychain; the MCP client config holds a profile name only; the database stores SHA-256 hashes; tokens are never logged; rotation and revocation commands | `config.py`, `auth.py`, `cli.py` |
| T12 | Unauthenticated HTTP access, DNS rebinding | 401 before the MCP layer for a missing or unknown Bearer token; Host header allowlist (local hosts by default); container port bound to 127.0.0.1 | `http.py`, `docker-compose.yml`; scenario 25 |
| T13 | Secrets committed to the repository | Only names in `.env.example`; gitleaks in pre-commit and on the full history in CI | `.pre-commit-config.yaml`, CI |
| T14 | Supply chain | `uv.lock` committed and installed with `--locked`; CI actions pinned to commit SHAs; base images pinned by digest; Dependabot | `Dockerfile`, CI |
| T15 | Repudiation ("I never approved that") | Every lifecycle transition and confirmation outcome in the `audit_log` table; every call as a JSON line | `audit.py`, `domain/changes.py` |

## Accepted risks and limitations

- **The client shows the dialog (PRD 5.4).** The model cannot forge the dialog or its text, but a user can configure a client to auto-approve, and a compromised client can answer for the user. Confirmation outside the client (customer panel, e-mail) would be needed for production; it is out of scope.
- **Accept approves.** The form's field defaults to "apply" (docs/decisions.md, D5), so a reflexive Enter approves. The dialog still lists every change and warns about removing the last apex address.
- **Clients that cannot show dialogs fail closed.** The Claude Code desktop app and headless `claude -p` decline or cancel; nothing changes, but those clients cannot make changes.
- **Static Bearer tokens instead of MCP OAuth** (PRD 8). Tokens do not expire on their own; rotate with `tokens create` and revoke with `tokens revoke`.
- **The request-state key reaches the container as an environment variable** in Docker mode. It is not written to the image or to disk, but `docker inspect` on the host shows it. Acceptable for a local demo.
- **Audit integrity.** The audit table and the log are not tamper-evident; anyone with write access to the database or the log can change them.
- **SQLite and one process.** Limits and locking assume a single server instance (or a shared database file). Several instances would need the shared request-state key (supported) and a shared database.
- **SDK internals.** The audit middleware is placed ahead of the SDK's own request-state middleware by inserting into a list the SDK documents as subject to change in 2.x minors; a test covers the forged-state log line.
