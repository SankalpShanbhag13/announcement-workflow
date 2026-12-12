"""Secret detection and redaction.

Used in two places:
  * validation  - an approved note that contains something that looks like a
                  secret is rejected rather than published.
  * logging     - every log record is passed through `redact` before it is
                  written, so secrets never reach the log files.
"""
from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

# (pattern, replacement). Order matters: specific patterns first.
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\b(?:sk|pk|ghp|gho|xox[abp])[-_][A-Za-z0-9_\-]{12,}"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{8,}"), "Bearer [REDACTED]"),
    (
        re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\b(\s*[:=]\s*)\S+"),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=])"), "[REDACTED_BLOB]"),
]

# Dictionary keys whose values are always redacted, whatever they contain.
_SENSITIVE_KEYS = re.compile(
    r"(?i)(password|passwd|secret|token|api[_-]?key|authorization|credential|private[_-]?key)"
)


def contains_secret(text: str) -> bool:
    """True if `text` looks like it holds a credential."""
    return any(p.search(text) for p, _ in _PATTERNS)


def redact_text(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def redact(obj: Any) -> Any:
    """Recursively redact secrets from strings, lists and dicts."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if isinstance(key, str) and _SENSITIVE_KEYS.search(key):
                out[key] = REDACTED
            else:
                out[key] = redact(value)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj
