#!/bin/sh
# Start the HTTP server in Docker with secrets read from the macOS Keychain.
# Nothing is written to disk: the key exists only in this process's environment and the container's.
set -eu

if ! key=$(security find-generic-password -s domain-ops-mcp -a request-state-key -w 2>/dev/null); then
    echo "No request-state key in the Keychain. Run: uv run domain-ops secrets init" >&2
    exit 1
fi
DOMAIN_OPS_REQUEST_STATE_KEY="$key"
export DOMAIN_OPS_REQUEST_STATE_KEY
exec docker compose up --build "$@"
