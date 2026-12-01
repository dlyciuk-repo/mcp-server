from __future__ import annotations

from pathlib import Path

import pytest

from domain_ops import cli
from domain_ops.auth import UnknownTokenError, customer_for_token, hash_token, issue_token
from domain_ops.clock import FixedClock
from domain_ops.config import (
    REQUEST_STATE_KEY_ACCOUNT,
    MissingSecretError,
    Settings,
    load_stdio_token,
    token_account,
)
from domain_ops.storage.repository import Repository, connect


class MemoryStore:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, account: str) -> str | None:
        return self.data.get(account)

    def set(self, account: str, value: str) -> None:
        self.data[account] = value

    def delete(self, account: str) -> None:
        self.data.pop(account, None)


def test_issue_and_resolve_token(repo: Repository, clock: FixedClock) -> None:
    token = issue_token(repo, clock, "cust_acme", "acme")
    assert customer_for_token(repo, token) == "cust_acme"
    stored = repo._conn.execute("SELECT token_hash FROM tokens").fetchall()
    assert [r["token_hash"] for r in stored] == [hash_token(token)]
    assert token not in str([dict(r) for r in repo._conn.execute("SELECT * FROM tokens")])


def test_unknown_token_and_customer(repo: Repository, clock: FixedClock) -> None:
    with pytest.raises(UnknownTokenError) as exc:
        customer_for_token(repo, "made-up-token")
    assert "made-up-token" not in str(exc.value)
    with pytest.raises(ValueError, match="Unknown customer"):
        issue_token(repo, clock, "cust_nobody", "x")


def test_stdio_token_prefers_keychain_profile() -> None:
    store = MemoryStore()
    store.set(token_account("acme"), "from-keychain")
    settings = Settings(profile="acme")
    assert load_stdio_token(settings, store, env={"DOMAIN_OPS_TOKEN": "from-env"}) == "from-keychain"
    assert load_stdio_token(Settings(profile=None), store, env={"DOMAIN_OPS_TOKEN": "from-env"}) == "from-env"
    with pytest.raises(MissingSecretError):
        load_stdio_token(Settings(profile="missing"), store, env={})


def test_repository_scopes_by_customer(repo: Repository) -> None:
    assert [d.name for d in repo.list_domains("cust_acme")] == ["acme-bakery.test", "example.com"]
    assert [d.name for d in repo.list_domains("cust_bistro")] == ["bistro.test"]
    assert repo.owned_zone_version("cust_acme", "bistro.test") is None
    assert repo.owned_zone_version("cust_bistro", "bistro.test") == 1
    assert repo.list_records("acme-bakery.test")[0].name == "@"


def test_schema_init_is_idempotent(repo: Repository) -> None:
    repo.init_schema(seed=True)
    assert len(repo.list_records("acme-bakery.test")) == 7


