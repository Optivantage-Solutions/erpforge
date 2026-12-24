# SPDX-License-Identifier: Apache-2.0
"""Deterministic salted pseudonymization helpers for staging neutralization."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any


def generate_run_salt(nbytes: int = 16) -> str:
    """Return an ephemeral hex salt for one neutralize run."""
    return secrets.token_hex(nbytes)


def _digest(salt: str, value: str, *, length: int = 16) -> str:
    material = value if value is not None else ""
    digest = hmac.new(
        salt.encode("utf-8"),
        material.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest[:length]


def tokenize(value: Any, salt: str, *, prefix: str = "STAGING") -> str:
    """Stable opaque token for names / free-text within a neutralize run."""
    digest = _digest(salt, str(value or ""), length=12)
    return f"{prefix}-{digest}"


def hash_email(value: Any, salt: str) -> str:
    """Stable invalid staging email that never routes to a real mailbox."""
    digest = _digest(salt, str(value or "").lower(), length=16)
    return f"staging-{digest}@example.invalid"


def hash_phone(value: Any, salt: str) -> str:
    """Stable fake NANP-looking phone derived from the run salt."""
    digest = _digest(salt, str(value or ""), length=10)
    # Keep digits only for a predictable 10-digit staging number.
    digits = "".join(ch for ch in digest if ch.isdigit())
    while len(digits) < 10:
        digits += _digest(salt, digits, length=10)
        digits = "".join(ch for ch in digits if ch.isdigit())
    return f"+1555{digits[:7]}"


def hash_login(value: Any, salt: str) -> str:
    """Stable non-admin login replacement."""
    digest = _digest(salt, str(value or "").lower(), length=12)
    return f"staging.user.{digest}"


def hash_vat(value: Any, salt: str) -> str:
    """Stable VAT / SSN-like identifier replacement."""
    digest = _digest(salt, str(value or ""), length=9)
    return f"XX-{digest.upper()}"


def staging_password_hash() -> str:
    """
    Fixed bcrypt-compatible placeholder accepted as a non-production password.

    Community auth will treat this as an invalid/resettable hash for interactive
    login; staging operators should reset via admin tooling. The important
    property is that production password hashes never survive neutralization.
    """
    # pbkdf2-sha512 style placeholder (not a real production secret).
    return (
        "$pbkdf2-sha512$25000$"
        "c3RhZ2luZy1zYWx0$"
        "c3RhZ2luZy1wYXNzd29yZC1oYXNoLXBsYWNlaG9sZGVy"
    )


def placeholder_blob(salt: str, key: str) -> bytes:
    """Tiny deterministic non-PHI placeholder binary for scrubbed attachments."""
    digest = _digest(salt, key, length=32)
    # Minimal valid-ish PNG header + salt digest so content is never empty PHI.
    header = b"\x89PNG\r\n\x1a\nOPTIVANTAGE-STAGING-PLACEHOLDER\n"
    return header + digest.encode("ascii")
