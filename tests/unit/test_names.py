from __future__ import annotations

import pytest

from domain_ops.domain.errors import DomainError, ErrorCode
from domain_ops.domain.names import normalize_domain, tld_of


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Example.COM", "example.com"),
        ("example.com.", "example.com"),
        ("  www.example.com ", "www.example.com"),
        ("zażółć.pl", "xn--za-6ja4f8n1l.pl"),
        ("acme-bakery.test", "acme-bakery.test"),
    ],
)
def test_normalizes(raw: str, expected: str) -> None:
    assert normalize_domain(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "localhost",
        "http://example.com",
        "example.com/path",
        "exa mple.com",
        "-bad.com",
        "bad-.com",
        "a..com",
        "example.123",
        "a" * 64 + ".com",
        ".".join(["abcdefghi"] * 30) + ".com",
        "example.com:443",
        "under_score.com",
    ],
)
def test_rejects(raw: str) -> None:
    with pytest.raises(DomainError) as exc:
        normalize_domain(raw)
    assert exc.value.code is ErrorCode.VALIDATION_ERROR
    assert exc.value.payload.field == "domain"


def test_tld() -> None:
    assert tld_of("www.example.co.uk") == "uk"
