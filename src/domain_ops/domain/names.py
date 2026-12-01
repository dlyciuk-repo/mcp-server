"""Domain name normalization (IDNA / UTS 46) shared by every tool."""

from __future__ import annotations

import re

import idna

from domain_ops.domain.errors import DomainError, validation_error

MAX_DOMAIN_LENGTH = 253
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


def normalize_domain(raw: str, *, field: str = "domain") -> str:
    """Return the lowercase ASCII (A-label) form of a domain or raise VALIDATION_ERROR.

    Accepts Unicode input (e.g. `zażółć.pl`) and an optional trailing dot.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise validation_error(field, "Domain is required.")
    candidate = raw.strip().rstrip(".")
    if len(candidate) > MAX_DOMAIN_LENGTH * 4:  # cheap guard before IDNA work
        raise validation_error(field, f"Domain is longer than {MAX_DOMAIN_LENGTH} characters.")
    try:
        ascii_name = idna.encode(candidate, uts46=True, std3_rules=True).decode("ascii")
    except idna.IDNAError as exc:
        raise _invalid(field, str(exc)) from None
    ascii_name = ascii_name.lower()
    if len(ascii_name) > MAX_DOMAIN_LENGTH:
        raise validation_error(field, f"Domain is longer than {MAX_DOMAIN_LENGTH} characters.")
    labels = ascii_name.split(".")
    if len(labels) < 2:
        raise _invalid(field, "a domain needs at least two labels, e.g. example.com")
    if not all(_LABEL.match(label) for label in labels):
        raise _invalid(field, "labels may contain only letters, digits and inner hyphens")
    if labels[-1].isdigit():
        raise _invalid(field, "the top-level label cannot be numeric")
    return ascii_name


def tld_of(domain: str) -> str:
    return domain.rsplit(".", 1)[-1]


def _invalid(field: str, reason: str) -> DomainError:
    return validation_error(
        field,
        f"Not a valid domain name: {reason}.",
        hint="Send a domain such as example.com, without scheme, path or port.",
    )
