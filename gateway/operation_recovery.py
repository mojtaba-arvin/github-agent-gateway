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


def build_recovery_from_mutation_journal(
    identity: dict[str, Any],
    journal_records: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Translate a sanitized mutation artifact into read-only restart decisions.

    An HTTP 2xx or a generic resource read-back is not a semantic postcondition.
    Such steps remain started and therefore require operation-specific verification.
    """
    operation = normalize_identity(identity)
    grouped: dict[int, dict[str, Any]] = {}
    allowed_events = {"mutation_started", "mutation_finished", "readback_recorded", "graphql_errors", "semantic_verified"}
    for record in journal_records:
        if not isinstance(record, dict) or record.get("schema_version") != SCHEMA_VERSION:
            raise RecoveryJournalError("unsupported mutation journal record")
        record_identity = {field: record.get(field) for field in IDENTITY_FIELDS}
        if record_identity != operation:
            raise RecoveryJournalError("mutation journal identity does not match the request")
        event = record.get("event")
        mutation = record.get("mutation")
        if event not in allowed_events or not isinstance(mutation, dict):
            raise RecoveryJournalError("mutation journal event is invalid")
        sequence = mutation.get("sequence")
        request_hash = mutation.get("request_sha256")
        method = mutation.get("method")
        path = mutation.get("path")
        if type(sequence) is not int or sequence < 1 or sequence > 64:
            raise RecoveryJournalError("mutation journal sequence is invalid")
        if not isinstance(request_hash, str) or not SHA256_RE.fullmatch(request_hash):
            raise RecoveryJournalError("mutation journal request digest is invalid")
        if not isinstance(method, str) or not method or not isinstance(path, str) or not path:
            raise RecoveryJournalError("mutation journal method or path is missing")
        item = grouped.setdefault(sequence, {
            "request_sha256": request_hash,
            "method": method,
            "path": path,
            "events": [],
        })
        if (item["request_sha256"], item["method"], item["path"]) != (request_hash, method, path):
            raise RecoveryJournalError("mutation identity changed within one sequence")
        if mutation.get("journal_persist_error") or mutation.get("additional_mutations_omitted"):
            raise RecoveryJournalError("mutation journal reports lost or unpersisted evidence")
        item["events"].append((event, mutation))
    if not grouped:
        raise RecoveryJournalError("mutation journal has no authoritative mutation evidence")
    sequences = sorted(grouped)
    if sequences != list(range(1, len(sequences) + 1)):
        raise RecoveryJournalError("mutation journal sequence has a gap")
    steps: list[dict[str, Any]] = []
    keys: dict[int, str] = {}
    previous_key: str | None = None
    for sequence in sequences:
        digest = grouped[sequence]["request_sha256"]
        key = f"mutation-{sequence:02d}-{digest[:12]}"
        keys[sequence] = key
        steps.append({
            "key": key,
            "depends_on": [previous_key] if previous_key else [],
            "replay_policy": "never",
        })
        previous_key = key
    plan = build_step_plan(operation, steps)
    checkpoints: list[dict[str, Any]] = []
    for sequence in sequences:
        item = grouped[sequence]
        events = item["events"]
        if not events or events[0][0] != "mutation_started":
            raise RecoveryJournalError(f"mutation {sequence} has no start checkpoint")
        if sum(event == "mutation_started" for event, _ in events) != 1:
            raise RecoveryJournalError(f"mutation {sequence} has duplicate start checkpoints")
        key = keys[sequence]
        checkpoints.append(checkpoint_record(plan, key, "step_started"))
        terminal_state = ""
        finished = False
        semantic_digest = ""
        semantic_seen = False
        for event, mutation in events[1:]:
            if event == "mutation_started":
                raise RecoveryJournalError(f"mutation {sequence} restarted within one journal")
            if event == "mutation_finished":
                if finished:
                    raise RecoveryJournalError(f"mutation {sequence} has duplicate finish records")
                finished = True
                outcome = mutation.get("outcome")
                if outcome in {"rejected", "rejected_before_send"}:
                    terminal_state = "step_rejected"
                elif outcome in {
                    "unconfirmed_upstream_error",
                    "unconfirmed_transport_error",
                    "unconfirmed_graphql_errors",
                }:
                    terminal_state = "step_ambiguous"
                elif outcome not in {"accepted", "accepted_unreadable"}:
                    raise RecoveryJournalError(f"mutation {sequence} has an unknown outcome")
            elif event == "graphql_errors":
                if not finished or terminal_state == "step_rejected":
                    raise RecoveryJournalError(f"mutation {sequence} has out-of-order GraphQL error evidence")
                terminal_state = "step_ambiguous"
            elif event == "readback_recorded":
                if not finished or terminal_state == "step_rejected":
                    raise RecoveryJournalError(f"mutation {sequence} has out-of-order read-back evidence")
                # Generic resource visibility is not the operation's semantic postcondition.
                continue
            elif event == "semantic_verified":
                if not finished or terminal_state == "step_rejected" or semantic_seen:
                    raise RecoveryJournalError(f"mutation {sequence} has invalid semantic verification ordering")
                semantic = mutation.get("semantic_verification")
                if not isinstance(semantic, dict):
                    raise RecoveryJournalError(f"mutation {sequence} omitted semantic verification metadata")
                readback_path = semantic.get("readback_path")
                fields = semantic.get("fields")
                digest = semantic.get("projection_sha256")
                observations = mutation.get("readbacks")
                if (
                    not isinstance(readback_path, str) or not readback_path.startswith("/repos/")
                    or not isinstance(fields, list) or not fields
                    or any(not isinstance(field, str) or not field for field in fields)
                    or len(set(fields)) != len(fields)
                    or not isinstance(digest, str) or not SHA256_RE.fullmatch(digest)
                    or not isinstance(observations, list)
                    or not any(
                        isinstance(item, dict) and item.get("method") == "GET"
                        and item.get("path") == readback_path
                        and (
                            (item.get("http_status") == 200 and item.get("observation") == "read")
                            or (fields == ["deleted"] and item.get("http_status") == 404 and item.get("observation") == "not_found")
                        )
                        for item in observations
                    )
                ):
                    raise RecoveryJournalError(f"mutation {sequence} semantic verification evidence is invalid")
                semantic_seen = True
                semantic_digest = digest
                terminal_state = "step_verified"
        if terminal_state == "step_verified":
            checkpoints.append(checkpoint_record(plan, key, terminal_state, evidence_sha256=semantic_digest))
        elif terminal_state:
            checkpoints.append(checkpoint_record(plan, key, terminal_state))
    return {
        "plan": plan,
        "checkpoints": checkpoints,
        "recovery": recovery_decisions(plan, checkpoints),
    }


def recovery_decisions(
    plan: dict[str, Any],
    records: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Return read-only next actions; ambiguous/started steps are never replayed."""
    by_key = {step["key"]: step for step in plan["steps"]}
    latest: dict[str, str] = {}
    allowed_transitions = {
        "": {"step_started", "step_verified", "step_rejected", "step_ambiguous"},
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
