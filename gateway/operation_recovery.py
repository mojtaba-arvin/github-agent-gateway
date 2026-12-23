"""Deterministic, fail-closed recovery for multi-step Gateway operations.

Checkpoint records contain only immutable request identity, stable step IDs,
state transitions, and evidence digests. They never authorize replay of a step
whose prior execution may have reached the target.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 1
MAX_JOURNAL_BYTES = 2 * 1024 * 1024
MAX_JOURNAL_RECORDS = 10_000
IDENTITY_FIELDS = ("request_id", "request_digest", "repository", "operation")
STEP_EVENTS = {"step_started", "step_verified", "step_rejected", "step_ambiguous"}
STEP_KEY_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class RecoveryJournalError(ValueError):
    """Raised when checkpoint evidence cannot safely be interpreted."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def normalize_identity(identity: dict[str, Any]) -> dict[str, str]:
    if not isinstance(identity, dict):
        raise RecoveryJournalError("operation identity must be an object")
    normalized: dict[str, str] = {}
    for field in IDENTITY_FIELDS:
        value = identity.get(field)
        if not isinstance(value, str) or not value.strip():
            raise RecoveryJournalError(f"operation identity field {field} is required")
        normalized[field] = value.strip()[:256]
    if not SHA256_RE.fullmatch(normalized["request_digest"]):
        raise RecoveryJournalError("request_digest must be a lowercase SHA-256 digest")
    return normalized


