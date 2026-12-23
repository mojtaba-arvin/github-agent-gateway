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
import os
import time
from typing import Any, Iterator

_ACTIVE_EVIDENCE: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "gateway_mutation_evidence", default=None
)
_ACTIVE_CLIENT_FAMILY: ContextVar[str] = ContextVar("gateway_mutation_client_family", default="core_executor")
_ACTIVE_JOURNAL_PATH: ContextVar[str | None] = ContextVar("gateway_mutation_journal_path", default=None)
_ACTIVE_JOURNAL_CONTEXT: ContextVar[dict[str, str]] = ContextVar("gateway_mutation_journal_context", default={})
_MAX_EVIDENCE = 64


@contextmanager
def mutation_evidence_scope(
    evidence: list[dict[str, Any]], *, client_family: str = "core_executor"
) -> Iterator[None]:
    """Bind transport adapters to one request's evidence and append-only journal."""
    evidence_token = _ACTIVE_EVIDENCE.set(evidence)
    client_token = _ACTIVE_CLIENT_FAMILY.set(client_family)
    journal_path = os.environ.get("GATEWAY_EXECUTION_JOURNAL_PATH") or None
    journal_token = _ACTIVE_JOURNAL_PATH.set(journal_path)
    journal_context = {
        key: os.environ.get(env_name, "")[:limit]
        for key, env_name, limit in (
            ("request_id", "GATEWAY_REQUEST_ID", 128),
            ("request_digest", "GATEWAY_REQUEST_DIGEST", 64),
            ("repository", "GATEWAY_TARGET_REPOSITORY", 256),
            ("operation", "GATEWAY_OPERATION", 128),
            ("idempotency_key", "GATEWAY_IDEMPOTENCY_KEY", 256),
            ("source_issue_number", "GATEWAY_SOURCE_ISSUE_NUMBER", 32),
            ("run_id", "GATEWAY_CURRENT_RUN_ID", 32),
        )
    }
    context_token = _ACTIVE_JOURNAL_CONTEXT.set(journal_context)
    try:
        yield
    finally:
        _ACTIVE_JOURNAL_CONTEXT.reset(context_token)
        _ACTIVE_JOURNAL_PATH.reset(journal_token)
        _ACTIVE_CLIENT_FAMILY.reset(client_token)
        _ACTIVE_EVIDENCE.reset(evidence_token)


def _persist_journal_event(event: str, entry: dict[str, Any]) -> None:
    """Append a sanitized mutation snapshot; journal I/O must never change API semantics."""
    path = _ACTIVE_JOURNAL_PATH.get()
    if not path:
        return
    context = _ACTIVE_JOURNAL_CONTEXT.get()
    request_id = context.get("request_id", "")
    sequence = entry.get("sequence", 0)
    request_hash = str(entry.get("request_sha256") or "")[:12]
    record = {
        "schema_version": 1,
        "event": event,
        "timestamp_ns": time.time_ns(),
        "step_id": f"{request_id}:{sequence}:{request_hash}",
        **context,
        "mutation": entry,
    }
    try:
        encoded = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        with open(path, "a", encoding="utf-8") as journal:
            journal.write(encoded + "\\n")
            journal.flush()
    except (OSError, TypeError, ValueError) as error:
        # The in-memory evidence remains authoritative for this invocation. Do not
        # turn a successfully accepted GitHub mutation into an executor failure.
        entry["journal_persist_error"] = type(error).__name__


def _is_mutation(method: str, endpoint: str, payload: Any) -> bool:
    method = method.upper()
    if method in {"GET", "HEAD", "OPTIONS"}:
        return False
    if endpoint.rstrip("/").endswith("/graphql") or endpoint.rstrip("/") == "graphql":
        query = payload.get("query") if isinstance(payload, dict) else None
        return isinstance(query, str) and query.lstrip().lower().startswith("mutation")
    return True


def begin_mutation(method: str, endpoint: str, payload: Any, *, client_family: str | None = None) -> dict[str, Any] | None:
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
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8") if payload is not None else b""
    except (TypeError, ValueError):
        encoded = b"<unserializable-payload>"
    entry = {
        "sequence": len(evidence) + 1,
        "client": client_family or _ACTIVE_CLIENT_FAMILY.get(),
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
    _persist_journal_event("mutation_started", entry)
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
    _persist_journal_event("mutation_finished", entry)


def annotate_graphql_errors(error_count: int, error_codes: list[str] | None = None) -> None:
    """Mark a GraphQL mutation response with errors as unconfirmed, never as success."""
    evidence = _ACTIVE_EVIDENCE.get()
    if not evidence:
        return
    for entry in reversed(evidence):
        if entry.get("path") == "graphql" and entry.get("outcome") == "accepted":
            entry["outcome"] = "unconfirmed_graphql_errors"
            entry["accepted"] = None
            entry["error_count"] = max(0, min(int(error_count), 100))
            safe_codes = [str(code)[:80] for code in (error_codes or []) if isinstance(code, str)]
            if safe_codes:
                entry["error_codes"] = safe_codes[:10]
            _persist_journal_event("graphql_errors", entry)
            return


def record_readback(
    method: str,
    endpoint: str,
    *,
    status: int | None,
    response: bytes | None = None,
    error: BaseException | None = None,
    related_to: str | None = None,
) -> None:
    """Attach a sanitized read-after-write observation to the latest matching mutation."""
    evidence = _ACTIVE_EVIDENCE.get()
    if not evidence or method.upper() not in {"GET", "HEAD", "POST"}:
        return
    endpoint = str(endpoint)[:500]
    entry = next((item for item in reversed(evidence)
                  if item.get("outcome") in {"accepted", "accepted_unreadable", "unconfirmed_graphql_errors",
                                             "unconfirmed_transport_error", "unconfirmed_upstream_error"}
                  and (item.get("path") == endpoint or (related_to is not None and item.get("path") == related_to))), None)
    if entry is None:
        return
    observation = "not_found" if status == 404 else ("error" if error is not None else "found")
    entry.setdefault("readbacks", []).append({
        "method": method.upper(),
        "path": endpoint,
        "http_status": status,
        "response_sha256": hashlib.sha256(response or b"").hexdigest(),
        "observation": observation,
        "error_type": type(error).__name__ if error is not None else "",
    })
    _persist_journal_event("readback_recorded", entry)


def mutation_evidence_summary(evidence: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a compact durable summary without exposing request or response content."""
    encoded = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    outcomes: dict[str, int] = {}
    for item in evidence:
        if isinstance(item, dict):
            outcome = str(item.get("outcome", "unknown"))
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
    return {
        "mutation_count": len(evidence),
        "mutation_evidence_sha256": hashlib.sha256(encoded).hexdigest(),
        "mutation_outcomes": outcomes,
    }
