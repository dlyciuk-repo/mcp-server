"""`domain-ops` command: serve (default), db init, secrets init, tokens create."""

from __future__ import annotations

import argparse
import logging
import secrets
import sys

import anyio
import httpx
import uvicorn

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
from domain_ops.http import RequestIdentity, build_http_app
from domain_ops.server import Deps, build_server
from domain_ops.storage.repository import Repository, connect
from domain_ops.tools.runner import Identity, StaticIdentity


def _repo(settings: Settings) -> Repository:
    return Repository(connect(settings.db_path))


def _clients(http: httpx.AsyncClient, settings: Settings, clock: SystemClock) -> tuple[RdapClient, DohClient]:
    rdap = RdapClient(
        http,
        clock,
        bootstrap_url=settings.rdap_bootstrap_url,
        cache_ttl_s=settings.cache_ttl_s,
        timeout_s=settings.upstream_timeout_s,
    )
    doh = DohClient(
        http,
        clock,
        url=settings.doh_url,
        cache_ttl_s=settings.cache_ttl_s,
        timeout_s=settings.upstream_timeout_s,
    )
    return rdap, doh


def serve(settings: Settings, store: SecretStore, *, http_mode: bool = False) -> int:
    repo = _repo(settings)
    repo.init_schema()
    try:
        state_key = load_request_state_key(store)
        identity: Identity
        if http_mode:
            identity = RequestIdentity()  # customer per request, from the Bearer token
        else:
            identity = StaticIdentity(customer_for_token(repo, load_stdio_token(settings, store)))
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
            rdap, doh = _clients(http, settings, clock)
            deps = Deps(
                repo=repo,
                rdap=rdap,
                doh=doh,
                identity=identity,
                changes=ChangeService(repo, clock, limiter=limiter),
                request_state_key=state_key,
                limiter=limiter,
            )
            if not http_mode:
                await build_server(deps).run_stdio_async()
                return
            app = build_http_app(deps, host=settings.http_host, allowed_hosts=settings.allowed_hosts)
            config = uvicorn.Config(
                app, host=settings.http_host, port=settings.http_port, log_level="warning", access_log=False
            )
            await uvicorn.Server(config).serve()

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


def tokens_create(
    settings: Settings, store: SecretStore, *, customer: str, profile: str, print_only: bool = False
) -> int:
    repo = _repo(settings)
    repo.init_schema()
    try:
        token = issue_token(repo, SystemClock(), customer, profile)
    except ValueError as exc:
        print(f"domain-ops: {exc}", file=sys.stderr)
        return 2
    finally:
        repo.close()
    if print_only:
        print(f"Token for {customer}, profile '{profile}' (not stored in a Keychain).")
        print("Any previous token of this profile is revoked. This is the only time the token is shown:")
        print(token)
        return 0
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
    print(f"Revoked {removed} token(s) of profile '{profile}'; its Keychain entry, if any, is removed.")
    return 0


def main(argv: list[str] | None = None, store: SecretStore | None = None) -> int:
    parser = argparse.ArgumentParser(prog="domain-ops")
    sub = parser.add_subparsers(dest="command")
    serve_p = sub.add_parser("serve", help="run the MCP server (stdio by default)")
    serve_p.add_argument("--http", action="store_true", help="stateless Streamable HTTP with Bearer tokens")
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
    tok_create.add_argument(
        "--print-only", action="store_true", help="do not use the Keychain (Docker); print the token once"
    )
    tok_revoke = tok.add_parser("revoke", help="revoke every token of a profile")
    tok_revoke.add_argument("--profile", required=True)

    args = parser.parse_args(argv)
    settings = Settings()
    secret_store = store or KeychainStore()
    match args.command:
        case None:
            return serve(settings, secret_store)
        case "serve":
            return serve(settings, secret_store, http_mode=args.http)
        case "db":
            return db_init(settings, seed=args.seed)
        case "secrets":
            return secrets_init(secret_store, force=args.force)
        case "tokens" if args.tokens_command == "revoke":
            return tokens_revoke(settings, secret_store, profile=args.profile)
        case "tokens":
            return tokens_create(
                settings,
                secret_store,
                customer=args.customer,
                profile=args.profile,
                print_only=args.print_only,
            )
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
