"""Hashing helpers for Raspberry per-device tokens (DIN-757)."""

from __future__ import annotations

import hashlib
import secrets


def mint_raspberry_device_token() -> str:
    return secrets.token_urlsafe(32)


def hash_raspberry_device_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
