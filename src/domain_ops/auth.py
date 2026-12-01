"""Token -> customer_id. Tokens are stored and compared as SHA-256 hashes only."""

from __future__ import annotations

import hashlib
import secrets

from domain_ops.clock import Clock
from domain_ops.storage.repository import Repository


class UnknownTokenError(RuntimeError):
    """The token does not map to a customer. The message never contains the token."""


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def customer_for_token(repo: Repository, token: str) -> str:
    customer_id = repo.customer_for_token_hash(hash_token(token))
    if customer_id is None:
        raise UnknownTokenError("Unknown customer token.")
    return customer_id


def issue_token(repo: Repository, clock: Clock, customer_id: str, profile: str) -> str:
    """Create (or rotate) the token of a profile; stores only its hash and returns the plain token once.

    Any previous token of the same profile stops working.
    """
    if not repo.customer_exists(customer_id):
        raise ValueError(f"Unknown customer: {customer_id}")
    token = new_token()
    repo.replace_profile_token(hash_token(token), customer_id, profile, clock.now().isoformat())
    return token
