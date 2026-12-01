.PHONY: up down token check

## Run the HTTP server in Docker (secrets from the macOS Keychain).
up:
	./scripts/compose-up.sh -d
	@echo "MCP endpoint: http://localhost:8000/mcp (Bearer token: make token CUSTOMER=cust_acme PROFILE=http)"

down:
	docker compose down

## Create (or rotate) an HTTP token inside the container; it is printed once.
token:
	docker compose exec domain-ops domain-ops tokens create --customer $(CUSTOMER) --profile $(PROFILE) --print-only

## Lint, types and tests, as in CI.
check:
	uv run ruff check
	uv run ruff format --check
	uv run mypy src
	uv run pytest --cov --cov-fail-under=85
