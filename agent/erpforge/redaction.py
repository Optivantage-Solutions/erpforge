# SPDX-License-Identifier: Apache-2.0
"""PII / PHI / secret redaction for production log streams."""

from __future__ import annotations

import re
from collections.abc import Iterable

# Replacement tokens kept short for log readability.
REDACTED = "[REDACTED]"

_EMAIL = re.compile(
    r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b",
)
_PHONE = re.compile(
    r"(?<!\d)(?:\+?1[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)\d{3}[-.\s]?\d{4}(?!\d)",
)
_SSN = re.compile(
    r"\b(?!000|666|9\d{2})\d{3}[- ]?(?!00)\d{2}[- ]?(?!0000)\d{4}\b",
)
_AWS_ACCESS_KEY = re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")
_JWT = re.compile(
    r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b",
)
_BEARER = re.compile(
    r"(?i)\b(authorization)\s*[:=]\s*(?:bearer\s+)?['\"]?([^\s'\"]+)"
    r"|\b(bearer|token|api[_-]?key)\s*[:=]\s*['\"]?([^\s'\"]+)",
)
_PASSWORD = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|db_password|master_password)\s*[:=]\s*['\"]?([^\s'\"]+)",
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----[\s\S]*?"
    r"-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
)
_CREDIT_CARD = re.compile(
    r"\b(?:4\d{3}|5[1-5]\d{2}|3[47]\d{2}|6(?:011|5\d{2}))[- ]?\d{4}[- ]?\d{4}[- ]?\d{4}\b",
)
_MRN = re.compile(
    r"(?i)\b(?:mrn|medical[_-]?record[_-]?number)\s*[:=#]?\s*[A-Za-z0-9\-]{4,}\b",
)


def redact_line(text: str) -> str:
    """Redact secrets, tokens, emails, phones, and common PHI patterns."""
    if not text:
        return text
    out = text
    out = _PRIVATE_KEY.sub(REDACTED, out)
    out = _JWT.sub(REDACTED, out)
    out = _AWS_ACCESS_KEY.sub(REDACTED, out)

    def _bearer_sub(m: re.Match[str]) -> str:
        label = m.group(1) or m.group(3) or "token"
        return f"{label}={REDACTED}"

    out = _BEARER.sub(_bearer_sub, out)
    out = _PASSWORD.sub(lambda m: f"{m.group(1)}={REDACTED}", out)
    out = _CREDIT_CARD.sub(REDACTED, out)
    out = _SSN.sub(REDACTED, out)
    out = _EMAIL.sub(REDACTED, out)
    out = _PHONE.sub(REDACTED, out)
    out = _MRN.sub(REDACTED, out)
    return out


def redact_text(text: str) -> str:
    """Redact a multi-line blob line-by-line (preserves newlines)."""
    if not text:
        return text
    # Private keys may span lines — apply whole-text patterns first.
    out = _PRIVATE_KEY.sub(REDACTED, text)
    return "\n".join(redact_line(line) for line in out.splitlines())


def redact_stream(lines: Iterable[str]) -> list[str]:
    """Redact an iterable of log lines."""
    return [redact_line(line.rstrip("\n")) for line in lines]
