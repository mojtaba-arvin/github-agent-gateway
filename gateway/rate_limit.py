"""Safe GitHub REST rate-limit classification and retry scheduling."""
from __future__ import annotations
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

HEADER_NAMES = ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-used", "x-ratelimit-reset", "x-ratelimit-resource", "retry-after")
_NUMERIC = {"x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-used", "x-ratelimit-reset"}

def safe_rate_limit_headers(headers: Any) -> dict[str, str]:
    normalized = {str(k).lower(): str(v).strip() for k, v in (headers or {}).items()}
    result: dict[str, str] = {}
    for key in HEADER_NAMES:
        value = normalized.get(key)
        if not value or len(value) > 80 or any(ord(char) < 32 for char in value):
            continue
        if key in _NUMERIC and not value.isdigit():
            continue
        if key == "x-ratelimit-resource" and not value.replace("_", "").isalnum():
            continue
        if key == "retry-after" and not (value.isdigit() or value.replace(".", "", 1).isdigit()):
            try:
                parsedate_to_datetime(value)
            except (TypeError, ValueError, OverflowError):
                continue
        result[key] = value
    return result

def is_rate_limit_response(status: int, headers: Any = None, message: str = "") -> bool:
    values = safe_rate_limit_headers(headers)
    lowered = str(message).lower()
    return status == 429 or (status == 403 and (
        values.get("x-ratelimit-remaining") == "0" or "secondary rate limit" in lowered
        or "rate limit" in lowered or "abuse detection" in lowered or bool(values.get("retry-after"))
    ))

def is_secondary_rate_limit_response(status: int, headers: Any = None, message: str = "") -> bool:
    """Identify explicit GitHub secondary/abuse limits without relabeling primary exhaustion."""
    if status == 429:
        return True
    if status != 403:
        return False
    lowered = str(message or "").casefold()
    return "secondary rate limit" in lowered or "abuse detection" in lowered


def retry_at_epoch(headers: Any = None, *, now_epoch: int | None = None, attempt: int = 1) -> int:
    values = safe_rate_limit_headers(headers)
    now = int(datetime.now(timezone.utc).timestamp()) if now_epoch is None else int(now_epoch)
    retry_after = values.get("retry-after")
    if retry_after:
        if retry_after.isdigit() or retry_after.replace(".", "", 1).isdigit():
            return now + max(1, int(float(retry_after)))
        try:
            target = parsedate_to_datetime(retry_after)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            return max(now + 1, int(target.timestamp()))
        except (TypeError, ValueError, OverflowError):
            pass
    if values.get("x-ratelimit-remaining") == "0" and values.get("x-ratelimit-reset"):
        return max(now + 1, int(values["x-ratelimit-reset"]))
    exponent = min(max(int(attempt) - 1, 0), 6)
    return now + min(60 * (2 ** exponent), 3600)

def retry_at_iso(headers: Any = None, *, now_epoch: int | None = None, attempt: int = 1) -> str:
    return datetime.fromtimestamp(retry_at_epoch(headers, now_epoch=now_epoch, attempt=attempt), timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def safe_github_diagnostic_headers(headers: Any) -> dict[str, str]:
    """Return bounded provider hints that help diagnose API authorization failures."""
    import re

    result = safe_rate_limit_headers(headers)
    normalized = {str(key).lower(): str(value).strip() for key, value in (headers or {}).items()}

    accepted = normalized.get("x-accepted-github-permissions", "")
    if (
        accepted
        and len(accepted) <= 256
        and re.fullmatch(r"[a-z_]+=(?:read|write)(?:,\s*[a-z_]+=(?:read|write))*", accepted)
    ):
        result["x-accepted-github-permissions"] = accepted

    request_id = normalized.get("x-github-request-id", "")
    if request_id and len(request_id) <= 64 and re.fullmatch(r"[A-Za-z0-9-]+", request_id):
        result["x-github-request-id"] = request_id

    return result
