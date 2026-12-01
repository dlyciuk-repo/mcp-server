# Domain Ops MCP

MCP server that lets a hosting company's support AI agent read domain data and safely change a customer's DNS records. Portfolio project: all customers and zones are fictional. Requirements: [.ai/prd.md](.ai/prd.md), stack: [.ai/tech-stack.md](.ai/tech-stack.md), decisions: [docs/decisions.md](docs/decisions.md).

Status: M1 (read-only tools). Write tools come in M2.

## Run locally (stdio)

```bash
uv sync
uv run domain-ops db init --seed
uv run domain-ops tokens create --customer cust_acme --profile acme
```

The token is stored in the macOS Keychain (service `domain-ops-mcp`); the MCP client config only names the profile:

```bash
claude mcp add domain-ops --env DOMAIN_OPS_PROFILE=acme --env DOMAIN_OPS_DB_PATH="$PWD/domain_ops.db" -- uv run --directory "$PWD" domain-ops
```

## Checks

```bash
uv run ruff check && uv run mypy src && uv run pytest --cov
```
