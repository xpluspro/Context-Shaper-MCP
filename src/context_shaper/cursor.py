"""HMAC-signed opaque cursor: encode / decode / verify."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os

from .schemas import BAD_CURSOR

# Max cursor string length to prevent abuse (64 KB should accommodate any reasonable payload)
_MAX_CURSOR_LEN = 65_536


class CursorError(Exception):
    """Raised when a cursor cannot be decoded or verified."""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = 4 - len(s) % 4
    if pad != 4:
        s += "=" * pad
    return base64.urlsafe_b64decode(s)


def _get_secret() -> str:
    key = os.environ.get("CS_HMAC_KEY")
    if key:
        return key
    key_file = os.environ.get("CS_HMAC_KEY_FILE")
    if key_file:
        with open(key_file) as f:
            return f.read().strip()
    return "default-dev-key-change-me"


def _sign(payload_bytes: bytes, secret: str) -> bytes:
    return hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).digest()


def encode(payload: dict, secret: str | None = None) -> str:
    """Encode a cursor payload dict into an opaque HMAC-signed string."""
    secret = secret or _get_secret()
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    payload_bytes = payload_json.encode("utf-8")
    sig = _sign(payload_bytes, secret)
    return _b64url_encode(payload_bytes) + "." + _b64url_encode(sig)


def decode(cursor: str, secret: str | None = None) -> dict:
    """Decode and verify an HMAC-signed cursor. Raises CursorError on failure."""
    if len(cursor) > _MAX_CURSOR_LEN:
        raise CursorError("cursor exceeds maximum length")
    secret = secret or _get_secret()
    parts = cursor.split(".")
    if len(parts) != 2:
        raise CursorError("invalid cursor format")
    try:
        payload_bytes = _b64url_decode(parts[0])
        sig_bytes = _b64url_decode(parts[1])
    except Exception:
        raise CursorError("invalid cursor encoding")
    expected_sig = _sign(payload_bytes, secret)
    if not hmac.compare_digest(sig_bytes, expected_sig):
        raise CursorError("cursor signature mismatch")
    try:
        return json.loads(payload_bytes)
    except json.JSONDecodeError:
        raise CursorError("invalid cursor payload")