# CLI with an in-memory secret store and a temporary database


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "t.db"
    monkeypatch.setenv("DOMAIN_OPS_DB_PATH", str(path))
    monkeypatch.delenv("DOMAIN_OPS_PROFILE", raising=False)
    monkeypatch.delenv("DOMAIN_OPS_TOKEN", raising=False)
    monkeypatch.delenv("DOMAIN_OPS_REQUEST_STATE_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no stray .env
    return path


def test_cli_db_init_and_tokens_create(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = MemoryStore()
    assert cli.main(["db", "init", "--seed"], store=store) == 0
    assert cli.main(["tokens", "create", "--customer", "cust_acme", "--profile", "acme"], store=store) == 0
    token = store.get(token_account("acme"))
    assert token is not None and token in capsys.readouterr().out
    check = Repository(connect(db))
    assert customer_for_token(check, token) == "cust_acme"
    check.close()
    assert cli.main(["tokens", "create", "--customer", "cust_nobody", "--profile", "x"], store=store) == 2


def test_cli_secrets_init(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = MemoryStore()
    assert cli.main(["secrets", "init"], store=store) == 0
    key = store.get(REQUEST_STATE_KEY_ACCOUNT)
    assert key is not None and len(bytes.fromhex(key)) == 32
    assert key not in capsys.readouterr().out
    assert cli.main(["secrets", "init"], store=store) == 0
    assert store.get(REQUEST_STATE_KEY_ACCOUNT) == key
    assert cli.main(["secrets", "init", "--force"], store=store) == 0
    assert store.get(REQUEST_STATE_KEY_ACCOUNT) != key


def test_cli_serve_fails_closed_without_token(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["serve"], store=MemoryStore()) == 2
    assert "Server not started" in capsys.readouterr().err


def test_cli_serve_fails_closed_with_unknown_token(
    db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DOMAIN_OPS_TOKEN", "not-a-real-token")
    monkeypatch.setenv("DOMAIN_OPS_REQUEST_STATE_KEY", "ab" * 32)
    assert cli.main([], store=MemoryStore()) == 2
    err = capsys.readouterr().err
    assert "Unknown customer token" in err and "not-a-real-token" not in err


def test_rotation_revokes_previous_token(repo: Repository, clock: FixedClock) -> None:
    old = issue_token(repo, clock, "cust_acme", "acme")
    new = issue_token(repo, clock, "cust_acme", "acme")
    assert customer_for_token(repo, new) == "cust_acme"
    with pytest.raises(UnknownTokenError):
        customer_for_token(repo, old)
    other = issue_token(repo, clock, "cust_bistro", "bistro")
    assert customer_for_token(repo, other) == "cust_bistro"
    assert customer_for_token(repo, new) == "cust_acme"


def test_rotation_failure_keeps_previous_token(repo: Repository, clock: FixedClock) -> None:
    old = issue_token(repo, clock, "cust_acme", "acme")
    with pytest.raises(Exception):  # noqa: B017 - foreign key violation from SQLite
        repo.replace_profile_token("deadbeef", "cust_missing", "acme", "2026-12-01")
    assert customer_for_token(repo, old) == "cust_acme"


def test_cli_tokens_rotate_and_revoke(db: Path) -> None:
    store = MemoryStore()
    assert cli.main(["db", "init", "--seed"], store=store) == 0
    assert cli.main(["tokens", "create", "--customer", "cust_acme", "--profile", "acme"], store=store) == 0
    first = store.get(token_account("acme"))
    assert cli.main(["tokens", "create", "--customer", "cust_acme", "--profile", "acme"], store=store) == 0
    second = store.get(token_account("acme"))
    assert first and second and first != second
    check = Repository(connect(db))
    rows = check._conn.execute("SELECT COUNT(*) FROM tokens WHERE profile = 'acme'").fetchone()[0]
    assert rows == 1
    with pytest.raises(UnknownTokenError):
        customer_for_token(check, first)
    check.close()

    assert cli.main(["tokens", "revoke", "--profile", "acme"], store=store) == 0
    assert store.get(token_account("acme")) is None
    check = Repository(connect(db))
    with pytest.raises(UnknownTokenError):
        customer_for_token(check, second)
    check.close()
    assert cli.main(["tokens", "revoke", "--profile", "acme"], store=store) == 0  # idempotent


def test_cli_serve_fails_closed_without_request_state_key(
    db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["serve", "--http"], store=MemoryStore()) == 2
    assert "request-state key" in capsys.readouterr().err


@pytest.mark.parametrize("raw", ["zz" * 32, "ab" * 8])
def test_request_state_key_must_be_32_hex_bytes(raw: str) -> None:
    from domain_ops.config import load_request_state_key

    with pytest.raises(MissingSecretError):
        load_request_state_key(MemoryStore(), env={"DOMAIN_OPS_REQUEST_STATE_KEY": raw})


def test_cli_tokens_create_print_only_skips_keychain(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = MemoryStore()
    assert cli.main(["db", "init", "--seed"], store=store) == 0
    capsys.readouterr()
    assert (
        cli.main(
            ["tokens", "create", "--customer", "cust_acme", "--profile", "http", "--print-only"], store=store
        )
        == 0
    )
    token = capsys.readouterr().out.strip().splitlines()[-1]
    assert store.data == {}
    check = Repository(connect(db))
    assert customer_for_token(check, token) == "cust_acme"
    check.close()


def test_keychain_store_without_keyring_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """Docker has no keyring: reads return nothing and deletes are no-ops instead of crashing."""
    import keyring
    from keyring.backends.fail import Keyring as FailKeyring

    from domain_ops.config import KeychainStore

    monkeypatch.setattr(keyring, "get_keyring", lambda: FailKeyring())
    keyring.set_keyring(FailKeyring())
    store = KeychainStore()
    assert store.get("anything") is None
    store.delete("anything")
