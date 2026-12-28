#!/usr/bin/env python3
"""Execute independent Gateway Batch target groups concurrently and emit sanitized evidence."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.api_contract import MARKER
from gateway.batch_observability import (
    BatchUsageError,
    canonical_digest as usage_digest,
    normalize_api_usage_snapshot,
)
from gateway.batch_lifecycle import BATCH_STATE_MARKER, parse_batch_state
from gateway.batch_request import parse_batch_body
from gateway.batch_sharding import execute_target_groups_concurrently, validate_worker_shard_groups


API = "https://api.github.com"
TRUSTED_STATE_AUTHORS = {"github-actions[bot]", "mojtaba-repository-automation[bot]"}


def api_get(token: str, path: str):
    request = urllib.request.Request(
        API + path,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-batch-worker",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise RuntimeError("Gateway API response exceeded the worker bound")
            return json.loads(raw.decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
        raise RuntimeError("Gateway source Issue could not be verified") from None


def latest_state(token: str, repository: str, issue_number: int, batch):
    comments = []
    for page in range(1, 21):
        payload = api_get(token, f"/repos/{repository}/issues/{issue_number}/comments?per_page=100&page={page}")
        if not isinstance(payload, list) or len(payload) > 100:
            raise RuntimeError("Gateway batch state history is incomplete")
        comments.extend(payload)
        if len(payload) < 100:
            break
    else:
        raise RuntimeError("Gateway batch state history exceeds the worker bound")
    states = []
    for comment in comments:
        author = comment.get("user") if isinstance(comment, dict) else None
        login = author.get("login") if isinstance(author, dict) else None
        body = comment.get("body") if isinstance(comment, dict) else None
        if login not in TRUSTED_STATE_AUTHORS or not isinstance(body, str) or not body.startswith(BATCH_STATE_MARKER):
            continue
        state = parse_batch_state(body)
        if (
            state.get("issue_number") != issue_number
            or state.get("batch_id") != batch.batch_id
            or state.get("manifest_digest") != batch.manifest_digest
        ):
            raise RuntimeError("Gateway batch state does not match the immutable manifest")
        states.append(state)
    if not states:
        raise RuntimeError("Gateway batch has no trusted state marker")
    return states[-1]


def canonical_digest(value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def safe_error_code(value, fallback: str) -> str:
    candidate = str(value or "").upper()
    return candidate if re.fullmatch(r"[A-Z0-9_]{1,64}", candidate) else fallback


def execute_target_group(
    *,
    batch,
    state: dict,
    target_token: str,
    issue_number: int,
    actor_id: int,
    actor_login: str,
    run_id: int,
    run_attempt: int,
    group: dict,
    output_path: Path,
) -> dict:
    repository = group.get("repository")
    expected_worker = group.get("worker_id")
    target_index = group.get("target_index")
    request_ids = group.get("request_ids")
    if (
        not isinstance(repository, str)
        or repository.count("/") != 1
        or not isinstance(expected_worker, str)
        or not expected_worker
        or type(target_index) is not int
        or target_index <= 0
        or not isinstance(request_ids, list)
        or not request_ids
        or any(not isinstance(value, str) or not value for value in request_ids)
        or len(request_ids) != len(set(request_ids))
    ):
        raise SystemExit("Gateway batch shard target identity is invalid")

    leased_ids = {
        entry["request_id"] for entry in state["subrequests"]
        if entry.get("status") == "leased"
        and entry.get("repository", "").casefold() == repository.casefold()
        and entry.get("worker_id") == expected_worker
        and entry.get("dispatch_run_id") == str(run_id)
        and entry.get("dispatch_run_attempt") == run_attempt
    }
    if set(request_ids) != leased_ids or len(request_ids) != len(leased_ids):
        raise SystemExit("Gateway batch shard target request set does not match the durable lease")
    selected = [
        item for item in batch.subrequests
        if item.request.request_id in leased_ids
    ]
    if not selected or len(selected) != len(leased_ids):
        raise SystemExit("Gateway batch target group is empty or inconsistent")
    for item in selected:
        state_item = next((entry for entry in state["subrequests"] if entry["request_id"] == item.request.request_id), None)
        if (
            state_item is None
            or state_item.get("status") != "leased"
            or state_item.get("worker_id") != expected_worker
            or state_item.get("dispatch_run_id") != str(run_id)
            or state_item.get("dispatch_run_attempt") != run_attempt
            or state_item.get("repository", "").casefold() != repository.casefold()
            or item.request.repository.casefold() != repository.casefold()
            or state_item.get("operation") != item.request.operation
            or state_item.get("request_digest") != canonical_digest({
                "schema_version": 1,
                "request_id": item.request.request_id,
                "operation": item.request.operation,
                "target": {"repository": item.request.repository},
                "params": item.request.params,
            })
        ):
            raise SystemExit("Gateway batch target lease does not match the exact worker identity")

    results = []
    with tempfile.TemporaryDirectory(prefix="gateway-batch-target-") as directory:
        root = Path(directory)
        for ordinal, item in enumerate(selected, start=1):
            request_payload = {
                "schema_version": 1,
                "request_id": item.request.request_id,
                "operation": item.request.operation,
                "target": {"repository": item.request.repository},
                "params": item.request.params,
            }
            body_file = root / f"request-{ordinal:03d}.txt"
            result_file = root / f"result-{ordinal:03d}.json"
            usage_file = root / f"usage-{ordinal:03d}.json"
            body_file.write_text(
                MARKER + "\n" + json.dumps(request_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                encoding="utf-8",
            )
            env = dict(os.environ)
            env.update({
                "GH_APP_TOKEN": target_token,
                "GATEWAY_SOURCE_ISSUE_NUMBER": str(issue_number),
                "GATEWAY_ACTOR_ID": str(actor_id),
                "GATEWAY_ACTOR_LOGIN": actor_login,
                "GATEWAY_API_USAGE_FILE": str(usage_file),
            })
            try:
                completed = subprocess.run(
                    [sys.executable, "-m", "gateway.api_cli", "execute", "--body-file", str(body_file), "--output-file", str(result_file)],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                completed = None

            status = "unresolved"
            error_code = "RESULT_NOT_VERIFIABLE"
            raw_result_digest = ""
            api_usage = None
            api_usage_status = "missing"
            api_usage_digest = ""
            if usage_file.is_file():
                try:
                    api_usage = normalize_api_usage_snapshot(
                        json.loads(usage_file.read_text(encoding="utf-8")),
                        expected_operation=item.request.operation,
                    )
                    api_usage_digest = usage_digest(api_usage)
                    api_usage_status = "present"
                except (OSError, UnicodeDecodeError, json.JSONDecodeError, BatchUsageError, TypeError, ValueError):
                    api_usage = None
                    api_usage_status = "invalid"
            if result_file.is_file():
                raw = result_file.read_bytes()
                raw_result_digest = "sha256:" + hashlib.sha256(raw).hexdigest()
                try:
                    result = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    result = None
                if isinstance(result, dict) and result.get("request_id") == item.request.request_id:
                    if result.get("status") == "ok":
                        status = "succeeded"
                        error_code = ""
                    elif result.get("status") == "error":
                        status = "failed"
                        error_code = safe_error_code(result.get("error_code"), "TARGET_READ_FAILED")
                    else:
                        error_code = safe_error_code(result.get("error_code"), "UNEXPECTED_PROTOCOL_STATUS")
                elif completed is not None and completed.returncode != 0:
                    error_code = "EXECUTOR_EXIT_NONZERO"
            evidence = {
                "request_id": item.request.request_id,
                "request_digest": next(entry["request_digest"] for entry in state["subrequests"] if entry["request_id"] == item.request.request_id),
                "operation": item.request.operation,
                "status": status,
                "raw_result_digest": raw_result_digest,
                "error_code": error_code,
                "api_usage_status": api_usage_status,
                "api_usage_digest": api_usage_digest,
            }
            results.append({
                **evidence,
                "api_usage": api_usage,
                "result_digest": canonical_digest(evidence),
                "completed_at": now_iso(),
                "worker_id": expected_worker,
            })

    output = {
        "schema_version": 1,
        "batch_id": batch.batch_id,
        "manifest_digest": batch.manifest_digest,
        "issue_number": issue_number,
        "dispatch_run_id": run_id,
        "dispatch_run_attempt": run_attempt,
        "repository": repository,
        "worker_id": expected_worker,
        "target_index": target_index,
        "results": results,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    return {
        "target_index": target_index,
        "repository": repository,
        "subrequest_count": len(results),
        "unresolved_count": sum(1 for item in results if item["status"] == "unresolved"),
        "failed_count": sum(1 for item in results if item["status"] == "failed"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue-number", type=int, required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--manifest-digest", required=True)
    parser.add_argument("--target-groups-file")
    parser.add_argument("--repository")
    parser.add_argument("--worker-id")
    parser.add_argument("--target-index", type=int)
    parser.add_argument("--output-file")
    args = parser.parse_args()

    gateway_token = os.environ.get("GH_TOKEN", "")
    target_token = os.environ.get("GH_APP_TOKEN", "")
    gateway_repository = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = int(os.environ.get("GITHUB_RUN_ID", "0") or "0")
    run_attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "0") or "0")
    if not gateway_token or not target_token or "/" not in gateway_repository or run_id <= 0 or run_attempt <= 0:
        raise SystemExit("Gateway batch worker context is incomplete")

    issue = api_get(gateway_token, f"/repos/{gateway_repository}/issues/{args.issue_number}")
    if not isinstance(issue, dict) or issue.get("state") != "open" or "pull_request" in issue:
        raise SystemExit("Gateway batch source Issue is not open")
    batch = parse_batch_body(issue.get("body", ""))
    if batch.batch_id != args.batch_id or batch.manifest_digest != args.manifest_digest:
        raise SystemExit("Gateway batch manifest identity changed")
    configured_target_concurrency = os.environ.get("TARGET_CONCURRENCY")
    if configured_target_concurrency is not None:
        try:
            configured_value = int(configured_target_concurrency)
        except ValueError:
            raise SystemExit("Gateway batch target concurrency is invalid") from None
        if configured_value != batch.target_concurrency:
            raise SystemExit("Gateway batch target concurrency does not match the immutable manifest")
    state = latest_state(gateway_token, gateway_repository, args.issue_number, batch)
    if (
        state.get("status") != "running"
        or state.get("dispatch_outcome") != "dispatched"
        or state.get("dispatch_run_id") != str(run_id)
        or state.get("dispatch_run_attempt") != run_attempt
    ):
        raise SystemExit("Gateway batch workflow run is not exactly correlated")

    actor = issue.get("user") or {}
    actor_id = actor.get("id")
    actor_login = actor.get("login")
    if type(actor_id) is not int or not isinstance(actor_login, str):
        raise SystemExit("Gateway batch source actor identity is incomplete")

    if args.target_groups_file:
        if any(value is not None for value in (args.repository, args.worker_id, args.target_index, args.output_file)):
            raise SystemExit("Gateway batch shard mode cannot mix single-target arguments")
        try:
            groups = json.loads(Path(args.target_groups_file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise SystemExit("Gateway batch shard target list is unreadable") from None
        if not isinstance(groups, list) or not groups or len(groups) > 100:
            raise SystemExit("Gateway batch shard target list is empty or exceeds its bound")
    else:
        if not all((args.repository, args.worker_id, args.target_index, args.output_file)):
            raise SystemExit("Gateway batch single-target arguments are incomplete")
        request_ids = [
            entry["request_id"] for entry in state["subrequests"]
            if entry.get("status") == "leased"
            and entry.get("repository", "").casefold() == args.repository.casefold()
            and entry.get("worker_id") == args.worker_id
        ]
        owner, repository_name = args.repository.split("/", 1)
        groups = [{
            "repository": args.repository,
            "owner": owner,
            "repository_name": repository_name,
            "worker_id": args.worker_id,
            "target_index": args.target_index,
            "request_ids": request_ids,
        }]

    try:
        validate_worker_shard_groups(groups)
    except ValueError as exc:
        raise SystemExit("Gateway batch shard target identity or request list is inconsistent") from None

    batch = parse_batch_body(issue.get("body", ""))
    if batch.batch_id != args.batch_id or batch.manifest_digest != args.manifest_digest:
        raise SystemExit("Gateway batch manifest identity changed")
    configured_target_concurrency = os.environ.get("TARGET_CONCURRENCY")
    if configured_target_concurrency is not None:
        try:
            configured_value = int(configured_target_concurrency)
        except ValueError:
            raise SystemExit("Gateway batch target concurrency is invalid") from None
        if configured_value != batch.target_concurrency:
            raise SystemExit("Gateway batch target concurrency does not match the immutable manifest")
    state = latest_state(gateway_token, gateway_repository, args.issue_number, batch)

    def execute_group(group):
        output_path = (
            Path(args.output_file)
            if args.output_file
            else Path(f"target-results-{group['target_index']}.json")
        )
        return execute_target_group(
            batch=batch,
            state=state,
            target_token=target_token,
            issue_number=args.issue_number,
            actor_id=actor_id,
            actor_login=actor_login,
            run_id=run_id,
            run_attempt=run_attempt,
            group=group,
            output_path=output_path,
        )

    summaries = execute_target_groups_concurrently(
        groups,
        max_workers=batch.target_concurrency,
        execute_group=execute_group,
    )

    print(json.dumps({
        "status": "TARGET_SHARD_COMPLETED",
        "batch_id": batch.batch_id,
        "worker_count": batch.worker_count,
        "target_concurrency": batch.target_concurrency,
        "effective_target_slots": batch.effective_target_slots,
        "target_group_count": len(summaries),
        "subrequest_count": sum(item["subrequest_count"] for item in summaries),
        "unresolved_count": sum(item["unresolved_count"] for item in summaries),
        "failed_count": sum(item["failed_count"] for item in summaries),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
