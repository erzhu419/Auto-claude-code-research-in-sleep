"""Identify terminal Codex account exhaustion, separate from request throttling."""
from __future__ import annotations

import math
import re

_CODES = {"usagelimitexceeded", "usagelimitreached", "usage_limit_reached", "usage_limit_exceeded"}
_LIMIT = re.compile(
    r"^(?:error:\s*)?(?:you(?:['’]ve| have) hit your usage limit\b|"
    r"(?:your |codex )?usage limit (?:reached|exceeded)\b|usage_limit_(?:reached|exceeded)\b)",
    re.IGNORECASE,
)
_MODEL_UNSUPPORTED = re.compile(
    r"(?:model\s+is\s+not\s+supported\b|"
    r"is\s+not\s+supported\s+when\s+using\s+codex\b|"
    r"model_not_found\b|"
    r"does\s+not\s+have\s+access\s+to\s+(?:the\s+)?model\b|"
    r"not\s+available\s+on\s+your\s+(?:current\s+)?(?:plan|account)\b)",
    re.IGNORECASE,
)


def is_quota_exhausted(error: object) -> bool:
    """Call only for error fields and CLI diagnostics, never transcript content."""
    if isinstance(error, str):
        return error.strip().lower() in _CODES or bool(_LIMIT.match(error.strip()))
    if not isinstance(error, dict) or error.get("willRetry") is True:
        return False
    info = error.get("codexErrorInfo", error.get("codex_error_info"))
    if info is not None:
        if isinstance(info, dict):
            return any(str(k).lower() in _CODES for k in info)
        return str(info).lower() in _CODES
    for key in ("code", "type"):
        if str(error.get(key)).lower() in _CODES:
            return True
    return any(is_quota_exhausted(error.get(k)) for k in ("data", "error", "message"))


def is_model_unsupported(error: object) -> bool:
    """Identify account/plan model-ineligibility errors (e.g. free plan rejecting gpt-6.3-astra)."""
    if isinstance(error, str):
        return bool(_MODEL_UNSUPPORTED.search(error.strip()))
    if not isinstance(error, dict) or error.get("willRetry") is True:
        return False
    for key in ("message", "error", "data", "code", "type"):
        if is_model_unsupported(error.get(key)):
            return True
    return False


def reset_at(error: object) -> float | None:
    """Read a server-supplied Unix timestamp. Localized dates are ambiguous."""
    if not isinstance(error, dict):
        return None
    for key in ("resetsAt", "resets_at", "reset_at", "resetAt"):
        value = error.get(key)
        if type(value) in (int, float) and 0 < value < 10**14 and math.isfinite(value):
            return value / 1000 if value > 10**11 else float(value)
    for key in ("data", "error", "codexErrorInfo", "usageLimitExceeded"):
        value = reset_at(error.get(key))
        if value:
            return value
    return None
