"""API secret / access token header (as Nightscout checks it)."""

from __future__ import annotations

import hashlib

import pytest

from custom_components.nightscout.auth import auth_headers

SECRET = "my-long-api-secret"
SHA1 = hashlib.sha1(SECRET.encode()).hexdigest()


def test_api_secret_is_sent_as_sha1() -> None:
    """Nightscout compares the header with the SHA-1 of API_SECRET, never the plain value."""
    assert auth_headers(f"  {SECRET} ") == {"api-secret": SHA1}


@pytest.mark.parametrize(
    "value",
    [
        "homeassist-0123456789abcdef",  # access token: name prefix + 16 hex
        "-0123456789abcdef",  # token of a subject without word characters
        SHA1,  # already hashed (copied from an uploader)
        SHA1.upper(),
        hashlib.sha512(SECRET.encode()).hexdigest(),
    ],
)
def test_tokens_and_hashes_are_sent_as_is(value: str) -> None:
    assert auth_headers(value) == {"api-secret": value}


@pytest.mark.parametrize("value", [None, "", "   "])
def test_no_credentials_no_header(value: str | None) -> None:
    assert auth_headers(value) == {}