def build_step_plan(identity: dict[str, Any], steps: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Build a stable plan; dependencies must exist and form an acyclic graph."""
    operation = normalize_identity(identity)
    if not isinstance(steps, (list, tuple)):
        raise RecoveryJournalError("steps must be a list")
    plan_steps: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    identity_bytes = _canonical(operation)
    for raw in steps:
        if not isinstance(raw, dict):
            raise RecoveryJournalError("each step must be an object")
        key = raw.get("key")
        if not isinstance(key, str) or not STEP_KEY_RE.fullmatch(key):
            raise RecoveryJournalError("step key is invalid")
        if key in by_key:
            raise RecoveryJournalError(f"duplicate step key: {key}")
        dependencies = raw.get("depends_on", [])
        if not isinstance(dependencies, list) or any(not isinstance(item, str) for item in dependencies):
            raise RecoveryJournalError(f"dependencies for {key} must be a list of step keys")
        if len(set(dependencies)) != len(dependencies) or key in dependencies:
            raise RecoveryJournalError(f"dependencies for {key} contain duplicates or self-reference")
        replay_policy = raw.get("replay_policy", "never")
        if replay_policy not in {"never", "idempotent"}:
            raise RecoveryJournalError(f"unsupported replay policy for {key}")
        step_id = hashlib.sha256(identity_bytes + b"\n" + key.encode("utf-8")).hexdigest()
        step = {
            "key": key,
            "step_id": step_id,
            "depends_on": list(dependencies),
            "replay_policy": replay_policy,
        }
        by_key[key] = step
        plan_steps.append(step)
    keys = set(by_key)
    seen: set[str] = set()
    for step in plan_steps:
        missing = set(step["depends_on"]) - keys
        if missing:
            raise RecoveryJournalError(f"unknown dependencies for {step['key']}: {sorted(missing)}")
        if not set(step["depends_on"]) <= seen:
            raise RecoveryJournalError(
                f"steps must be declared after their dependencies: {step['key']}"
            )
        seen.add(step["key"])
    plan_body = {"schema_version": SCHEMA_VERSION, "identity": operation, "steps": plan_steps}
    plan_body["plan_sha256"] = hashlib.sha256(_canonical(plan_body)).hexdigest()
    return plan_body


def checkpoint_record(
    plan: dict[str, Any],
    step_key: str,
    event: str,
    *,
    evidence_sha256: str = "",
) -> dict[str, Any]:
    if event not in STEP_EVENTS:
        raise RecoveryJournalError(f"unsupported checkpoint event: {event}")
    step = next((item for item in plan.get("steps", []) if item.get("key") == step_key), None)
    if step is None:
        raise RecoveryJournalError(f"unknown step key: {step_key}")
    if event == "step_verified" and not evidence_sha256:
        raise RecoveryJournalError("verified checkpoints require semantic read-back evidence")
    if evidence_sha256 and not SHA256_RE.fullmatch(evidence_sha256):
        raise RecoveryJournalError("evidence_sha256 must be a lowercase SHA-256 digest")
    return {
        "schema_version": SCHEMA_VERSION,
        "event": event,
        "identity": plan["identity"],
        "plan_sha256": plan["plan_sha256"],
        "step_key": step_key,
        "step_id": step["step_id"],
        "evidence_sha256": evidence_sha256,
    }


def append_checkpoint(path: str | os.PathLike[str], record: dict[str, Any]) -> None:
    """Append one sanitized checkpoint and fsync before returning."""
    encoded = _canonical(record) + b"\n"
    if len(encoded) > 4096:
        raise RecoveryJournalError("checkpoint record exceeds the size limit")
    descriptor = os.open(os.fspath(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        written = os.write(descriptor, encoded)
        if written != len(encoded):
            raise OSError("short checkpoint write")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def load_checkpoints(
    path: str | os.PathLike[str],
    plan: dict[str, Any],
) -> list[dict[str, Any]]:
    journal_path = Path(path)
    if not journal_path.exists():
        return []
    size = journal_path.stat().st_size
    if size > MAX_JOURNAL_BYTES:
        raise RecoveryJournalError("checkpoint journal exceeds the size limit")
    raw_lines = journal_path.read_bytes().splitlines()
    if len(raw_lines) > MAX_JOURNAL_RECORDS:
        raise RecoveryJournalError("checkpoint journal exceeds the record limit")
    expected = plan["identity"]
    by_key = {step["key"]: step for step in plan["steps"]}
    records: list[dict[str, Any]] = []
    for line_number, raw in enumerate(raw_lines, start=1):
        if not raw:
            continue
        try:
            record = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise RecoveryJournalError(f"invalid checkpoint at line {line_number}") from error
        if not isinstance(record, dict) or record.get("schema_version") != SCHEMA_VERSION:
            raise RecoveryJournalError(f"unsupported checkpoint at line {line_number}")
        if set(record) != {"schema_version", "event", "identity", "plan_sha256", "step_key", "step_id", "evidence_sha256"}:
            raise RecoveryJournalError(f"checkpoint contains unsupported fields at line {line_number}")
        if record.get("identity") != expected or record.get("plan_sha256") != plan["plan_sha256"]:
            raise RecoveryJournalError(f"checkpoint identity or plan mismatch at line {line_number}")
        key = record.get("step_key")
        step = by_key.get(key)
        if step is None or record.get("step_id") != step["step_id"]:
            raise RecoveryJournalError(f"checkpoint step identity mismatch at line {line_number}")
        if record.get("event") not in STEP_EVENTS:
            raise RecoveryJournalError(f"invalid checkpoint event at line {line_number}")
        evidence = record.get("evidence_sha256", "")
        if evidence and not SHA256_RE.fullmatch(evidence):
            raise RecoveryJournalError(f"invalid evidence digest at line {line_number}")
        if record["event"] == "step_verified" and not evidence:
            raise RecoveryJournalError(f"verified checkpoint lacks semantic evidence at line {line_number}")
        records.append(record)
    return records


def recovery_decisions(
    plan: dict[str, Any],
    records: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Return read-only next actions; ambiguous/started steps are never replayed."""
    by_key = {step["key"]: step for step in plan["steps"]}
    latest: dict[str, str] = {}
    allowed_transitions = {
        "": {"step_started"},
        "step_started": {"step_started", "step_verified", "step_rejected", "step_ambiguous"},
        "step_ambiguous": {"step_ambiguous", "step_verified"},
        "step_verified": {"step_verified"},
        "step_rejected": {"step_rejected"},
    }
    for record in records:
        if record.get("identity") != plan["identity"] or record.get("plan_sha256") != plan["plan_sha256"]:
            raise RecoveryJournalError("checkpoint identity or plan mismatch")
        key = record.get("step_key")
        step = by_key.get(key)
        event = record.get("event")
        if (
            step is None
            or record.get("step_id") != step["step_id"]
            or event not in STEP_EVENTS
            or set(record) != {"schema_version", "event", "identity", "plan_sha256", "step_key", "step_id", "evidence_sha256"}
        ):
            raise RecoveryJournalError("checkpoint does not match the operation plan")
        evidence = record.get("evidence_sha256", "")
        if evidence and (not isinstance(evidence, str) or not SHA256_RE.fullmatch(evidence)):
            raise RecoveryJournalError("checkpoint evidence digest is invalid")
        if event == "step_verified" and not evidence:
            raise RecoveryJournalError("verified checkpoint lacks semantic read-back evidence")
        previous = latest.get(key, "")
        if event not in allowed_transitions[previous]:
            raise RecoveryJournalError(f"invalid checkpoint transition for {key}: {previous} -> {event}")
        latest[key] = event
    decisions: list[dict[str, str]] = []
    verified: set[str] = set()
    blocked = False
    for step in plan["steps"]:
        key = step["key"]
        state = latest.get(key, "")
        dependencies_ready = set(step["depends_on"]) <= verified
        if state == "step_verified":
            if not dependencies_ready:
                raise RecoveryJournalError(f"verified step {key} has an unverified dependency")
            action = "already_verified"
            verified.add(key)
        elif state in {"step_started", "step_ambiguous"}:
            action = "verify_before_continue"
            blocked = True
        elif state == "step_rejected":
            action = "stop_owner_reconciliation"
            blocked = True
        elif blocked or not dependencies_ready:
            action = "blocked_dependency"
        else:
            action = "execute"
        decisions.append({"step_key": key, "step_id": step["step_id"], "action": action})
        if action != "already_verified":
            blocked = blocked or action in {"verify_before_continue", "stop_owner_reconciliation"}
    return {
        "schema_version": SCHEMA_VERSION,
        "plan_sha256": plan["plan_sha256"],
        "decisions": decisions,
        "all_verified": len(verified) == len(plan["steps"]),
        "automatic_replay_authorized": False,
    }
