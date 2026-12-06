"""Small deterministic redaction helpers for audit output."""
from __future__ import annotations
import re

PATTERNS = [
    (re.compile(r"(?i)(authorization\\s*[:=]\\s*bearer\\s+)[^\\s,;]+"), r"\\1[REDACTED]"),
    (re.compile(r"(?i)(gh[pousr]_[A-Za-z0-9_]{20,})"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"(?i)(-----BEGIN [A-Z ]*PRIVATE KEY-----).*?(-----END [A-Z ]*PRIVATE KEY-----)", re.S), r"\\1[REDACTED]\\2"),
]

def redact(value: str) -> str:
    result = value
    for pattern, replacement in PATTERNS:
        result = pattern.sub(replacement, result)
    return result
