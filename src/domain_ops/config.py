"""Configuration (non-sensitive, from env / .env) and secrets (Keychain first, env fallback)."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Protocol

from pydantic_settings import BaseSettings, SettingsConfigDict

KEYCHAIN_SERVICE = "domain-ops-mcp"
REQUEST_STATE_KEY_ACCOUNT = "request-state-key"


def token_account(profile: str) -> str:
    return f"token:{profile}"


class Settings(BaseSettings):
    """Non-sensitive settings. Secrets never live here."""

    model_config = SettingsConfigDict(env_prefix="DOMAIN_OPS_", env_file=".env", extra="ignore")

    db_path: Path = Path("domain_ops.db")
    profile: str | None = None
    rdap_bootstrap_url: str = "https://data.iana.org/rdap/dns.json"
    doh_url: str = "https://cloudflare-dns.com/dns-query"
    upstream_timeout_s: float = 5.0
    http_host: str = "127.0.0.1"
    http_port: int = 8000
    allowed_hosts: list[str] = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]", "[::1]:*"]
    cache_ttl_s: int = 300


class SecretStore(Protocol):
    def get(self, account: str) -> str | None: ...

    def set(self, account: str, value: str) -> None: ...

    def delete(self, account: str) -> None: ...


class KeychainStore:
    """macOS Keychain via `keyring`, service `domain-ops-mcp`."""

    def get(self, account: str) -> str | None:
        import keyring
        from keyring.errors import KeyringError

        try:
            return keyring.get_password(KEYCHAIN_SERVICE, account)
        except KeyringError:
            return None  # no keyring (Docker, CI): callers fall back to environment variables

    def set(self, account: str, value: str) -> None:
        import keyring

        keyring.set_password(KEYCHAIN_SERVICE, account, value)

    def delete(self, account: str) -> None:
        import keyring
        from keyring.errors import KeyringError

        # Already absent, or no keyring at all (Docker): nothing to remove.
        with contextlib.suppress(KeyringError):
            keyring.delete_password(KEYCHAIN_SERVICE, account)


class MissingSecretError(RuntimeError):
    """A required secret is missing: the server must not start (fail closed)."""


def load_stdio_token(settings: Settings, store: SecretStore, env: dict[str, str] | None = None) -> str:
    """Token for stdio: Keychain entry for DOMAIN_OPS_PROFILE, else DOMAIN_OPS_TOKEN (CI, Docker)."""
    environ = os.environ if env is None else env
    if settings.profile:
        token = store.get(token_account(settings.profile))
        if token:
            return token
    token = environ.get("DOMAIN_OPS_TOKEN")
    if token:
        return token
    raise MissingSecretError(
        "No customer token. Set DOMAIN_OPS_PROFILE to a profile created with "
        "`domain-ops tokens create`, or DOMAIN_OPS_TOKEN in CI/Docker."
    )


MIN_REQUEST_STATE_KEY_BYTES = 32


def load_request_state_key(store: SecretStore, env: dict[str, str] | None = None) -> bytes:
    """Key sealing requestState: Keychain first, DOMAIN_OPS_REQUEST_STATE_KEY (hex) in CI/Docker."""
    environ = os.environ if env is None else env
    raw = store.get(REQUEST_STATE_KEY_ACCOUNT) or environ.get("DOMAIN_OPS_REQUEST_STATE_KEY")
    if not raw:
        raise MissingSecretError("No request-state key. Run `domain-ops secrets init` once.")
    try:
        key = bytes.fromhex(raw)
    except ValueError:
        raise MissingSecretError("The request-state key is not valid hex.") from None
    if len(key) < MIN_REQUEST_STATE_KEY_BYTES:
        raise MissingSecretError("The request-state key is shorter than 32 bytes.")
    return key
