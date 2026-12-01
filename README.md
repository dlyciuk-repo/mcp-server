# Domain Ops MCP

An MCP server that lets a hosting company's support AI agent read domain data and safely change a customer's DNS records. The point of the project is tool design for agents: permissions, validation and change approval are enforced by the server, not by how the model behaves.

Portfolio project. All customers and zones are fictional, use reserved names only (`.test`, `example.*`) and touch no real DNS provider. Not affiliated with any hosting company.

- Requirements: [.ai/prd.md](.ai/prd.md) · stack: [.ai/tech-stack.md](.ai/tech-stack.md)
- How to use it: [docs/user-guide.md](docs/user-guide.md)
- Threats and mitigations: [docs/threat-model.md](docs/threat-model.md) · design decisions: [docs/decisions.md](docs/decisions.md) · demo: [docs/demo.md](docs/demo.md)

## What the agent gets

| Tool | Does | Safeguards |
| --- | --- | --- |
| `lookup_domain` | Registration data from public RDAP | Contacts dropped, output bounded, 5 s timeout, 5 min cache |
| `resolve_dns` | Records visible on the internet (DNS-over-HTTPS) | `NXDOMAIN`/`SERVFAIL` returned as data |
| `list_my_domains` | The customer's hosted domains | Customer from the token, never from arguments |
| `list_dns_records` | Records of one hosted zone with `record_id` and zone version | Someone else's domain looks exactly like a missing one |
| `propose_dns_change` | Validates up to 10 operations, stores a proposal, returns a diff | Changes nothing; strict DNS rules; expires in 10 minutes |
| `apply_dns_change` | Applies a proposal after a human confirms it in a dialog | Dialog text built by the server; zone version re-checked in the write transaction; idempotent |
| `rollback_dns_change` | Restores the state before an applied change | Confirmation too; refused if the records changed since |
| `audit://changes` (resource) | The customer's last 50 changes | Own changes only |

Every call is logged as one JSON line on stderr. Limits per customer: 60 tool calls a minute, 20 zone writes an hour. Errors carry a stable code and a hint, in the text and in structured content.

## Requirements

- macOS (secrets live in the Keychain), [uv](https://docs.astral.sh/uv/) 0.13+
- An MCP client with form elicitation for write tools: **Claude Code CLI in a terminal**. The Claude Code desktop app and the VS Code extension decline confirmation dialogs without showing them (the server then changes nothing); see [docs/decisions.md](docs/decisions.md), D4.
- Docker, only for the HTTP mode

## Local setup (stdio)

```bash
uv sync
uv run domain-ops db init --seed
uv run domain-ops secrets init
uv run domain-ops tokens create --customer cust_acme --profile acme
```

`secrets init` puts the key that seals confirmation state into the Keychain. `tokens create` stores the customer token in the Keychain under a profile and only its SHA-256 hash in the database. Running it again rotates the token; `tokens revoke --profile acme` revokes it.

Connect it to Claude Code. The client configuration holds only the profile name, never the token:

```bash
claude mcp add domain-ops --env DOMAIN_OPS_PROFILE=acme --env DOMAIN_OPS_DB_PATH="$PWD/domain_ops.db" -- uv run --directory "$PWD" domain-ops
```

Then start `claude` in this directory and ask, for example, "add an A record shop → 192.0.2.50 in acme-bakery.test". Seed customers: `cust_acme` (`acme-bakery.test`, `example.com`) and `cust_bistro` (`bistro.test`). Use a token of `cust_bistro` to see the other side of the isolation.

## HTTP mode (Docker)

```bash
make up
make token CUSTOMER=cust_acme PROFILE=http
```

`make up` reads the request-state key from the Keychain (`scripts/compose-up.sh`) and passes it to the container as an environment variable; nothing is written to the image or to a file. The server listens on `http://localhost:8000/mcp` (stateless Streamable HTTP, bound to 127.0.0.1). `make token` prints a Bearer token once.

**Simplification:** HTTP uses static Bearer tokens checked by the server, not the MCP OAuth authorization flow. Requests without a valid token get HTTP 401 before the MCP layer. Over stateless HTTP, confirmations need a client on protocol 2026-07-28 (multi round-trip requests); older clients get `CONFIRMATION_UNAVAILABLE`.

### Testing the HTTP mode

1. Start the server and create a token. The last line printed by `make token` is the token; it is shown only once.

   ```bash
   make up
   make token CUSTOMER=cust_acme PROFILE=http
   export DOMAIN_OPS_HTTP_TOKEN='<the token>'
   ```

2. Check that requests without a valid token are refused:

   ```bash
   curl -i -X POST http://localhost:8000/mcp
   curl -i -X POST http://localhost:8000/mcp -H "Authorization: Bearer wrong"
   ```

   Both answer `401` with `www-authenticate: Bearer realm="domain-ops"`.

3. Run the whole flow with a real confirmation prompt:

   ```bash
   uv run python scripts/http_client.py
   ```

   [scripts/http_client.py](scripts/http_client.py) lists your domains, proposes an A record and applies it. The confirmation dialog is printed in the terminal with the text built by the server; type `y` to approve, anything else to refuse. `DOMAIN_OPS_HTTP_URL` and `DOMAIN_OPS_ZONE` override the endpoint and the zone.

4. Optional: raw JSON-RPC with `curl`. Protocol 2026-07-28 needs the `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers and a `_meta` envelope in the params:

   ```bash
   curl -s http://localhost:8000/mcp \
     -H "Authorization: Bearer $DOMAIN_OPS_HTTP_TOKEN" \
     -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
     -H "MCP-Protocol-Version: 2026-07-28" -H "Mcp-Method: tools/call" -H "Mcp-Name: list_my_domains" \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_my_domains","arguments":{},
          "_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28",
                   "io.modelcontextprotocol/clientCapabilities":{}}}}'
   ```

   With an empty `clientCapabilities`, `apply_dns_change` answers `CONFIRMATION_UNAVAILABLE`. With `{"elicitation":{"form":{}}}` it answers `inputRequests` (the dialog text) and a `requestState`; finishing that second round by hand is tedious, so use the script for confirmations.

5. Clean up: revoke the token inside the container and stop it.

   ```bash
   docker compose exec domain-ops domain-ops tokens revoke --profile http
   make down
   ```

   `make down` keeps the database volume. To also delete it and start from the seed data next time, run `docker compose down -v`.

Do not register the HTTP server in Claude Code with `claude mcp add --transport http … --header "Authorization: Bearer …"` for everyday use: the token would be stored in plain text in `~/.claude.json`. Use stdio with a Keychain profile instead.

## Known limitation: who confirms

The confirmation dialog is shown by the MCP client. The model cannot forge it or write its text, but a user can configure a client to approve automatically. A production system would confirm high-risk changes outside the client (for example in the customer panel). That is out of scope here; see [docs/threat-model.md](docs/threat-model.md).

## Development

```bash
make check
```

Runs `ruff`, `mypy --strict` and `pytest` with a coverage floor of 85% (the same as CI). `uv run pre-commit install` adds ruff, mypy and gitleaks as git hooks. CI (GitHub Actions, actions pinned to commit SHAs) also scans the full history with gitleaks and builds and smoke-tests the image.

Layout: `domain/` holds the rules and the change lifecycle without MCP; `tools/` is a thin MCP layer; `clients/` talks to RDAP and DoH; `storage/` is SQLite. `spikes/` is the throwaway M0 proof of concept.
