#!/usr/bin/env python3
"""Recover read-only operation decisions from one exact Gateway mutation artifact."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.api_contract import request_digest
from gateway.operation_recovery import (
    RecoveryJournalError, build_recovery_from_mutation_journal,
    checkpoint_record, recovery_decisions,
)

MAX_ARTIFACT_BYTES = 100_000_000
MAX_JOURNAL_BYTES = 2 * 1024 * 1024
MAX_JOURNAL_RECORDS = 10_000
APPLY_WORKFLOW = ".github/workflows/gateway-inbox-apply.yml"


def gh_json(*args: str) -> Any:
    raw = subprocess.check_output(["gh", "api", *args], text=True, timeout=60)
    return json.loads(raw)


def request_payload(body: str) -> dict[str, Any]:
    marker = "gateway-request:v1"
    if not isinstance(body, str) or not body.startswith(marker + "\n"):
        raise RecoveryJournalError("source Issue does not contain the canonical Gateway request marker")
    try:
        payload = json.loads(body[len(marker):].strip())
    except (TypeError, ValueError) as error:
        raise RecoveryJournalError("source Issue request JSON is malformed") from error
    if not isinstance(payload, dict):
        raise RecoveryJournalError("source Issue request must be a JSON object")
    return payload


def parse_journal(path: Path) -> list[dict[str, Any]]:
    if path.is_symlink() or not path.is_file():
        raise RecoveryJournalError("mutation journal artifact is missing or unsafe")
    if path.stat().st_size <= 0 or path.stat().st_size > MAX_JOURNAL_BYTES:
        raise RecoveryJournalError("mutation journal exceeds the bounded size")
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line_number > MAX_JOURNAL_RECORDS:
            raise RecoveryJournalError("mutation journal exceeds the record limit")
        try:
            record = json.loads(line)
        except ValueError as error:
            raise RecoveryJournalError(f"mutation journal line {line_number} is malformed") from error
        if not isinstance(record, dict):
            raise RecoveryJournalError(f"mutation journal line {line_number} is not an object")
        records.append(record)
    if not records:
        raise RecoveryJournalError("mutation journal is empty")
    return records



def download_mutation_journal(run_id: int, repository: str, artifact_name: str) -> tuple[list[dict[str, Any]], str]:
    """Download, validate, and hash the exact journal before its temp directory is removed."""
    with tempfile.TemporaryDirectory(prefix="gateway-operation-recovery-") as directory:
        root = Path(directory).resolve()
        subprocess.run(
            ["gh", "run", "download", str(run_id), "--repo", repository,
             "--name", artifact_name, "--dir", str(root)],
            check=True, timeout=180, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        journal = root / "gateway-execution-journal.jsonl"
        if not journal.exists():
            candidates = list(root.rglob("gateway-execution-journal.jsonl"))
            if len(candidates) != 1:
                raise RecoveryJournalError("artifact must contain exactly one mutation journal")
            journal = candidates[0]
        if journal.is_symlink():
            raise RecoveryJournalError("mutation journal artifact is missing or unsafe")
        journal_resolved = journal.resolve()
        if root not in journal_resolved.parents:
            raise RecoveryJournalError("mutation journal path escaped the artifact directory")
        records = parse_journal(journal)
        artifact_sha256 = hashlib.sha256(journal.read_bytes()).hexdigest()
    return records, artifact_sha256


def semantic_readback_matches(token: str, target_repository: str, semantic: dict[str, Any]) -> bool:
    path = semantic.get("readback_path")
    fields = semantic.get("fields")
    expected_digest = semantic.get("projection_sha256")
    if (not isinstance(path, str) or not path.startswith(f"/repos/{target_repository}/")
            or path.startswith("//") or ".." in path.split("/")
            or not isinstance(fields, list) or not fields
            or not isinstance(expected_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_digest)):
        return False
    expected_url = urllib.parse.urlsplit("https://api.github.com" + path)
    request = urllib.request.Request(
        expected_url.geturl(),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-recovery",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            observed_url = urllib.parse.urlsplit(response.geturl())
            if (
                response.status != 200
                or observed_url.scheme != "https"
                or observed_url.hostname != "api.github.com"
                or observed_url.path != expected_url.path
                or observed_url.query != expected_url.query
            ):
                return False
            observed = json.loads(response.read(2_000_001).decode("utf-8"))
    except urllib.error.HTTPError as error:
        error_url = urllib.parse.urlsplit(error.geturl())
        if (
            fields == ["deleted"]
            and error.code == 404
            and error_url.scheme == "https"
            and error_url.hostname == "api.github.com"
            and error_url.path == expected_url.path
            and error_url.query == expected_url.query
        ):
            observed = {"deleted": True}
        else:
            return False
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, TimeoutError):
        return False
    if not isinstance(observed, dict):
        return False
    projection: dict[str, Any] = {}
    missing = object()
    for field in fields:
        value: Any = observed
        for component in field.split("."):
            if not isinstance(value, dict) or component not in value:
                value = missing
                break
            value = value[component]
        if value is missing:
            return False
        projection[field] = value
    encoded = json.dumps(projection, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest() == expected_digest


def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    issue_number = os.environ.get("GATEWAY_OPERATION_RECOVERY_ISSUE_NUMBER", "")
    run_id_text = os.environ.get("GATEWAY_OPERATION_RECOVERY_RUN_ID", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise RecoveryJournalError("GITHUB_REPOSITORY is invalid")
    if not issue_number.isdigit() or not run_id_text.isdigit():
        raise RecoveryJournalError("an exact source Issue number and workflow run ID are required")
    issue_number_int, run_id = int(issue_number), int(run_id_text)
    if issue_number_int <= 0 or run_id <= 0:
        raise RecoveryJournalError("Issue number and workflow run ID must be positive")

    issue = gh_json(f"repos/{repository}/issues/{issue_number}")
    payload = request_payload(issue.get("body", ""))
    digest = request_digest(issue["body"])
    request_id = payload.get("request_id")
    operation = payload.get("operation")
    target = payload.get("target")
    target_repository = target.get("repository") if isinstance(target, dict) else None
    if (not isinstance(request_id, str) or not request_id
            or not isinstance(operation, str) or not operation
            or not isinstance(target_repository, str) or not target_repository):
        raise RecoveryJournalError("immutable request identity is incomplete")

    comments = gh_json("--paginate", "--slurp", f"repos/{repository}/issues/{issue_number}/comments?per_page=100")
    flattened = [item for page in comments for item in page] if comments and isinstance(comments[0], list) else comments
    run_url = f"https://github.com/{repository}/actions/runs/{run_id}"
    matches = [
        item for item in flattened
        if isinstance(item, dict)
        and str(item.get("body", "")).startswith("gateway-result:v1")
        and f"Request: {request_id}" in item.get("body", "")
        and f"Request digest: {digest}" in item.get("body", "")
        and f"Workflow run: {run_url}" in item.get("body", "")
    ]
    if len(matches) != 1:
        raise RecoveryJournalError("exactly one published result must bind this Issue, digest, and Apply run")

    run = gh_json(f"repos/{repository}/actions/runs/{run_id}")
    run_repository = (run.get("repository") or {}).get("full_name")
    if (run_repository != repository or run.get("path") != APPLY_WORKFLOW
            or run.get("status") != "completed"):
        raise RecoveryJournalError("workflow run is not the exact completed Gateway Apply run")
    artifact_name = f"gateway-mutation-journal-{issue_number_int}-{run_id}"
    artifact_payload = gh_json(f"repos/{repository}/actions/runs/{run_id}/artifacts")
    artifacts = artifact_payload.get("artifacts", [])
    artifact_matches = [item for item in artifacts if item.get("name") == artifact_name]
    if len(artifact_matches) != 1:
        raise RecoveryJournalError("exact mutation journal artifact did not resolve uniquely")
    artifact = artifact_matches[0]
    if artifact.get("expired") is not False:
        raise RecoveryJournalError("mutation journal artifact is expired or expiry is unknown")
    size = artifact.get("size_in_bytes")
    if type(size) is not int or size <= 0 or size > MAX_ARTIFACT_BYTES:
        raise RecoveryJournalError("mutation journal artifact exceeds the compressed size limit")

    records, artifact_sha256 = download_mutation_journal(run_id, repository, artifact_name)

    identity = {
        "request_id": request_id,
        "request_digest": digest,
        "repository": target_repository,
        "operation": operation,
    }
    for record in records:
        if (record.get("request_id") != request_id
                or record.get("request_digest") != digest
                or record.get("repository") != target_repository
                or record.get("operation") != operation
                or str(record.get("source_issue_number")) != str(issue_number_int)
                or str(record.get("run_id")) != str(run_id)):
            raise RecoveryJournalError("artifact journal contains cross-request or cross-run evidence")

    recovered = build_recovery_from_mutation_journal(identity, records)
    read_token = os.environ.get("GATEWAY_TARGET_READ_TOKEN") or os.environ.get("GH_TOKEN", "")
    if not read_token:
        raise RecoveryJournalError("a read-only target token is required for semantic re-verification")
    semantic_by_sequence: dict[int, dict[str, Any]] = {}
    for record in records:
        if record.get("event") == "semantic_verified":
            mutation = record.get("mutation")
            if isinstance(mutation, dict) and type(mutation.get("sequence")) is int:
                semantic_by_sequence[mutation["sequence"]] = mutation.get("semantic_verification", {})
    checkpoints = list(recovered["checkpoints"])
    semantic_rechecks: dict[str, str] = {}
    for sequence, step in enumerate(recovered["plan"]["steps"], start=1):
        semantic = semantic_by_sequence.get(sequence)
        if not isinstance(semantic, dict):
            continue
        key = step["key"]
        if semantic_readback_matches(read_token, target_repository, semantic):
            semantic_rechecks[key] = "verified_current_state"
            continue
        semantic_rechecks[key] = "current_state_not_proven"
        for index, checkpoint in enumerate(checkpoints):
            if checkpoint.get("step_key") == key and checkpoint.get("event") == "step_verified":
                checkpoints[index] = checkpoint_record(recovered["plan"], key, "step_ambiguous")
                break
    recovery = recovery_decisions(recovered["plan"], checkpoints)
    report = {
        "schema_version": 1,
        "issue_number": issue_number_int,
        "request_id": request_id,
        "request_digest": digest,
        "target_repository": target_repository,
        "workflow_run_id": run_id,
        "artifact_id": artifact.get("id"),
        "artifact_sha256": artifact_sha256,
        "mutation_count": len(recovered["plan"]["steps"]),
        "recovery": recovery,
        "semantic_rechecks": semantic_rechecks,
        "automatic_replay_authorized": False,
    }
    report_path = Path("gateway-operation-recovery-report.json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    marker = f"<!-- gateway-operation-recovery:{request_id}:{run_id} -->"
    body = (
        "gateway-operation-recovery:v1\n\n"
        f"Request: {request_id}\nRequest digest: {digest}\n"
        f"Apply run: {run_url}\nArtifact ID: {artifact.get('id')}\n"
        f"Artifact SHA-256: {report['artifact_sha256']}\n"
        f"Mutation steps: {report['mutation_count']}\n"
        f"All steps semantically verified: {str(recovered['recovery']['all_verified']).lower()}\n"
        f"Automatic replay authorized: false\n\n"
        "Recovery decisions:\n"
        + "\n".join(
            f"- {item['step_key']}: {item['action']}"
            for item in recovery["decisions"]
        )
        + "\n\nOnly operation-specific semantic verification evidence is accepted as a completed checkpoint. "
        "Started or ambiguous mutations remain verify-before-continue; rejected mutations stop for owner reconciliation. "
        "This recovery scan performs no target mutations.\n\n"
        + marker
    )
    existing = [item for item in flattened if marker in str(item.get("body", ""))]
    if len(existing) > 1:
        raise RecoveryJournalError("duplicate recovery publication markers exist")
    if existing:
        if existing[0].get("body") != body:
            raise RecoveryJournalError("existing recovery publication differs from exact artifact evidence")
    else:
        subprocess.run(
            ["gh", "api", "--method", "POST", f"repos/{repository}/issues/{issue_number}/comments",
             "-F", "body=" + body],
            check=True, timeout=60, stdout=subprocess.DEVNULL,
        )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RecoveryJournalError, OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as error:
        print(f"OPERATION_RECOVERY_FAIL_CLOSED: {type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1)
