#!/usr/bin/env python3
"""Dispatch admitted Gateway Apply requests as independent workflow runs.

The queue-drain workflow must not wait for target Apply execution. Each child
workflow has its own target-scoped concurrency group and owns its request lease.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.parse
from typing import Any, Callable

APPLY_WORKFLOW = "gateway-inbox-apply.yml"
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
POSITIVE_INTEGER_RE = re.compile(r"^[1-9][0-9]{0,17}$")


def _positive_integer(value: Any, field: str) -> str:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a positive integer")
    rendered = str(value)
    if not POSITIVE_INTEGER_RE.fullmatch(rendered):
        raise ValueError(f"{field} must be a positive integer")
    return rendered


def build_dispatch_payload(request: dict[str, Any]) -> dict[str, Any]:
    """Build the exact workflow_dispatch envelope from an admitted queue item."""
    if not isinstance(request, dict):
        raise ValueError("queue item must be an object")

    issue_number = _positive_integer(request.get("issue_number"), "issue_number")
    actor_id = _positive_integer(request.get("actor_id"), "actor_id")

    request_id = request.get("request_id")
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise ValueError("request_id is invalid")

    request_digest = request.get("request_digest")
    if not isinstance(request_digest, str) or not DIGEST_RE.fullmatch(request_digest):
        raise ValueError("request_digest is invalid")

    repository = request.get("repository")
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        raise ValueError("repository is invalid")

    preview_run_url = request.get("preview_run_url")
    if not isinstance(preview_run_url, str):
        raise ValueError("preview_run_url is invalid")
    preview_url = urllib.parse.urlparse(preview_run_url)
    if (
        preview_url.scheme != "https"
        or preview_url.netloc != "github.com"
        or preview_url.query
        or preview_url.fragment
        or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[1-9][0-9]{0,17}", preview_url.path)
    ):
        raise ValueError("preview_run_url is invalid")

    gateway_sha = request.get("gateway_sha")
    if not isinstance(gateway_sha, str) or not SHA_RE.fullmatch(gateway_sha):
        raise ValueError("gateway_sha is invalid")

    queue_attempt = _positive_integer(request.get("queue_attempt") or 1, "queue_attempt")
    queue_run_id = _positive_integer(request.get("queue_run_id"), "queue_run_id")
    idempotency_key = request.get("idempotency_key") or ""
    operation = request.get("operation") or ""
    if not isinstance(idempotency_key, str) or len(idempotency_key) > 255:
        raise ValueError("idempotency_key is invalid")
    if not isinstance(operation, str) or len(operation) > 128:
        raise ValueError("operation is invalid")

    return {
        "ref": "main",
        "inputs": {
            "issue_number": issue_number,
            "request_id": request_id,
            "request_digest": request_digest,
            "actor_id": actor_id,
            "repository": repository,
            "idempotency_key": idempotency_key,
            "operation": operation,
            "queue_attempt": queue_attempt,
            "queue_run_id": queue_run_id,
            "preview_run_url": preview_run_url,
            "gateway_sha": gateway_sha,
        },
    }


def dispatch_requests(
    queue: list[dict[str, Any]],
    gateway_repository: str,
    runner: Callable[..., Any] = subprocess.run,
) -> tuple[list[str], list[dict[str, str]]]:
    """Dispatch each admitted request without waiting for child execution."""
    if not isinstance(gateway_repository, str) or not REPOSITORY_RE.fullmatch(gateway_repository):
        raise ValueError("gateway_repository is invalid")
    if not isinstance(queue, list):
        raise ValueError("queue must be an array")

    accepted: list[str] = []
    failures: list[dict[str, str]] = []
    endpoint = (
        f"repos/{gateway_repository}/actions/workflows/{APPLY_WORKFLOW}/dispatches"
    )

    for request in queue:
        request_id = request.get("request_id", "") if isinstance(request, dict) else ""
        try:
            payload = build_dispatch_payload(request)
        except ValueError as exc:
            failures.append({
                "request_id": str(request_id)[:128],
                "error": str(exc),
            })
            continue

        command = ["gh", "api", "--method", "POST", "--input", "-", endpoint]
        result = runner(
            command,
            input=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            text=True,
            capture_output=True,
            check=False,
        )
        if getattr(result, "returncode", 1) == 0:
            accepted.append(payload["inputs"]["request_id"])
        else:
            failures.append({
                "request_id": payload["inputs"]["request_id"],
                "error": "workflow_dispatch was not accepted",
            })

    return accepted, failures


def main() -> int:
    try:
        queue = json.loads(os.environ.get("QUEUE", "[]"))
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        accepted, failures = dispatch_requests(queue, repository)
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"::error::Queue Apply dispatch input rejected: {exc}", file=sys.stderr)
        return 1

    print(f"Accepted asynchronous Apply dispatches: {len(accepted)}")
    for request_id in accepted:
        print(f"Dispatched request: {request_id}")
    for failure in failures:
        print(
            f"::error::Apply dispatch failed for {failure['request_id']}: {failure['error']}",
            file=sys.stderr,
        )

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write("### Asynchronous Apply dispatch\n")
            summary.write(f"- Accepted: {len(accepted)}\n")
            summary.write(f"- Failed: {len(failures)}\n")
            for request_id in accepted:
                summary.write(f"- Dispatched: `{request_id}`\n")
            for failure in failures:
                summary.write(f"- Not dispatched: `{failure['request_id']}` ({failure['error']})\n")

    try:
        deferred_ids = json.loads(os.environ.get("DEFERRED_REQUEST_IDS", "[]"))
    except json.JSONDecodeError:
        deferred_ids = []
    if not isinstance(deferred_ids, list) or any(not isinstance(value, str) for value in deferred_ids):
        deferred_ids = []
    batch_summary = {
        "selected": [str(item.get("request_id", ""))[:128] for item in queue if isinstance(item, dict)],
        "dispatched": accepted,
        "failed": [item["request_id"] for item in failures],
        "deferred": [value[:128] for value in deferred_ids],
    }
    print("Queue Apply batch summary: " + json.dumps(batch_summary, sort_keys=True))
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write("\\n### Queue batch request IDs\\n")
            for key in ("selected", "dispatched", "failed", "deferred"):
                values = ", ".join("`" + value + "`" for value in batch_summary[key]) or "none"
                summary.write("- " + key.title() + ": " + values + "\\n")

    if failures:
        print(
            "::warning::One or more requests were not dispatched; "
            "the per-request outcomes are recorded and the queue continuation must still run.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
