"""Shared, sanitized mutation evidence for every Gateway-owned GitHub transport.

The active evidence list is scoped to one executor invocation. REST and GraphQL
mutations from both the core executor and the Bootstrap App adapter append to
the same list; GraphQL queries and ordinary reads are deliberately excluded.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import time
from typing import Any, Iterator

_ACTIVE_EVIDENCE: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "gateway_mutation_evidence", default=None
)
_MAX_EVIDENCE = 64


@contextmanager
def mutation_evidence_scope(evidence: list[dict[str, Any]]) -> Iterator[None]:
    """Bind all nested transport adapters to the current request evidence list."""
    token = _ACTIVE_EVIDENCE.set(evidence)
    try:
        yield
    finally:
        _ACTIVE_EVIDENCE.reset(token)


def _is_mutation(method: str, endpoint: str, payload: Any) -> bool:
    method = method.upper()
    if method in {"GET", "HEAD", "OPTIONS"}:
        return False
    if endpoint.rstrip("/").endswith("/graphql") or endpoint.rstrip("/") == "graphql":
        query = payload.get("query") if isinstance(payload, dict) else None
        return isinstance(query, str) and query.lstrip().lower().startswith("mutation")
    return True


def begin_mutation(method: str, endpoint: str, payload: Any) -> dict[str, Any] | None:
    """Append a bounded prepared record without retaining request payloads."""
    evidence = _ACTIVE_EVIDENCE.get()
    if evidence is None or not _is_mutation(method, endpoint, payload):
        return None
    if len(evidence) >= _MAX_EVIDENCE:
        last = evidence[-1] if evidence else None
        if isinstance(last, dict):
            last["additional_mutations_omitted"] = int(last.get("additional_mutations_omitted", 0)) + 1
        return None
    try:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8") if payload is not None else b""
    except (TypeError, ValueError):
        encoded = b"<unserializable-payload>"
    entry = {
        "sequence": len(evidence) + 1,
        "client": "bootstrap_app",
        "method": method.upper(),
        "path": str(endpoint)[:500],
        "request_sha256": hashlib.sha256(encoded).hexdigest(),
        "outcome": "in_flight",
        "accepted": None,
        "http_status": None,
        "response_sha256": "",
        "elapsed_ms": None,
        "retry_safe": False,
        "error_type": "",
        "readbacks": [],
    }
    evidence.append(entry)
    return entry


def finish_mutation(
    entry: dict[str, Any] | None,
    *,
    status: int | None,
    response: bytes | None,
    elapsed_ms: int,
    error: BaseException | None = None,
    response_unreadable: bool = False,
) -> None:
    """Classify a completed transport without guessing whether ambiguous writes landed."""
    if entry is None:
        return
    entry["http_status"] = status
    entry["elapsed_ms"] = max(0, int(elapsed_ms))
    entry["response_sha256"] = hashlib.sha256(response or b"").hexdigest()
    if response_unreadable and isinstance(status, int) and 200 <= status < 300:
        entry["outcome"] = "accepted_unreadable"
        entry["accepted"] = True
        entry["error_type"] = type(error).__name__ if error else "InvalidResponse"
    elif error is None and isinstance(status, int) and 200 <= status < 300:
        entry["outcome"] = "accepted"
        entry["accepted"] = True
    elif isinstance(status, int) and 400 <= status < 500:
        entry["outcome"] = "rejected"
        entry["accepted"] = False
        entry["error_type"] = type(error).__name__ if error else "HTTPError"
    elif isinstance(status, int):
        entry["outcome"] = "unconfirmed_upstream_error"
        entry["accepted"] = None
        entry["error_type"] = type(error).__name__ if error else "HTTPError"
    else:
        entry["outcome"] = "unconfirmed_transport_error"
        entry["accepted"] = None
        entry["error_type"] = type(error).__name__ if error else "TransportError"

def annotate_graphql_errors(error_count: int, error_codes: list[str] | None = None) -> None:
    """Mark a GraphQL mutation response with errors as unconfirmed, never as success."""
    evidence = _ACTIVE_EVIDENCE.get()
    if not evidence:
        return
    for entry in reversed(evidence):
        if entry.get("client") == "bootstrap_app" and entry.get("path") == "graphql" and entry.get("outcome") == "accepted":
            entry["outcome"] = "unconfirmed_graphql_errors"
            entry["accepted"] = None
            entry["error_count"] = max(0, min(int(error_count), 100))
            safe_codes = [str(code)[:80] for code in (error_codes or []) if isinstance(code, str)]
            if safe_codes:
                entry["error_codes"] = safe_codes[:10]
            return
