#!/usr/bin/env python3
"""Drain one durable Gateway Batch Issue without blind dispatch replay."""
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

from gateway.batch_lifecycle import (
    BATCH_STATE_MARKER,
    authorize_batch_dispatch,
    mark_batch_dispatch_ambiguous,
    parse_batch_state,
    render_batch_state,
)
from gateway.batch_request import GatewayBatch, parse_batch_body


API = "https://api.github.com"
BATCH_REQUEST_MARKER = "gateway-batch:v1"
TRUSTED_STATE_AUTHORS = {"github-actions[bot]", "mojtaba-repository-automation[bot]"}
APPLY_WORKFLOW = "gateway-inbox-batch-apply.yml"


class QueueError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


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
            "User-Agent": "github-agent-gateway-batch-queue",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise QueueError("GitHub API response exceeded the queue size bound")
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        raise QueueError(f"GitHub API rejected the batch queue operation with HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
        raise QueueError("GitHub API batch queue operation has an ambiguous outcome") from None


def has_batch_label(issue: dict) -> bool:
    labels = issue.get("labels")
    if not isinstance(labels, list):
        raise QueueError("Gateway batch Issue label inventory is incomplete")
    return any(isinstance(label, dict) and label.get("name") == "gateway-batch" for label in labels)


def list_open_batch_issues(token: str, repository: str) -> list[dict]:
    """Read open batch candidates without relying on the eventually consistent label index.

    The trusted append-only admission marker is the authorization to dispatch. The
    discovery label remains useful for operators, but a newly admitted Issue must
    not be delayed merely because GitHub's label-filtered listing has not caught up.
    """
    issues = []
    for page in range(1, 21):
        payload = api(
            token, "GET",
            f"/repos/{repository}/issues?state=open&sort=created&direction=asc&per_page=100&page={page}",
        )
        if not isinstance(payload, list) or len(payload) > 100 or any(not isinstance(item, dict) for item in payload):
            raise QueueError("Gateway batch Issue inventory is incomplete")
        for item in payload:
            if "pull_request" in item:
                continue
            body = item.get("body")
            if has_batch_label(item) or (isinstance(body, str) and body.startswith(BATCH_REQUEST_MARKER + "\n")):
                issues.append(item)
        if len(payload) < 100:
            return issues
    raise QueueError("Gateway batch Issue inventory exceeds the bounded scan")


def list_comments(token: str, repository: str, issue_number: int) -> list[dict]:
    comments = []
    for page in range(1, 21):
        payload = api(token, "GET", f"/repos/{repository}/issues/{issue_number}/comments?per_page=100&page={page}")
        if not isinstance(payload, list) or len(payload) > 100:
            raise QueueError("Gateway batch state history is incomplete")
        comments.extend(payload)
        if len(payload) < 100:
            return comments
    raise QueueError("Gateway batch state history exceeds the bounded scan")


def latest_state(comments: list[dict], issue_number: int, body: str):
    batch = parse_batch_body(body)
    states = []
    for comment in comments:
        if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
            raise QueueError("Gateway batch comment inventory is malformed")
        author = comment.get("user")
        login = author.get("login") if isinstance(author, dict) else None
        if login not in TRUSTED_STATE_AUTHORS or not comment["body"].startswith(BATCH_STATE_MARKER):
            continue
        try:
            state = parse_batch_state(comment["body"])
        except ValueError:
            raise QueueError("trusted Gateway batch state history is malformed") from None
        if (
            state.get("issue_number") != issue_number
            or state.get("batch_id") != batch.batch_id
            or state.get("manifest_digest") != batch.manifest_digest
        ):
            raise QueueError("Gateway batch state history does not match the immutable Issue manifest")
        states.append(state)
    if not states:
        return None
    return states[-1]


def append_state(token: str, repository: str, issue_number: int, state: dict) -> None:
    marker = render_batch_state(state)
    created = api(token, "POST", f"/repos/{repository}/issues/{issue_number}/comments", {"body": marker})
    comment_id = created.get("id") if isinstance(created, dict) else None
    if type(comment_id) is not int or comment_id <= 0:
        raise QueueError("Gateway batch state write did not return a durable comment identity")
    readback = api(token, "GET", f"/repos/{repository}/issues/comments/{comment_id}")
    author = readback.get("user") if isinstance(readback, dict) else None
    if (
        not isinstance(readback, dict)
        or readback.get("body") != marker
        or not isinstance(author, dict)
        or author.get("login") not in TRUSTED_STATE_AUTHORS
    ):
        raise QueueError("Gateway batch state write failed exact read-back verification")


def dispatch_batch(token: str, repository: str, state: dict) -> None:
    inputs = {
        "issue_number": str(state["issue_number"]),
        "batch_id": state["batch_id"],
        "manifest_digest": state["manifest_digest"],
        "dispatch_key": state["dispatch_key"],
    }
    api(
        token,
        "POST",
        f"/repos/{repository}/actions/workflows/{APPLY_WORKFLOW}/dispatches",
        {"ref": "main", "inputs": inputs},
    )


def reconcile_authorized_dispatch(token: str, repository: str, issue: dict, state: dict) -> dict:
    """Read back the exact workflow_dispatch run; never replay an uncertain intent."""
    expected_title = f"Gateway Batch Apply {state['batch_id']} {state['dispatch_key']}"
    payload = api(token, "GET", f"/repos/{repository}/actions/runs?event=workflow_dispatch&branch=main&per_page=100")
    runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
    if not isinstance(runs, list) or len(runs) > 100:
        raise QueueError("Gateway batch workflow-run inventory is incomplete")
    matches = [
        run for run in runs
        if isinstance(run, dict)
        and run.get("path") == f".github/workflows/{APPLY_WORKFLOW}"
        and run.get("display_title") == expected_title
        and run.get("head_branch") == "main"
    ]
    if len(matches) == 1:
        if matches[0].get("status") in {"queued", "in_progress", "waiting"}:
            return state
        ambiguous = mark_batch_dispatch_ambiguous(
            state, batch_digest=state["manifest_digest"], dispatch_key=state["dispatch_key"]
        )
        append_state(token, repository, issue["number"], ambiguous)
        return ambiguous
    if len(matches) > 1:
        ambiguous = mark_batch_dispatch_ambiguous(
            state, batch_digest=state["manifest_digest"], dispatch_key=state["dispatch_key"]
        )
        append_state(token, repository, issue["number"], ambiguous)
        return ambiguous
    authorized_at = state.get("dispatch_authorized_at", "")
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(authorized_at.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        age = timedelta(minutes=11)
    if age > timedelta(minutes=10):
        ambiguous = mark_batch_dispatch_ambiguous(
            state, batch_digest=state["manifest_digest"], dispatch_key=state["dispatch_key"]
        )
        append_state(token, repository, issue["number"], ambiguous)
        return ambiguous
    return state


MAX_PARALLEL_EXPERIMENT_BATCHES = 4
MAX_PARALLEL_EXPERIMENT_TARGET_SLOTS = 20
PARALLEL_EXPERIMENT_PROFILE = "parallel-experiment"


def is_active_batch_state(state: dict[str, Any]) -> bool:
    """Nonterminal batches reserve worker capacity and every target in their manifest."""
    return state.get("status") in {"dispatching", "running", "manual_review"}


def _batch_targets(batch: GatewayBatch) -> set[str]:
    return {group.repository.casefold() for group in batch.target_groups()}


def _batch_worker_slots(batch: GatewayBatch) -> int:
    """Count bounded in-process target slots, not only matrix runner jobs."""
    return batch.effective_target_slots


def select_dispatchable_batches(active_entries, pending_entries):
    """Select FIFO batches without overlapping target reservations or exceeding the experiment cap.

    The default serial profile preserves the single-active-batch behavior. Parallel
    dispatch is opt-in and limited to four batches / twenty aggregate target slots.
    """
    if any(state.get("status") == "manual_review" for _, state, _ in active_entries):
        return [], "MANUAL_REVIEW"
    if any(
        state.get("status") == "dispatching" and state.get("dispatch_outcome") != "authorized"
        for _, state, _ in active_entries
    ):
        return [], "UNRESOLVED_DISPATCH_STATE"
    if active_entries and any(
        batch.concurrency_profile != PARALLEL_EXPERIMENT_PROFILE
        for _, _, batch in active_entries
    ):
        return [], "ACTIVE_SERIAL_BATCH"

    if not pending_entries:
        return [], "ACTIVE_BATCHES_IN_PROGRESS" if active_entries else "NO_PENDING_BATCH"

    if not active_entries and pending_entries[0][2].concurrency_profile == "serial":
        return [pending_entries[0]], None

    if any(batch.concurrency_profile != PARALLEL_EXPERIMENT_PROFILE
           for _, _, batch in pending_entries[:1]):
        return [], "MIXED_CONCURRENCY_PROFILE"

    reserved_targets = set()
    active_target_slots = 0
    for _, _, batch in active_entries:
        reserved_targets.update(_batch_targets(batch))
        active_target_slots += _batch_worker_slots(batch)

    selected = []
    for entry in pending_entries:
        issue, state, batch = entry
        if batch.concurrency_profile != PARALLEL_EXPERIMENT_PROFILE:
            break
        if len(active_entries) + len(selected) >= MAX_PARALLEL_EXPERIMENT_BATCHES:
            break
        slots = _batch_worker_slots(batch)
        if active_target_slots + slots > MAX_PARALLEL_EXPERIMENT_TARGET_SLOTS:
            break
        targets = _batch_targets(batch)
        if targets & reserved_targets:
            return selected, "TARGET_RESERVATION_CONFLICT"
        selected.append(entry)
        reserved_targets.update(targets)
        active_target_slots += slots
    return selected, None if selected else "NO_PARALLEL_CAPACITY"


def main() -> int:
    token = os.environ.get("GH_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or "/" not in repository:
        raise SystemExit("Gateway batch queue credentials are incomplete")
    try:
        issues = list_open_batch_issues(token, repository)
        entries = []
        for issue in issues:
            number = issue.get("number")
            body = issue.get("body")
            if type(number) is not int or not isinstance(body, str):
                raise QueueError("Gateway batch Issue identity is incomplete")
            labeled = has_batch_label(issue)
            if not body.startswith(BATCH_REQUEST_MARKER + "\n"):
                if labeled:
                    raise QueueError("a gateway-batch labeled Issue has no immutable batch envelope")
                continue
            try:
                batch = parse_batch_body(body)
            except (ValueError, TypeError):
                if labeled:
                    raise
                continue
            comments = list_comments(token, repository, number)
            state = latest_state(comments, number, body)
            if state is None:
                if labeled:
                    raise QueueError("a gateway-batch labeled Issue has no trusted durable state marker")
                continue
            if is_active_batch_state(state) and state.get("dispatch_outcome") == "authorized" and state.get("status") == "dispatching":
                state = reconcile_authorized_dispatch(token, repository, issue, state)
            entries.append((issue, state, batch))

        active = [entry for entry in entries if is_active_batch_state(entry[1])]
        pending = [
            entry for entry in entries
            if entry[1].get("status") == "pending" and entry[1].get("dispatch_outcome") == "not_started"
        ]
        selected, blocked_reason = select_dispatchable_batches(active, pending)
        if not selected:
            if active:
                print(json.dumps({
                    "status": "BLOCKED_BY_ACTIVE_BATCH",
                    "reason": blocked_reason or "ACTIVE_CAPACITY",
                    "active_batches": [
                        {"issue_number": issue["number"], "batch_id": state["batch_id"], "state": state["status"]}
                        for issue, state, _ in active
                    ],
                }, sort_keys=True))
            else:
                print(json.dumps({"status": "NO_PENDING_BATCH"}, sort_keys=True))
            return 0

        dispatches = []
        for issue, state, batch in selected:
            dispatch_key = f'{state["batch_id"]}:dispatch:{int(state.get("dispatch_attempt", 0)) + 1}'
            authorized = authorize_batch_dispatch(
                state,
                batch_digest=state["manifest_digest"],
                dispatch_key=dispatch_key,
                now=now_iso(),
            )
            append_state(token, repository, issue["number"], authorized)
            try:
                dispatch_batch(token, repository, authorized)
            except QueueError:
                # A timeout can follow a successful workflow_dispatch. Quarantine only
                # this exact intent; never replay it or dispatch later pending batches.
                ambiguous = mark_batch_dispatch_ambiguous(
                    authorized,
                    batch_digest=authorized["manifest_digest"],
                    dispatch_key=authorized["dispatch_key"],
                )
                append_state(token, repository, issue["number"], ambiguous)
                raise
            dispatches.append({
                "issue_number": issue["number"],
                "batch_id": authorized["batch_id"],
                "dispatch_key": authorized["dispatch_key"],
                "subrequest_count": len(authorized["subrequests"]),
                "worker_count": batch.worker_count,
                "target_concurrency": batch.target_concurrency,
                "effective_target_slots": batch.effective_target_slots,
                "concurrency_profile": batch.concurrency_profile,
            })
        print(json.dumps({
            "status": "BATCH_DISPATCHES_ACCEPTED" if len(dispatches) > 1 else "BATCH_DISPATCH_ACCEPTED",
            "dispatches": dispatches,
            "active_batch_count": len(active) + len(dispatches),
            "aggregate_target_slots": sum(_batch_worker_slots(batch) for _, _, batch in active)
                + sum(_batch_worker_slots(batch) for _, _, batch in selected),
            "blocked_reason": blocked_reason,
        }, sort_keys=True))
        return 0
    except (QueueError, ValueError, TypeError, OSError):
        print("GATEWAY_BATCH_QUEUE_FAILED_CLOSED")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
