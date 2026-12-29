#!/usr/bin/env python3
"""Validate and persist one Gateway Batch Issue as a durable queue entry."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import sys
import urllib.error
import urllib.request
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.batch_admission import BatchAdmissionError, admit_batch_issue
from gateway.batch_duplicate import BatchDuplicateCheckError, assert_unique_batch_id
from gateway.batch_request import BatchRequestError
from gateway.installation_inventory import InstallationInventoryError, fetch_public_installation_inventory
from gateway.target_visibility import PrivateTargetRejected
from scripts.normalize_gateway_batch_title import normalize_gateway_batch_title


API = "https://api.github.com"
LABEL = "gateway-batch"
LABEL_COLOR = "1d76db"
LABEL_DESCRIPTION = "Validated Gateway Batch v1 durable read-only request queue"


class GitHubAPIError(RuntimeError):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"GitHub API request failed with HTTP {status}")


def api(token: str, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-batch-admission",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise RuntimeError("GitHub API response exceeded the bounded size")
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        raise GitHubAPIError(exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
        raise RuntimeError("GitHub API request could not be completed") from None


def all_issue_comments(token: str, repository: str, issue_number: int) -> list[dict[str, Any]]:
    comments: list[dict[str, Any]] = []
    for page in range(1, 21):
        payload = api(token, "GET", f"/repos/{repository}/issues/{issue_number}/comments?per_page=100&page={page}")
        if not isinstance(payload, list) or len(payload) > 100:
            raise RuntimeError("Issue comment inventory is incomplete")
        comments.extend(payload)
        if len(payload) < 100:
            return comments
    raise RuntimeError("Issue comment history exceeds the bounded admission scan")


def ensure_batch_label(token: str, repository: str) -> None:
    path = f"/repos/{repository}/labels/{LABEL}"
    try:
        existing = api(token, "GET", path)
    except GitHubAPIError as exc:
        if exc.status != 404:
            raise
        try:
            api(token, "POST", f"/repos/{repository}/labels", {
                "name": LABEL,
                "color": LABEL_COLOR,
                "description": LABEL_DESCRIPTION,
            })
        except GitHubAPIError as create_error:
            if create_error.status != 422:
                raise
            existing = api(token, "GET", path)
        else:
            existing = api(token, "GET", path)
    if not isinstance(existing, dict) or existing.get("name") != LABEL:
        raise RuntimeError("Gateway batch label could not be verified")


def ensure_issue_label(token: str, repository: str, issue_number: int) -> None:
    result = api(token, "POST", f"/repos/{repository}/issues/{issue_number}/labels", {"labels": [LABEL]})
    if not isinstance(result, list) or not any(isinstance(item, dict) and item.get("name") == LABEL for item in result):
        raise RuntimeError("Gateway batch label assignment was not accepted")
    issue = api(token, "GET", f"/repos/{repository}/issues/{issue_number}")
    labels = issue.get("labels") if isinstance(issue, dict) else None
    if not isinstance(labels, list) or not any(isinstance(item, dict) and item.get("name") == LABEL for item in labels):
        raise RuntimeError("Gateway batch label read-back failed")


def persist_state_marker(
    token: str,
    repository: str,
    issue_number: int,
    marker: str,
    batch_id: str,
    manifest_digest: str,
) -> None:
    api(token, "POST", f"/repos/{repository}/issues/{issue_number}/comments", {"body": marker})
    comments = all_issue_comments(token, repository, issue_number)
    matches = [
        item for item in comments
        if isinstance(item, dict)
        and isinstance(item.get("body"), str)
        and item["body"] == marker
        and (item.get("user") or {}).get("login") in {"github-actions[bot]", "mojtaba-repository-automation[bot]"}
    ]
    if len(matches) != 1:
        raise RuntimeError("Gateway batch state marker read-back did not find exactly one trusted comment")
    from gateway.batch_lifecycle import parse_batch_state
    state = parse_batch_state(matches[0]["body"])
    if state.get("batch_id") != batch_id or state.get("manifest_digest") != manifest_digest:
        raise RuntimeError("Gateway batch state marker read-back identity mismatch")


def safe_admission_failure_category(exc: BaseException) -> str:
    """Return bounded diagnostics without exposing Issue bodies or API response data."""
    if isinstance(exc, PrivateTargetRejected):
        return "private_target"
    if isinstance(exc, BatchDuplicateCheckError):
        return "duplicate_batch_id_check"
    if isinstance(exc, InstallationInventoryError):
        return "installation_inventory"
    if isinstance(exc, BatchRequestError):
        message = str(exc)
        match = re.search(r"subrequests\[(\d+)\]", message)
        if match:
            return "batch_subrequest_validation_index_" + match.group(1)
        if "digest" in message:
            return "batch_manifest_digest"
        if "batch_id" in message:
            return "batch_id_validation"
        if "target" in message or "repository" in message:
            return "batch_target_validation"
        if "created_at" in message:
            return "batch_timestamp_validation"
        return "batch_manifest_validation"
    if isinstance(exc, BatchAdmissionError):
        cause = exc.__cause__
        return "batch_admission:" + type(cause).__name__ if cause is not None else "batch_admission"
    if isinstance(exc, GitHubAPIError):
        return f"github_api_http_{exc.status}"
    if isinstance(exc, RuntimeError):
        return "state_or_label_readback"
    if isinstance(exc, (TypeError, ValueError)):
        return "invalid_input"
    return "internal"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue-number", type=int, default=int(os.environ.get("ISSUE_NUMBER", "0") or "0"))
    parser.add_argument("--policy-file", default=".github/control-plane-policy.json")
    args = parser.parse_args()
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    gh_token = os.environ.get("GH_TOKEN", "")
    app_token = os.environ.get("GATEWAY_APP_TOKEN", "")
    gateway_sha = os.environ.get("GITHUB_SHA", "")
    try:
        admission_run_id = int(os.environ.get("GITHUB_RUN_ID", "0") or "0")
        admission_run_attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "0") or "0")
    except (TypeError, ValueError) as exc:
        raise SystemExit("Gateway batch admission workflow identity is invalid") from exc
    admission_workflow_ref = os.environ.get("GITHUB_WORKFLOW_REF", "")
    expected_workflow_ref = (
        repository + "/.github/workflows/gateway-inbox-batch-admission.yml@refs/heads/main"
    )
    if (
        "/" not in repository or not gh_token or not app_token or args.issue_number <= 0
        or admission_run_id <= 0 or admission_run_attempt <= 0
        or admission_workflow_ref != expected_workflow_ref
    ):
        raise SystemExit("Gateway batch admission context is incomplete")

    try:
        issue = api(gh_token, "GET", f"/repos/{repository}/issues/{args.issue_number}")
        if not isinstance(issue, dict) or issue.get("number") != args.issue_number:
            raise RuntimeError("GitHub returned an incomplete batch Issue identity")
        policy = json.loads(Path(args.policy_file).read_text(encoding="utf-8"))
        inventory = fetch_public_installation_inventory(app_token)
        if not inventory.complete:
            raise InstallationInventoryError("App installation inventory is incomplete")
        assert_unique_batch_id(
            gh_token,
            repository,
            __import__("gateway.batch_request", fromlist=["parse_batch_body"]).parse_batch_body(issue.get("body", "")).batch_id,
            args.issue_number,
        )
        comments = all_issue_comments(gh_token, repository, args.issue_number)
        admission = admit_batch_issue(
            issue,
            policy=policy,
            public_installation_repositories=inventory.repositories,
            gateway_repository=repository,
            app_token=app_token,
            gateway_sha=gateway_sha,
            existing_comments=comments,
            admission_run_id=admission_run_id,
            admission_run_attempt=admission_run_attempt,
            admission_workflow_ref=admission_workflow_ref,
        )
        if admission.state_created:
            persist_state_marker(
                gh_token,
                repository,
                args.issue_number,
                admission.state_marker,
                admission.batch.batch_id,
                admission.batch.manifest_digest,
            )
        ensure_batch_label(gh_token, repository)
        ensure_issue_label(gh_token, repository, args.issue_number)
        canonical_title = normalize_gateway_batch_title(issue.get("title", ""), issue.get("body", ""))
        if canonical_title:
            api(gh_token, "PATCH", f"/repos/{repository}/issues/{args.issue_number}", {"title": canonical_title})
            verified = api(gh_token, "GET", f"/repos/{repository}/issues/{args.issue_number}")
            if not isinstance(verified, dict) or verified.get("title") != canonical_title:
                raise RuntimeError("Gateway batch title read-back failed")
        print(json.dumps({
            "status": "ADMITTED",
            "batch_id": admission.batch.batch_id,
            "manifest_digest": admission.batch.manifest_digest,
            "subrequest_count": len(admission.batch.subrequests),
            "target_group_count": len(admission.batch.target_groups()),
            "state_created": admission.state_created,
            "public_inventory_count": len(inventory.repositories),
        }, sort_keys=True))
        return 0
    except PrivateTargetRejected:
        print("GATEWAY_BATCH_PRIVATE_OR_UNVERIFIED_TARGET", file=sys.stderr)
        return 3
    except (BatchAdmissionError, BatchDuplicateCheckError, InstallationInventoryError, GitHubAPIError, OSError, ValueError, TypeError, RuntimeError) as exc:
        print(
            "GATEWAY_BATCH_ADMISSION_FAILED_CLOSED:" + safe_admission_failure_category(exc),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
