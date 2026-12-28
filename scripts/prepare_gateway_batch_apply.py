#!/usr/bin/env python3
"""Correlate the exact batch Apply run and atomically lease its pending target groups."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import urllib.error
import urllib.request

from gateway.batch_admission import admit_batch_issue
from gateway.batch_lifecycle import (
    correlate_batch_dispatch,
    lease_all_target_groups,
    render_batch_state,
)
from gateway.installation_inventory import fetch_public_installation_inventory
from gateway.batch_sharding import build_worker_shards


API = "https://api.github.com"
TRUSTED_STATE_AUTHORS = {"github-actions[bot]", "mojtaba-repository-automation[bot]"}


def api(token: str, method: str, path: str, payload=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-batch-prepare",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise RuntimeError("Gateway API response exceeded the prepare bound")
            return json.loads(raw.decode("utf-8")) if raw else {}
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
        raise RuntimeError("Gateway batch preparation API operation failed") from None


def comments(token: str, repository: str, issue_number: int) -> list[dict]:
    result = []
    for page in range(1, 21):
        payload = api(token, "GET", f"/repos/{repository}/issues/{issue_number}/comments?per_page=100&page={page}")
        if not isinstance(payload, list) or len(payload) > 100:
            raise RuntimeError("Gateway batch state history is incomplete")
        result.extend(payload)
        if len(payload) < 100:
            return result
    raise RuntimeError("Gateway batch state history exceeds the prepare bound")


def append_state(token: str, repository: str, issue_number: int, state: dict) -> None:
    marker = render_batch_state(state)
    created = api(token, "POST", f"/repos/{repository}/issues/{issue_number}/comments", {"body": marker})
    comment_id = created.get("id") if isinstance(created, dict) else None
    if type(comment_id) is not int or comment_id <= 0:
        raise RuntimeError("Gateway batch state write returned no comment identity")
    readback = api(token, "GET", f"/repos/{repository}/issues/comments/{comment_id}")
    author = readback.get("user") if isinstance(readback, dict) else None
    if (
        not isinstance(readback, dict)
        or readback.get("body") != marker
        or not isinstance(author, dict)
        or author.get("login") not in TRUSTED_STATE_AUTHORS
    ):
        raise RuntimeError("Gateway batch state lease read-back failed")


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue-number", type=int, required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--manifest-digest", required=True)
    parser.add_argument("--dispatch-key", required=True)
    args = parser.parse_args()

    gh_token = os.environ.get("GH_TOKEN", "")
    app_token = os.environ.get("GATEWAY_APP_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    gateway_sha = os.environ.get("GITHUB_SHA", "")
    run_id = int(os.environ.get("GITHUB_RUN_ID", "0") or "0")
    run_attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "0") or "0")
    if not gh_token or not app_token or "/" not in repository or run_id <= 0 or run_attempt <= 0:
        raise SystemExit("Gateway batch prepare context is incomplete")

    issue = api(gh_token, "GET", f"/repos/{repository}/issues/{args.issue_number}")
    if not isinstance(issue, dict) or issue.get("state") != "open" or "pull_request" in issue:
        raise SystemExit("Gateway batch source Issue is not open")
    policy = json.loads(Path(".github/control-plane-policy.json").read_text(encoding="utf-8"))
    inventory = fetch_public_installation_inventory(app_token)
    if not inventory.complete:
        raise SystemExit("Gateway App public installation inventory is incomplete")
    admission = admit_batch_issue(
        issue,
        policy=policy,
        public_installation_repositories=inventory.repositories,
        gateway_repository=repository,
        app_token=app_token,
        gateway_sha=gateway_sha,
        existing_comments=comments(gh_token, repository, args.issue_number),
    )
    if admission.state_created:
        raise SystemExit("Gateway batch durable admission marker is missing")
    state = admission.state
    if (
        state.get("batch_id") != args.batch_id
        or state.get("manifest_digest") != args.manifest_digest
        or state.get("dispatch_key") != args.dispatch_key
        or state.get("dispatch_outcome") != "authorized"
        or state.get("status") != "dispatching"
    ):
        raise SystemExit("Gateway batch dispatch intent does not match the workflow inputs")

    state = correlate_batch_dispatch(
        state,
        batch_digest=args.manifest_digest,
        dispatch_key=args.dispatch_key,
        run_id=run_id,
        run_attempt=run_attempt,
    )
    now = datetime.now(timezone.utc)
    lease_until = (now + timedelta(minutes=30)).isoformat(timespec="seconds").replace("+00:00", "Z")
    now_value = now.isoformat(timespec="seconds").replace("+00:00", "Z")
    state = lease_all_target_groups(
        state,
        batch_digest=args.manifest_digest,
        dispatch_run_id=run_id,
        dispatch_run_attempt=run_attempt,
        worker_prefix=f"batch-{args.issue_number}",
        lease_until=lease_until,
        now=now_value,
    )
    append_state(gh_token, repository, args.issue_number, state)

    grouped: dict[str, dict] = {}
    for item in state["subrequests"]:
        if item.get("status") != "leased":
            continue
        target = item["repository"]
        group = grouped.setdefault(target.casefold(), {
            "repository": target,
            "owner": target.split("/", 1)[0],
            "repository_name": target.split("/", 1)[1],
            "worker_id": item["worker_id"],
            "request_ids": [],
        })
        if group["worker_id"] != item["worker_id"]:
            raise SystemExit("Gateway batch target group has conflicting worker identities")
        group["request_ids"].append(item["request_id"])
    target_groups = [
        {"target_index": index, **group}
        for index, group in enumerate(sorted(grouped.values(), key=lambda value: value["repository"].casefold()), start=1)
    ]
    if not target_groups:
        raise SystemExit("Gateway batch has no pending target groups")
    # The worker count is part of the immutable batch manifest digest. Existing
    # manifests default to four; five is an explicit, bounded experiment only.
    # Every shard token remains restricted to its own repositories, and target
    # groups remain indivisible and sequential within each worker.
    shards = build_worker_shards(target_groups, max_workers=admission.batch.worker_count)
    for shard in shards:
        shard["target_concurrency"] = admission.batch.target_concurrency
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        raise SystemExit("GITHUB_OUTPUT is unavailable")
    with open(output, "a", encoding="utf-8") as handle:
        handle.write("matrix=" + json.dumps(shards, sort_keys=True, separators=(",", ":")) + "\n")
        handle.write("target_count=" + str(len(target_groups)) + "\n")
        handle.write("shard_count=" + str(len(shards)) + "\n")
        handle.write("leased_subrequest_count=" + str(sum(len(group["request_ids"]) for group in target_groups)) + "\n")
    print(json.dumps({
        "status": "BATCH_RUN_CORRELATED_AND_LEASED",
        "batch_id": args.batch_id,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "target_count": len(target_groups),
        "shard_count": len(shards),
        "worker_count": admission.batch.worker_count,
        "target_concurrency": admission.batch.target_concurrency,
        "effective_target_slots": admission.batch.effective_target_slots,
        "subrequest_count": sum(len(group["request_ids"]) for group in target_groups),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
