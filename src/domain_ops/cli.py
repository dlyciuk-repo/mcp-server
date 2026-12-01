"""`domain-ops` command: serve (default), db init, secrets init, tokens create."""

from __future__ import annotations

import argparse
import logging
import secrets
import sys

import anyio
import httpx

from domain_ops.audit import configure_logging
from domain_ops.auth import UnknownTokenError, customer_for_token, issue_token
from domain_ops.clients.doh import DohClient
from domain_ops.clients.rdap import RdapClient
from domain_ops.clock import SystemClock
from domain_ops.config import (
    REQUEST_STATE_KEY_ACCOUNT,
    KeychainStore,
    MissingSecretError,
    SecretStore,
    Settings,
    load_request_state_key,
    load_stdio_token,
    token_account,
)
from domain_ops.domain.changes import ChangeService
from domain_ops.domain.limits import RateLimiter
from domain_ops.server import Deps, build_server
from domain_ops.storage.repository import Repository, connect
from domain_ops.tools.runner import StaticIdentity


def _repo(settings: Settings) -> Repository:
    return Repository(connect(settings.db_path))


def serve(settings: Settings, store: SecretStore) -> int:
    repo = _repo(settings)
    repo.init_schema()
    try:
        customer_id = customer_for_token(repo, load_stdio_token(settings, store))
        state_key = load_request_state_key(store)
    except (MissingSecretError, UnknownTokenError) as exc:
        repo.close()
        print(f"domain-ops: {exc} Server not started.", file=sys.stderr)
        return 2

    configure_logging()
    logging.getLogger("httpx").setLevel(logging.WARNING)  # no per-request URL lines on stderr

    async def run() -> None:
        clock = SystemClock()
        limiter = RateLimiter(repo, clock)
        async with httpx.AsyncClient(headers={"user-agent": "domain-ops-mcp"}) as http:
            deps = Deps(
                repo=repo,
                rdap=RdapClient(
                    http,
                    clock,
                    bootstrap_url=settings.rdap_bootstrap_url,
                    cache_ttl_s=settings.cache_ttl_s,
                    timeout_s=settings.upstream_timeout_s,
                ),
                doh=DohClient(
                    http,
                    clock,
                    url=settings.doh_url,
                    cache_ttl_s=settings.cache_ttl_s,
                    timeout_s=settings.upstream_timeout_s,
                ),
                identity=StaticIdentity(customer_id),
                changes=ChangeService(repo, clock, limiter=limiter),
                request_state_key=state_key,
                limiter=limiter,
            )
            await build_server(deps).run_stdio_async()

    try:
        anyio.run(run)
    finally:
        repo.close()
    return 0


def db_init(settings: Settings, *, seed: bool) -> int:
    repo = _repo(settings)
    try:
        repo.init_schema(seed=seed)
    finally:
        repo.close()
    print(f"Database ready at {settings.db_path}{' (seed data loaded)' if seed else ''}.")
    return 0


def secrets_init(store: SecretStore, *, force: bool) -> int:
    if store.get(REQUEST_STATE_KEY_ACCOUNT) and not force:
        print("Request-state key already exists in the Keychain; use --force to replace it.")
        return 0
    store.set(REQUEST_STATE_KEY_ACCOUNT, secrets.token_hex(32))
    print("Request-state key stored in the Keychain (value not shown).")
    return 0


def tokens_create(settings: Settings, store: SecretStore, *, customer: str, profile: str) -> int:
    repo = _repo(settings)
    repo.init_schema()
    try:
        token = issue_token(repo, SystemClock(), customer, profile)
    except ValueError as exc:
        print(f"domain-ops: {exc}", file=sys.stderr)
        return 2
    finally:
        repo.close()
    store.set(token_account(profile), token)
    print(f"Token for {customer} stored in the Keychain as profile '{profile}'.")
    print("Any previous token of this profile is revoked.")
    print("Use DOMAIN_OPS_PROFILE for stdio. For HTTP clients, this is the only time the token is shown:")
    print(token)
    return 0


def tokens_revoke(settings: Settings, store: SecretStore, *, profile: str) -> int:
    repo = _repo(settings)
    repo.init_schema()
    try:
        removed = repo.revoke_profile(profile)
    finally:
        repo.close()
    store.delete(token_account(profile))
    print(f"Revoked {removed} token(s) of profile '{profile}' and removed it from the Keychain.")
    return 0


def main(argv: list[str] | None = None, store: SecretStore | None = None) -> int:
    parser = argparse.ArgumentParser(prog="domain-ops")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the MCP server over stdio (default)")
    db = sub.add_parser("db", help="database commands").add_subparsers(dest="db_command", required=True)
    db_init_p = db.add_parser("init", help="create the schema")
    db_init_p.add_argument("--seed", action="store_true", help="load fictional seed data")
    sec = sub.add_parser("secrets", help="secret commands").add_subparsers(
        dest="secrets_command", required=True
    )
    sec_init = sec.add_parser("init", help="create the request-state key in the Keychain")
    sec_init.add_argument("--force", action="store_true")
    tok = sub.add_parser("tokens", help="token commands").add_subparsers(dest="tokens_command", required=True)
    tok_create = tok.add_parser("create", help="create (or rotate) the token of a profile")
    tok_create.add_argument("--customer", required=True)
    tok_create.add_argument("--profile", required=True)
    tok_revoke = tok.add_parser("revoke", help="revoke every token of a profile")
    tok_revoke.add_argument("--profile", required=True)

    args = parser.parse_args(argv)
    settings = Settings()
    secret_store = store or KeychainStore()
    match args.command:
        case None | "serve":
            return serve(settings, secret_store)
        case "db":
            return db_init(settings, seed=args.seed)
        case "secrets":
            return secrets_init(secret_store, force=args.force)
        case "tokens" if args.tokens_command == "revoke":
            return tokens_revoke(settings, secret_store, profile=args.profile)
        case "tokens":
            return tokens_create(settings, secret_store, customer=args.customer, profile=args.profile)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
