"""Reconcile Gateway Inbox request Issues onto the canonical label."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

API = "https://api.github.com"
REQUEST_MARKER = "gateway-request:v1"
CANONICAL_LABEL = "gateway-request"
LEGACY_LABELS = {"Gateway Request", "gateway request"}


def canonical_request_labels(labels: list[dict[str, Any]]) -> list[str]:
    """Preserve unrelated labels, remove legacy variants, and add canonical once."""
    names: list[str] = []
    seen: set[str] = set()
    for item in labels:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name:
            continue
        if name in LEGACY_LABELS:
            continue
        if name not in seen:
            names.append(name)
            seen.add(name)
    if CANONICAL_LABEL not in seen:
        names.append(CANONICAL_LABEL)
    return names


def _api(token: str, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-label-reconciler",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise RuntimeError("GitHub Issue response exceeded the bounded size")
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        # Do not log response bodies: request Issues can contain operational data.
        raise RuntimeError(f"GitHub API {method} failed with HTTP {exc.code}") from None


def reconcile_request_issue(token: str, repository: str, issue_number: int) -> list[str]:
    issue = _api(token, "GET", f"/repos/{repository}/issues/{issue_number}")
    if not isinstance(issue, dict) or "pull_request" in issue:
        raise ValueError("source is not a GitHub Issue")
    body = issue.get("body")
    if not isinstance(body, str) or not body.startswith(REQUEST_MARKER + "\n"):
        raise ValueError("Issue does not contain a canonical Gateway request envelope")
    labels = issue.get("labels")
    if not isinstance(labels, list):
        raise ValueError("Issue label inventory is incomplete")
    desired = canonical_request_labels(labels)
    current = [item.get("name") for item in labels if isinstance(item, dict)]
    if current != desired:
        _api(token, "PATCH", f"/repos/{repository}/issues/{issue_number}", {"labels": desired})
    verified = _api(token, "GET", f"/repos/{repository}/issues/{issue_number}")
    verified_labels = verified.get("labels") if isinstance(verified, dict) else None
    verified_names = [item.get("name") for item in verified_labels or [] if isinstance(item, dict)]
    if CANONICAL_LABEL not in verified_names or any(name in LEGACY_LABELS for name in verified_names):
        raise RuntimeError("Gateway request label read-back did not match the canonical contract")
    if set(verified_names) != set(desired):
        raise RuntimeError("Gateway request label read-back lost or changed unrelated labels")
    return verified_names


def main() -> int:
    token = os.environ.get("GH_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    issue_number = os.environ.get("ISSUE_NUMBER", "")
    if not token or "/" not in repository or not issue_number.isdigit():
        raise SystemExit("Required GitHub request-label reconciliation context is missing")
    reconcile_request_issue(token, repository, int(issue_number))
    print("Gateway request labels verified against the canonical taxonomy.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
