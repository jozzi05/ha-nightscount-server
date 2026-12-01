"""Nightscout credentials (no Home Assistant imports)."""

from __future__ import annotations

import hashlib
import re

# Nightscout access token: subject name (lowercase, word characters, at most 10)
# + "-" + 16 hex digits (lib/authorization/storage.js).
_ACCESS_TOKEN = re.compile(r"^\w{0,10}-[0-9a-f]{16}$")
# Already hashed API secret: SHA-1 or SHA-512 in hex.
_SECRET_HASH = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{128})$")


def auth_headers(secret: str | None) -> dict[str, str]:
    """``api-secret`` header for an API secret or an access token.

    Nightscout compares the header with the SHA-1 / SHA-512 hex of API_SECRET
    (as AAPS, xDrip+ and Loop send it) and also accepts an access token as is
    (lib/server/enclave.js, lib/authorization/index.js).
    """
    secret = (secret or "").strip()
    if not secret:
        return {}
    if _ACCESS_TOKEN.match(secret) or _SECRET_HASH.match(secret):
        return {"api-secret": secret}
    return {"api-secret": hashlib.sha1(secret.encode(), usedforsecurity=False).hexdigest()}
