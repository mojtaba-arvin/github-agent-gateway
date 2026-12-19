#!/usr/bin/env python3
"""Independent, bounded watchdog for Agent Native's scheduled acceptance workflow.

The Gateway GitHub App token is scoped to the Agent Native repository. Gateway's
own GITHUB_TOKEN is used only for append-only audit comments on issue #7506.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import os
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gateway.api_usage import ApiUsageCollector, capture_api_usage, record_api_request
from gateway.api_cli import write_usage_artifact

API = "https://api.github.com"
TARGET = "mojtaba-arvin/agent-native"
GATEWAY = "mojtaba-arvin/github-agent-gateway"
TRACKING_ISSUE = 7506
NIGHTLY_WORKFLOW = "nightly-acceptance.yml"
RECOVERY_WORKFLOW = "process-recovery-preflight.yml"
SCHEDULE_HOUR_UTC = 3
SCHEDULE_MINUTE_UTC = 17
SCHEDULE_GRACE_MINUTES = 30
MAX_ATTEMPTS = 3
REQUEST_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
MARKER_RE = re.compile(r"<!-- agent-native-watchdog:v1 request_id=([A-Za-z0-9._:-]{8,128}) status=([a-z_]+) -->")


class ApiError(RuntimeError):
    def __init__(self, status: int, headers: Any, message: str):
        super().__init__(message)
        self.status = status
        self.headers = headers


def request_json(method: str, path: str, token: str, payload: dict[str, Any] | None = None, *, credential_kind: str = "installation"):
    data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    request = Request(API + path, data=data, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        **({"Content-Type": "application/json"} if data is not None else {}),
    })
    started = time.monotonic()
    try:
        with urlopen(request, timeout=25) as response:
            raw = response.read()
            record_api_request(credential_kind=credential_kind, api_family="rest", method=method,
                               endpoint=path, status_code=response.status,
                               elapsed_ms=int((time.monotonic() - started) * 1000), headers=response.headers)
            return (json.loads(raw) if raw else None), response.headers
    except HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", "replace")
        record_api_request(credential_kind=credential_kind, api_family="rest", method=method,
                           endpoint=path, status_code=exc.code,
                           elapsed_ms=int((time.monotonic() - started) * 1000), headers=exc.headers)
        raise ApiError(exc.code, exc.headers, detail) from exc
    except (TimeoutError, URLError) as exc:
        record_api_request(credential_kind=credential_kind, api_family="rest", method=method,
                           endpoint=path, status_code=None,
                           elapsed_ms=int((time.monotonic() - started) * 1000))
        raise ApiError(503, {}, type(exc).__name__) from exc


def latest_schedule_run(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    return max(runs, key=lambda item: item.get("created_at", ""), default=None)


def request_identifier(run: dict[str, Any] | None, now: datetime) -> str:
    if run is None:
        return "an-nightly-missed-" + now.strftime("%Y%m%d")
    return f"an-nightly-{run['id']}-attempt-{run.get('run_attempt', 1)}"


def decide_trigger(now: datetime, scheduled_runs: list[dict[str, Any]],
                   latest_job_count: int | None) -> tuple[str, dict[str, Any]] | None:
    """Return one recovery trigger; only zero-job startup failures or missed cron."""
    latest = latest_schedule_run(scheduled_runs)
    if latest is not None:
        conclusion = latest.get("conclusion")
        if conclusion == "startup_failure" or (conclusion == "failure" and latest_job_count == 0):
            return "startup_failure", latest
        created = datetime.fromisoformat(latest["created_at"].replace("Z", "+00:00"))
        if created.astimezone(timezone.utc).date() == now.astimezone(timezone.utc).date():
            return None

    due = now.astimezone(timezone.utc).replace(
        hour=SCHEDULE_HOUR_UTC, minute=SCHEDULE_MINUTE_UTC, second=0, microsecond=0
    ) + timedelta(minutes=SCHEDULE_GRACE_MINUTES)
    if now.astimezone(timezone.utc) >= due:
        return "missed_schedule", latest or {}
    return None


def is_transient(error: ApiError) -> bool:
    if error.status in {408, 425, 429, 500, 502, 503, 504}:
        return True
    if error.status == 403:
        return str(error.headers.get("X-RateLimit-Remaining", "")) == "0"
    return False


def retry_delay(error: ApiError, attempt: int) -> int:
    retry_after = error.headers.get("Retry-After")
    if retry_after:
        try:
            return min(120, max(1, int(retry_after)))
        except ValueError:
            try:
                target = parsedate_to_datetime(retry_after)
                return min(120, max(1, int((target - datetime.now(timezone.utc)).total_seconds())))
            except (TypeError, ValueError):
                pass
    return min(60, 2 ** (attempt - 1) * 5)


def gateway_request_correlation() -> str:
    request_id = os.environ.get("GATEWAY_REQUEST_ID", "").strip()
    if request_id and not REQUEST_RE.fullmatch(request_id):
        raise RuntimeError("Gateway request correlation ID failed validation")
    return request_id


def audit(token: str, request_id: str, status: str, message: str) -> None:
    marker = f"<!-- agent-native-watchdog:v1 request_id={request_id} status={status} -->"
    gateway_request_id = gateway_request_correlation()
    correlation = f"Gateway dispatch request: {gateway_request_id}.\n\n" if gateway_request_id else ""
    body = marker + "\n\n" + correlation + message
    request_json("POST", f"/repos/{GATEWAY}/issues/{TRACKING_ISSUE}/comments", token,
                 {"body": body}, credential_kind="job_token")


def parse_audit_states(comments: list[dict[str, Any]], request_id: str) -> list[str]:
    states: list[str] = []
    for comment in comments:
        match = MARKER_RE.search(comment.get("body") or "")
        if match and match.group(1) == request_id:
            states.append(match.group(2))
    return states


def existing_audit(token: str, request_id: str) -> list[str]:
    comments, _ = request_json(
        "GET",
        f"/repos/{GATEWAY}/issues/{TRACKING_ISSUE}/comments?per_page=100&sort=created&direction=desc",
        token,
        credential_kind="job_token",
    )
    return parse_audit_states(comments or [], request_id)


def dispatch_attempts_used(states: list[str]) -> int:
    return sum(1 for state in states if state == "attempt")


def recovery_dispatch_id(request_id: str, attempt: int) -> str:
    return f"{request_id}-recovery-{attempt}"


def matching_recovery_run(runs: list[dict[str, Any]], dispatch_id: str) -> dict[str, Any] | None:
    suffix = "/ " + dispatch_id
    matches = [
        item for item in runs
        if (item.get("display_title") or "").endswith(suffix)
    ]
    return max(matches, key=lambda item: item.get("created_at", ""), default=None)


def classify_recovery_run(run: dict[str, Any], job_count: int | None = None) -> str:
    if run.get("status") != "completed":
        return "running"
    if run.get("conclusion") == "success":
        return "success"
    if run.get("conclusion") == "startup_failure":
        return "retryable_failure"
    if run.get("conclusion") == "failure" and job_count == 0:
        return "retryable_failure"
    return "terminal_failure"


def target_default_branch(target_token: str) -> str:
    repository, _ = request_json("GET", f"/repos/{TARGET}", target_token)
    default_branch = repository.get("default_branch")
    if not isinstance(default_branch, str) or not default_branch.strip():
        raise RuntimeError("Agent Native repository metadata did not expose a default branch")
    return default_branch


def dispatch_recovery(target_token: str, request_id: str, source_sha: str, target_ref: str) -> None:
    request_json("POST", f"/repos/{TARGET}/actions/workflows/{RECOVERY_WORKFLOW}/dispatches",
                 target_token, {
                     "ref": target_ref,
                     "inputs": {
                         "recovery_request_id": request_id,
                         "source_sha": source_sha,
                     },
                 })


def _main() -> int:
    gateway_token = os.environ["GITHUB_TOKEN"]
    target_token = os.environ["TARGET_GITHUB_TOKEN"]
    now = datetime.now(timezone.utc)
    gateway_request_correlation()

    runs, _ = request_json(
        "GET",
        f"/repos/{TARGET}/actions/workflows/{NIGHTLY_WORKFLOW}/runs?event=schedule&per_page=20",
        target_token,
    )
    latest = latest_schedule_run(runs.get("workflow_runs", []))
    job_count = None
    if latest is not None and (
        latest.get("conclusion") == "startup_failure" or latest.get("conclusion") == "failure"
    ):
        jobs, _ = request_json(
            "GET", f"/repos/{TARGET}/actions/runs/{latest['id']}/jobs?per_page=100", target_token
        )
        job_count = len(jobs.get("jobs", []))

    decision = decide_trigger(now, runs.get("workflow_runs", []), job_count)
    if decision is None:
        print("No eligible Agent Native recovery trigger.")
        return 0

    reason, source_run = decision
    request_id = request_identifier(source_run if reason == "startup_failure" else None, now)
    if not REQUEST_RE.fullmatch(request_id):
        raise RuntimeError("generated recovery request identifier failed validation")

    states = existing_audit(gateway_token, request_id)
    if "terminal_failure" in states:
        print(f"Terminal dispatch failure already recorded for {request_id}; manual diagnosis is required.")
        return 1

    attempts_used = dispatch_attempts_used(states)
    recovery_runs, _ = request_json(
        "GET", f"/repos/{TARGET}/actions/workflows/{RECOVERY_WORKFLOW}/runs?per_page=100",
        target_token,
    )
    if attempts_used:
        last_dispatch_id = recovery_dispatch_id(request_id, attempts_used)
        recovery_run_inventory = recovery_runs.get("workflow_runs", [])
        observed_run = matching_recovery_run(recovery_run_inventory, last_dispatch_id)
        legacy_correlation = False
        if observed_run is None and attempts_used == 1:
            # The pre-upgrade dispatcher used request_id itself for attempt one.
            # Reconcile that exact legacy run once; all new dispatches use suffixed IDs.
            observed_run = matching_recovery_run(recovery_run_inventory, request_id)
            legacy_correlation = observed_run is not None
        if observed_run is not None:
            outcome = "running"
            job_count = None
            if observed_run.get("status") == "completed" and observed_run.get("conclusion") in {
                "startup_failure", "failure"
            }:
                jobs, _ = request_json(
                    "GET", f"/repos/{TARGET}/actions/runs/{observed_run['id']}/jobs?per_page=100",
                    target_token,
                )
                job_count = len(jobs.get("jobs", []))
            outcome = classify_recovery_run(observed_run, job_count)
            if outcome == "running":
                print(f"Recovery {last_dispatch_id} is still running; suppressing duplicate dispatch.")
                return 0
            if outcome == "success":
                if "recovery_succeeded" not in states:
                    audit(gateway_token, request_id, "recovery_succeeded",
                          f"Recovery run {observed_run['id']} completed successfully at "
                          f"{observed_run.get('head_sha', 'unknown')} (attempt {attempts_used}; "
                          f"legacy correlation={str(legacy_correlation).lower()}).")
                return 0
            if outcome == "retryable_failure":
                if "recovery_retryable_failure" not in states:
                    audit(gateway_token, request_id, "recovery_retryable_failure",
                          f"Recovery run {observed_run['id']} ended with "
                          f"{observed_run.get('conclusion')}; jobs observed: {job_count}. "
                          "A bounded retry will be considered on the next watchdog cycle.")
            else:
                if "recovery_terminal_failure" not in states:
                    audit(gateway_token, request_id, "recovery_terminal_failure",
                          f"Recovery run {observed_run['id']} ended with "
                          f"{observed_run.get('conclusion')}; jobs observed: {job_count}. "
                          "This is not classified as a transient startup failure; manual diagnosis is required.")
                return 1
        elif "accepted" in states:
            print(f"Dispatch {last_dispatch_id} was accepted but its run is not visible yet; suppressing duplicates.")
            return 0

    if attempts_used >= MAX_ATTEMPTS:
        if "recovery_terminal_failure" not in states:
            audit(gateway_token, request_id, "recovery_terminal_failure",
                  f"Recovery retry budget exhausted after {attempts_used} dispatch attempts.")
        print(f"Retry budget exhausted for {request_id}; escalation remains recorded.")
        return 1

    target_ref = target_default_branch(target_token)
    branch_path = quote(target_ref, safe="")
    branch, _ = request_json("GET", f"/repos/{TARGET}/branches/{branch_path}", target_token)
    source_sha = branch["commit"]["sha"]
    source_run_id = source_run.get("id") if source_run else "none"
    source_sha_observed = source_run.get("head_sha", "none") if source_run else "none"
    if "detected" not in states:
        audit(gateway_token, request_id, "detected",
              f"Detected {reason}. Scheduled run: {source_run_id}. Observed source SHA: {source_sha_observed}. "
              f"Recovery ref: {target_ref}; current ref SHA: {source_sha}.")
    attempt = attempts_used + 1
    dispatch_id = recovery_dispatch_id(request_id, attempt)
    audit(gateway_token, request_id, "attempt",
          f"Dispatch attempt {attempt}/{MAX_ATTEMPTS}; recovery correlation ID: {dispatch_id}. "
          "Read-only process recovery preflight only.")
    try:
        dispatch_recovery(target_token, dispatch_id, source_sha, target_ref)
        audit(gateway_token, request_id, "accepted",
              f"GitHub accepted workflow_dispatch for {RECOVERY_WORKFLOW} on {target_ref} at {source_sha}. "
              f"Correlated recovery run ID: {dispatch_id}. This is process preflight evidence only; "
              "it is not a scheduled acceptance pass.")
        print(f"Accepted recovery dispatch: {dispatch_id} ({reason})")
        return 0
    except ApiError as error:
        retryable = is_transient(error)
        audit(gateway_token, request_id, "retryable_failure" if retryable else "terminal_failure",
              f"Dispatch attempt {attempt} returned HTTP {error.status}; retryable={str(retryable).lower()}. "
              "Response details are intentionally not copied to the audit comment.")
        if not retryable or attempt == MAX_ATTEMPTS:
            return 1
        delay = retry_delay(error, attempt)
        print(f"Transient dispatch error HTTP {error.status}; retrying after {delay}s.")
        time.sleep(delay)
        return 1


def main() -> int:
    usage = ApiUsageCollector("agent_native.process_watchdog", "AGENT-NATIVE-WATCHDOG")
    try:
        with capture_api_usage(usage):
            return _main()
    finally:
        write_usage_artifact(usage)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ApiError as error:
        print(f"::error::Agent Native watchdog failed: GitHub API HTTP {error.status}", file=sys.stderr)
        raise SystemExit(1)
    except (KeyError, ValueError, RuntimeError) as error:
        print(f"::error::Agent Native watchdog failed: {type(error).__name__}", file=sys.stderr)
        raise SystemExit(1)
