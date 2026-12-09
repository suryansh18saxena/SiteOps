"""Token helpers for agent enrollment/auth. Tokens are random 256-bit secrets, so a
plain SHA-256 digest is sufficient at rest (no need for a slow password hash)."""

from __future__ import annotations

import hashlib
import hmac
import secrets


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_matches(token: object, token_hash: str) -> bool:
    if not token or not isinstance(token, str) or not token_hash:
        return False
    return hmac.compare_digest(hash_token(token), token_hash)
