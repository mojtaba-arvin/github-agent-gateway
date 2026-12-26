#!/usr/bin/env python3
"""Build and verify privacy-safe Bootstrap consumer rollout evidence artifacts."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
REPORT_FILENAME = "bootstrap-consumer-rollout-report.json"
DIGEST_FILENAME = "bootstrap-consumer-rollout-report.sha256"
SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA64 = re.compile(r"^[0-9a-f]{64}$")
CODE = re.compile(r"^[A-Z][A-Z0-9_]{1,79}$")
TRACKS = {"schema_v2", "legacy"}
MODES = {"preview", "apply"}
STATUSES = {
    "pending", "preview_ready", "deferred", "failed", "no_change",
    "policy_opt_out", "policy_restricted", "updated", "merged",
    "auto_merge_enabled", "pull_request_ready", "branch_cleanup_requested",
}
STAGES = {
    "inventory", "classification", "policy", "preview", "apply_token",
    "apply", "lifecycle", "branch_cleanup", "complete",
}


class ReportError(ValueError):
    """The rollout report or its read-back artifact is invalid."""


def target_identifier(repository: str) -> str:
    """Return a stable pseudonymous identifier; never persist the repository name."""
    if not isinstance(repository, str):
        raise ReportError("TARGET_REPOSITORY_IDENTITY_INVALID")
    normalized = repository.strip().casefold()
    if not re.fullmatch(r"[a-z0-9_.-]+/[a-z0-9_.-]+", normalized):
        raise ReportError("TARGET_REPOSITORY_IDENTITY_INVALID")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def sanitize_diagnostic(value: Any) -> str:
    """Redact repository identities, URLs, paths, credentials, emails, and logins."""
    text = " ".join(str(value).split())
    text = re.sub(r"https?://[^\s)\]}]+", "[url]", text)
    text = re.sub(r"\b[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\b", "[repo]", text)
    text = re.sub(
        r"(?<![A-Za-z0-9])(?:\.\.?/)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+",
        "[path]",
        text,
    )
    text = re.sub(r"(?i)\bbearer\s+\S+", "Bearer [redacted]", text)
    text = re.sub(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b", "[redacted]", text)
    text = re.sub(r"(?i)\b(?:token|private[_ -]?key)\s*[=:]\s*\S+", "[redacted]", text)
    text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", text)
    text = re.sub(r"(?<![A-Za-z0-9])@[A-Za-z0-9-]+", "[user]", text)
    return " ".join(text.split())[:220]


def diagnostic_fields(diagnostic: str, stage: str) -> dict[str, Any]:
    """Normalize an already-redacted diagnostic into useful, bounded fields."""
    raw = " ".join(str(diagnostic).split())
    raw_exception = re.search(r"\b([A-Za-z][A-Za-z0-9_]{0,63})\s*:", raw)
    safe = sanitize_diagnostic(raw)
    parts = safe.split(":", 2)
    error_class = (
        parts[1]
        if len(parts) == 3 and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", parts[1])
        else raw_exception.group(1) if raw_exception else None
    )
    detail = parts[2].lstrip() if len(parts) == 3 else safe
    code_match = re.match(r"([A-Z][A-Z0-9_]{1,79})", detail)
    diagnostic_code = code_match.group(1) if code_match else "UNCLASSIFIED"
    category_match = re.search(r"\bcategory=([A-Z][A-Z0-9_]{1,79})", detail)
    stage_match = re.search(r"\breported_stage=([a-z0-9_]{2,80})", detail)
    reason_counts = {
        code: int(count)
        for code, count in re.findall(r"\b([A-Z][A-Z0-9_]{1,79})=(\d{1,6})\b", detail)
    }
    result: dict[str, Any] = {
        "diagnostic_code": diagnostic_code,
        "diagnostic_stage": stage_match.group(1) if stage_match else stage,
        "diagnostic_summary": sanitize_diagnostic(detail),
    }
    if error_class:
        result["error_class"] = error_class
    if category_match:
        result["diagnostic_category"] = category_match.group(1)
    if reason_counts:
        result["reason_counts"] = dict(sorted(reason_counts.items()))
    return result


def new_target_record(repository: str, track: str) -> dict[str, Any]:
    if track not in TRACKS:
        raise ReportError("TARGET_TRACK_INVALID")
    return {
        "target_id": target_identifier(repository),
        "track": track,
        "status": "pending",
        "stage": "inventory",
        "writes_performed": False,
    }


def update_target_record(
    record: dict[str, Any],
    *,
    status: str,
    stage: str,
    diagnostic: str | None = None,
    preview_data: dict[str, Any] | None = None,
    applied: dict[str, Any] | None = None,
    lifecycle: dict[str, Any] | None = None,
) -> None:
    if status not in STATUSES or stage not in STAGES:
        raise ReportError("TARGET_RECORD_STATE_INVALID")
    record["status"] = status
    record["stage"] = stage
    if diagnostic:
        record.update(diagnostic_fields(diagnostic, stage))
    if isinstance(preview_data, dict):
        changed_paths = preview_data.get("changed_paths")
        conflicts = preview_data.get("conflicts")
        if not isinstance(conflicts, list):
            plan = preview_data.get("plan")
            conflicts = plan.get("conflicts") if isinstance(plan, dict) else None
        if isinstance(changed_paths, list):
            record["changed_path_count"] = len(changed_paths)
        elif isinstance(conflicts, list):
            record["changed_path_count"] = len(conflicts)
        if preview_data.get("no_writes") is True or preview_data.get("writes_performed") is False:
            record["no_writes"] = True
        elif preview_data.get("no_writes") is False:
            record["no_writes"] = False
        base_sha = preview_data.get("destination_base_sha")
        if isinstance(base_sha, str) and SHA40.fullmatch(base_sha):
            record["destination_base_sha"] = base_sha
        digest = preview_data.get("plan_digest")
        if isinstance(digest, str) and SHA64.fullmatch(digest):
            record["plan_digest"] = digest
        key = preview_data.get("idempotency_key")
        if isinstance(key, str) and re.fullmatch(r"[a-z0-9:-]{20,160}", key):
            record["idempotency_key"] = key
        if preview_data.get("writes_performed") is True:
            record["writes_performed"] = True
        elif preview_data.get("writes_performed") is False or preview_data.get("no_writes") is True:
            record["writes_performed"] = False
    if isinstance(applied, dict):
        data = applied.get("data") if isinstance(applied.get("data"), dict) else {}
        record["apply_result_status"] = applied.get("status") if applied.get("status") in {"ok", "error", "partial"} else "unknown"
        if data.get("writes_performed") is True:
            record["writes_performed"] = True
        apply_result = data.get("apply_result") if isinstance(data.get("apply_result"), dict) else {}
        pr_number = data.get("pull_request_number") or apply_result.get("pull_request_number")
        if type(pr_number) is int and pr_number > 0:
            record["pull_request_number"] = pr_number
        head_sha = data.get("head_sha") or apply_result.get("head_sha")
        if isinstance(head_sha, str) and SHA40.fullmatch(head_sha):
            record["head_sha"] = head_sha
        issue_number = apply_result.get("issue_number") or apply_result.get("tracking_issue_number")
        if type(issue_number) is int and issue_number > 0:
            record["tracking_issue_number"] = issue_number
    if isinstance(lifecycle, dict):
        outcome = lifecycle.get("outcome")
        if isinstance(outcome, str) and re.fullmatch(r"[a-z_]{2,64}", outcome):
            record["lifecycle_outcome"] = outcome
        pr_number = lifecycle.get("pull_request_number")
        if type(pr_number) is int and pr_number > 0:
            record["pull_request_number"] = pr_number
        merge_sha = lifecycle.get("merge_commit_sha")
        if isinstance(merge_sha, str) and SHA40.fullmatch(merge_sha):
            record["merge_commit_sha"] = merge_sha
        if isinstance(lifecycle.get("tracking_issue_closed"), bool):
            record["tracking_issue_closed"] = lifecycle["tracking_issue_closed"]
        if outcome in {"merged", "auto_merge_enabled", "pull_request_ready"}:
            record["writes_performed"] = True


def _safe_counts(counts: dict[str, Any]) -> dict[str, int]:
    if not isinstance(counts, dict):
        raise ReportError("ROLLOUT_COUNTS_INVALID")
    safe: dict[str, int] = {}
    for key, value in counts.items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", key):
            raise ReportError("ROLLOUT_COUNT_NAME_INVALID")
        if type(value) is not int or value < 0:
            raise ReportError("ROLLOUT_COUNT_VALUE_INVALID")
        safe[key] = value
    if "eligible" not in safe or "legacy" not in safe:
        raise ReportError("ROLLOUT_COUNTS_INCOMPLETE")
    return dict(sorted(safe.items()))


def _normalize_failure(failure: Any) -> dict[str, Any]:
    if not isinstance(failure, dict):
        raise ReportError("ROLLOUT_REPORT_FAILURE_INVALID")
    stage = failure.get("stage")
    code = failure.get("diagnostic_code")
    summary = failure.get("diagnostic_summary")
    category = failure.get("diagnostic_category")
    error_class = failure.get("error_class")
    if stage not in STAGES or not isinstance(code, str) or not CODE.fullmatch(code):
        raise ReportError("ROLLOUT_REPORT_FAILURE_STATE_INVALID")
    if category is not None and (not isinstance(category, str) or not CODE.fullmatch(category)):
        raise ReportError("ROLLOUT_REPORT_FAILURE_CATEGORY_INVALID")
    if error_class is not None and (
        not isinstance(error_class, str)
        or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", error_class)
    ):
        raise ReportError("ROLLOUT_REPORT_FAILURE_CLASS_INVALID")
    if not isinstance(summary, str) or len(summary) > 220:
        raise ReportError("ROLLOUT_REPORT_FAILURE_SUMMARY_INVALID")
    if summary:
        _privacy_scan({"summary": summary})
    normalized = {
        "stage": stage,
        "diagnostic_code": code,
        "diagnostic_summary": summary,
    }
    if category is not None:
        normalized["diagnostic_category"] = category
    if error_class is not None:
        normalized["error_class"] = error_class
    return normalized


def build_report(
    *,
    request_id: str,
    run_id: str,
    run_attempt: str,
    mode: str,
    scope_expanded: bool,
    inventory_complete: bool,
    classification: str,
    version: str,
    source_commit: str,
    counts: dict[str, Any],
    records: list[dict[str, Any]],
    status: str = "completed",
    failure: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(request_id, str) or not request_id.strip():
        raise ReportError("ROLLOUT_REQUEST_ID_MISSING")
    if not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id):
        raise ReportError("ROLLOUT_RUN_ID_INVALID")
    if not isinstance(run_attempt, str) or not re.fullmatch(r"[1-9][0-9]{0,4}", run_attempt):
        raise ReportError("ROLLOUT_RUN_ATTEMPT_INVALID")
    if mode not in MODES or type(scope_expanded) is not bool or type(inventory_complete) is not bool:
        raise ReportError("ROLLOUT_EXECUTION_CONTEXT_INVALID")
    if status not in {"completed", "failed"}:
        raise ReportError("ROLLOUT_REPORT_STATUS_INVALID")
    if not isinstance(classification, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,79}", classification):
        raise ReportError("ROLLOUT_CLASSIFICATION_INVALID")
    if not isinstance(version, str) or not version or len(version) > 80:
        raise ReportError("ROLLOUT_VERSION_INVALID")
    if source_commit and (not isinstance(source_commit, str) or not SHA40.fullmatch(source_commit)):
        raise ReportError("ROLLOUT_SOURCE_COMMIT_INVALID")
    safe_counts = _safe_counts(counts)
    if not isinstance(records, list):
        raise ReportError("ROLLOUT_RECORDS_INVALID")
    normalized_records = sorted((dict(record) for record in records), key=lambda item: (item.get("target_id", ""), item.get("track", "")))
    report = {
        "schema_version": SCHEMA_VERSION,
        "request_id": request_id.strip(),
        "run_id": run_id,
        "run_attempt": run_attempt,
        "mode": mode,
        "scope_expanded": scope_expanded,
        "inventory_complete": inventory_complete,
        "target_count": len(normalized_records),
        "classification": classification,
        "version": version,
        "source_commit": source_commit,
        "status": status,
        "counts": safe_counts,
        "diagnostics": {},
        "records": normalized_records,
        "writes_performed": any(record.get("writes_performed") is True for record in normalized_records),
    }
    diagnostic_counts = Counter(
        record.get("diagnostic_code")
        for record in normalized_records
        if isinstance(record.get("diagnostic_code"), str)
    )
    report["diagnostics"] = dict(sorted(diagnostic_counts.items()))
    if failure is not None:
        if status != "failed":
            raise ReportError("ROLLOUT_REPORT_FAILURE_REQUIRES_FAILED_STATUS")
        report["failure"] = _normalize_failure(failure)
    validate_report(report)
    return report


def _privacy_scan(report: dict[str, Any]) -> None:
    serialized = json.dumps(report, sort_keys=True, ensure_ascii=False)
    forbidden = (
        r"https?://", r"\bapi\.github\.com\b", r"\bgithub_pat_", r"\bghs_",
        r"\bBearer\s", r"(?i)\btoken\s*[=:]", r"(?i)\bprivate[_ -]?key\s*[=:]",
        r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
        r"\b[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\b",
        r"(?<![A-Za-z0-9])(?:\.\.?/)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+",
    )
    if any(re.search(pattern, serialized) for pattern in forbidden):
        raise ReportError("ROLLOUT_REPORT_PRIVACY_SCAN_FAILED")


def validate_report(
    report: dict[str, Any],
    *,
    expected_request_id: str | None = None,
    expected_run_id: str | None = None,
    expected_run_attempt: str | None = None,
    expected_mode: str | None = None,
) -> None:
    if not isinstance(report, dict) or report.get("schema_version") != SCHEMA_VERSION:
        raise ReportError("ROLLOUT_REPORT_SCHEMA_INVALID")
    for field, expected in (
        ("request_id", expected_request_id),
        ("run_id", expected_run_id),
        ("run_attempt", expected_run_attempt),
        ("mode", expected_mode),
    ):
        if expected is not None and report.get(field) != str(expected):
            raise ReportError(f"ROLLOUT_REPORT_{field.upper()}_MISMATCH")
    if report.get("mode") not in MODES:
        raise ReportError("ROLLOUT_REPORT_MODE_INVALID")
    counts = _safe_counts(report.get("counts"))
    records = report.get("records")
    if not isinstance(records, list) or type(report.get("target_count")) is not int or report["target_count"] != len(records):
        raise ReportError("ROLLOUT_REPORT_TARGET_COUNT_MISMATCH")
    if report.get("inventory_complete") is True and report["target_count"] != counts["eligible"] + counts["legacy"]:
        raise ReportError("ROLLOUT_REPORT_INVENTORY_COUNT_MISMATCH")
    seen: set[str] = set()
    observed_diagnostics: Counter[str] = Counter()
    for record in records:
        if not isinstance(record, dict):
            raise ReportError("ROLLOUT_REPORT_RECORD_INVALID")
        target_id = record.get("target_id")
        if not isinstance(target_id, str) or not SHA64.fullmatch(target_id) or target_id in seen:
            raise ReportError("ROLLOUT_REPORT_TARGET_ID_INVALID_OR_DUPLICATE")
        seen.add(target_id)
        if record.get("track") not in TRACKS or record.get("status") not in STATUSES or record.get("stage") not in STAGES:
            raise ReportError("ROLLOUT_REPORT_RECORD_STATE_INVALID")
        if type(record.get("writes_performed")) is not bool:
            raise ReportError("ROLLOUT_REPORT_WRITE_FLAG_INVALID")
        if report["mode"] == "preview" and record["writes_performed"] is True:
            raise ReportError("ROLLOUT_PREVIEW_WRITE_INVARIANT_VIOLATED")
        no_writes = record.get("no_writes")
        if no_writes is not None and type(no_writes) is not bool:
            raise ReportError("ROLLOUT_REPORT_NO_WRITES_FLAG_INVALID")
        if report["mode"] == "preview" and no_writes is False:
            raise ReportError("ROLLOUT_PREVIEW_NO_WRITES_INVARIANT_VIOLATED")
        if record.get("status") == "preview_ready" and no_writes is not True:
            raise ReportError("ROLLOUT_PREVIEW_NO_WRITES_EVIDENCE_MISSING")
        code = record.get("diagnostic_code")
        if code is not None:
            if not isinstance(code, str) or not CODE.fullmatch(code):
                raise ReportError("ROLLOUT_REPORT_DIAGNOSTIC_CODE_INVALID")
            observed_diagnostics[code] += 1
        category = record.get("diagnostic_category")
        if category is not None and (not isinstance(category, str) or not CODE.fullmatch(category)):
            raise ReportError("ROLLOUT_REPORT_DIAGNOSTIC_CATEGORY_INVALID")
        error_class = record.get("error_class")
        if error_class is not None and (
            not isinstance(error_class, str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", error_class)
        ):
            raise ReportError("ROLLOUT_REPORT_ERROR_CLASS_INVALID")
        summary = record.get("diagnostic_summary")
        if summary is not None and (not isinstance(summary, str) or len(summary) > 220):
            raise ReportError("ROLLOUT_REPORT_DIAGNOSTIC_SUMMARY_INVALID")
        if summary:
            _privacy_scan({"summary": summary})
        reason_counts = record.get("reason_counts")
        if reason_counts is not None:
            if not isinstance(reason_counts, dict) or any(
                not isinstance(key, str) or not CODE.fullmatch(key) or type(value) is not int or value <= 0
                for key, value in reason_counts.items()
            ):
                raise ReportError("ROLLOUT_REPORT_REASON_COUNTS_INVALID")
        path_count = record.get("changed_path_count")
        if path_count is not None and (type(path_count) is not int or path_count < 0):
            raise ReportError("ROLLOUT_REPORT_CHANGED_PATH_COUNT_INVALID")
        base_sha = record.get("destination_base_sha")
        if base_sha is not None and (not isinstance(base_sha, str) or not SHA40.fullmatch(base_sha)):
            raise ReportError("ROLLOUT_REPORT_BASE_SHA_INVALID")
        digest = record.get("plan_digest")
        if digest is not None and (not isinstance(digest, str) or not SHA64.fullmatch(digest)):
            raise ReportError("ROLLOUT_REPORT_PLAN_DIGEST_INVALID")
        if record.get("status") == "preview_ready" and (base_sha is None or digest is None):
            raise ReportError("ROLLOUT_PREVIEW_PLAN_BINDING_MISSING")
        idempotency_key = record.get("idempotency_key")
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str)
            or not re.fullmatch(r"[a-z0-9:-]{20,160}", idempotency_key)
        ):
            raise ReportError("ROLLOUT_REPORT_IDEMPOTENCY_KEY_INVALID")
        for field in ("head_sha", "merge_commit_sha"):
            value = record.get(field)
            if value is not None and (not isinstance(value, str) or not SHA40.fullmatch(value)):
                raise ReportError("ROLLOUT_REPORT_COMMIT_SHA_INVALID")
        for field in ("pull_request_number", "tracking_issue_number"):
            value = record.get(field)
            if value is not None and (type(value) is not int or value <= 0):
                raise ReportError("ROLLOUT_REPORT_NUMBER_INVALID")
        if "tracking_issue_closed" in record and type(record["tracking_issue_closed"]) is not bool:
            raise ReportError("ROLLOUT_REPORT_TRACKING_ISSUE_STATE_INVALID")
        lifecycle_outcome = record.get("lifecycle_outcome")
        if lifecycle_outcome is not None and (
            not isinstance(lifecycle_outcome, str)
            or not re.fullmatch(r"[a-z_]{2,64}", lifecycle_outcome)
        ):
            raise ReportError("ROLLOUT_REPORT_LIFECYCLE_OUTCOME_INVALID")
        if report["mode"] == "preview" and any(
            field in record
            for field in (
                "pull_request_number", "tracking_issue_number", "head_sha",
                "merge_commit_sha", "tracking_issue_closed", "lifecycle_outcome",
            )
        ):
            raise ReportError("ROLLOUT_PREVIEW_PR_IDENTIFIER_FORBIDDEN")
    failure = report.get("failure")
    if failure is not None:
        if report.get("status") != "failed" or _normalize_failure(failure) != failure:
            raise ReportError("ROLLOUT_REPORT_FAILURE_SUMMARY_INVALID")
    if report.get("writes_performed") is not any(record.get("writes_performed") is True for record in records):
        raise ReportError("ROLLOUT_REPORT_WRITE_SUMMARY_MISMATCH")
    if report["mode"] == "preview" and report["writes_performed"] is True:
        raise ReportError("ROLLOUT_PREVIEW_WRITE_INVARIANT_VIOLATED")
    diagnostics = report.get("diagnostics")
    if diagnostics != dict(sorted(observed_diagnostics.items())):
        raise ReportError("ROLLOUT_REPORT_DIAGNOSTIC_SUMMARY_MISMATCH")
    _privacy_scan(report)


def write_report(report: dict[str, Any], path: Path) -> str:
    validate_report(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    digest_path = path.with_name(DIGEST_FILENAME)
    digest_path.write_text(f"{digest}  {REPORT_FILENAME}\n", encoding="utf-8")
    return digest


def write_failure_report(
    path: Path,
    *,
    request_id: str,
    run_id: str,
    run_attempt: str,
    mode: str,
    scope_expanded: bool,
    diagnostic: str,
    stage: str = "classification",
) -> str:
    """Persist a privacy-safe failure even when release classification stops before inventory."""
    fields = diagnostic_fields(diagnostic, stage)
    failure = {
        "stage": fields["diagnostic_stage"],
        "diagnostic_code": fields["diagnostic_code"],
        "diagnostic_summary": fields["diagnostic_summary"],
    }
    for field in ("diagnostic_category", "error_class"):
        if field in fields:
            failure[field] = fields[field]
    report = build_report(
        request_id=request_id,
        run_id=run_id,
        run_attempt=run_attempt,
        mode=mode,
        scope_expanded=scope_expanded,
        inventory_complete=False,
        classification=fields["diagnostic_code"],
        version="unknown",
        source_commit="",
        counts={"eligible": 0, "legacy": 0},
        records=[],
        status="failed",
        failure=failure,
    )
    return write_report(report, path)


def verify_artifact(
    directory: Path,
    *,
    expected_request_id: str,
    expected_run_id: str,
    expected_run_attempt: str,
    expected_mode: str,
) -> dict[str, Any]:
    report_path = directory / REPORT_FILENAME
    digest_path = directory / DIGEST_FILENAME
    if not report_path.is_file() or not digest_path.is_file():
        raise ReportError("ROLLOUT_REPORT_ARTIFACT_MISSING")
    digest_text = digest_path.read_text(encoding="utf-8").strip()
    match = re.fullmatch(r"([0-9a-f]{64})\s+bootstrap-consumer-rollout-report\.json", digest_text)
    if not match:
        raise ReportError("ROLLOUT_REPORT_DIGEST_FILE_INVALID")
    actual_digest = hashlib.sha256(report_path.read_bytes()).hexdigest()
    if actual_digest != match.group(1):
        raise ReportError("ROLLOUT_REPORT_DIGEST_MISMATCH")
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ReportError("ROLLOUT_REPORT_JSON_INVALID") from error
    validate_report(
        report,
        expected_request_id=expected_request_id,
        expected_run_id=expected_run_id,
        expected_run_attempt=expected_run_attempt,
        expected_mode=expected_mode,
    )
    return report


def write_fixture(path: Path, *, request_id: str, run_id: str, run_attempt: str) -> str:
    ready = new_target_record("fixture/ready-consumer", "schema_v2")
    update_target_record(
        ready,
        status="preview_ready",
        stage="preview",
        preview_data={
            "changed_paths": ["synthetic/path-one", "synthetic/path-two"],
            "destination_base_sha": "a" * 40,
            "plan_digest": "b" * 64,
            "idempotency_key": "bootstrap-template-update-v1:" + "c" * 64,
            "no_writes": True,
            "writes_performed": False,
        },
    )
    deferred = new_target_record("fixture/deferred-consumer", "schema_v2")
    update_target_record(
        deferred,
        status="deferred",
        stage="preview",
        diagnostic="preview:RuntimeError:BLOCKED: MANAGED_PATH_DRIFT=1 | category=COMPATIBILITY | reported_stage=preview",
        preview_data={"no_writes": True, "writes_performed": False},
    )
    report = build_report(
        request_id=request_id,
        run_id=run_id,
        run_attempt=run_attempt,
        mode="preview",
        scope_expanded=True,
        inventory_complete=True,
        classification="CONSUMER_PROTOCOL_SCHEMA_MIGRATION",
        version="1.1.3",
        source_commit="944e2a687ca46dd47eab3f801056e1f9c04024bc",
        counts={"eligible": 2, "legacy": 0, "preview_ready": 1, "deferred": 1},
        records=[ready, deferred],
    )
    return write_report(report, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-fixture", type=Path)
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--mode", choices=sorted(MODES), default="preview")
    args = parser.parse_args(argv)
    try:
        if args.write_fixture:
            digest = write_fixture(
                args.write_fixture,
                request_id=args.request_id,
                run_id=args.run_id,
                run_attempt=args.run_attempt,
            )
            print(json.dumps({"fixture_written": True, "sha256": digest, "schema_version": SCHEMA_VERSION}, sort_keys=True))
            return 0
        if args.verify:
            report = verify_artifact(
                args.verify,
                expected_request_id=args.request_id,
                expected_run_id=args.run_id,
                expected_run_attempt=args.run_attempt,
                expected_mode=args.mode,
            )
            print(json.dumps({
                "artifact_read_back_verified": True,
                "sha256_verified": True,
                "target_count": report["target_count"],
                "writes_performed": report["writes_performed"],
                "mode": report["mode"],
                "schema_version": report["schema_version"],
            }, sort_keys=True))
            return 0
        parser.error("one of --write-fixture or --verify is required")
    except (OSError, ReportError, TypeError, ValueError) as error:
        print(f"Bootstrap consumer rollout report verification failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
