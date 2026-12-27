"""Enforce eligibility for reserved Gateway Inbox and batch labels."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import json
import os
import urllib.error
import urllib.request
from typing import Any

from gateway.batch_request import BATCH_MARKER, BatchRequestError, parse_batch_body

API = "https://api.github.com"
REQUEST_MARKER = "gateway-request:v1"
REQUEST_LABEL = "gateway-request"
BATCH_LABEL = "gateway-batch"


def has_gateway_request_envelope(body: object) -> bool:
    """Return true only for an Issue body beginning with the exact request marker."""
    return isinstance(body, str) and body.startswith(REQUEST_MARKER + "\n")


def has_gateway_batch_envelope(body: object) -> bool:
    """Return true only for a structurally valid, digest-bound read-only batch."""
    if not isinstance(body, str) or not body.startswith(BATCH_MARKER + "\n"):
        return False
    try:
        parse_batch_body(body)
    except (BatchRequestError, TypeError, ValueError):
        return False
    return True


def should_retain_request_label(body: object, *, is_pull_request: bool = False) -> bool:
    """The request label belongs only to v1 request Issues, never PRs."""
    return not is_pull_request and has_gateway_request_envelope(body)


def should_retain_batch_label(body: object, *, is_pull_request: bool = False) -> bool:
    """The batch label belongs only to valid v1 batch Issues, never PRs."""
    return not is_pull_request and has_gateway_batch_envelope(body)


def labels_without_request_label(labels: list[dict[str, Any]]) -> list[str]:
    """Compatibility helper: remove only gateway-request, preserving all other labels."""
    return labels_without_reserved_labels(labels, {REQUEST_LABEL})


def labels_without_reserved_labels(
    labels: list[dict[str, Any]], reserved_to_remove: set[str]
) -> list[str]:
    """Remove only selected reserved labels, preserving unrelated labels and order."""
    names: list[str] = []
    for item in labels:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError("Issue label inventory is incomplete")
        name = item["name"]
        if name not in reserved_to_remove:
            names.append(name)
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
            "User-Agent": "github-agent-gateway-inbox-label-policy",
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
        # Never log Issue bodies or API response bodies.
        raise RuntimeError(f"GitHub API {method} failed with HTTP {exc.code}") from None


def enforce_issue_label(token: str, repository: str, issue_number: int) -> bool:
    """Remove ineligible reserved labels and verify unrelated labels survive."""
    issue = _api(token, "GET", f"/repos/{repository}/issues/{issue_number}")
    if not isinstance(issue, dict):
        raise ValueError("GitHub returned an invalid Issue payload")
    labels = issue.get("labels")
    if not isinstance(labels, list):
        raise ValueError("Issue label inventory is incomplete")
    current = [item.get("name") for item in labels if isinstance(item, dict)]
    is_pull_request = "pull_request" in issue
    remove: set[str] = set()
    if REQUEST_LABEL in current and not should_retain_request_label(
        issue.get("body"), is_pull_request=is_pull_request
    ):
        remove.add(REQUEST_LABEL)
    if BATCH_LABEL in current and not should_retain_batch_label(
        issue.get("body"), is_pull_request=is_pull_request
    ):
        remove.add(BATCH_LABEL)
    if not remove:
        return False

    desired = labels_without_reserved_labels(labels, remove)
    _api(token, "PATCH", f"/repos/{repository}/issues/{issue_number}", {"labels": desired})
    verified = _api(token, "GET", f"/repos/{repository}/issues/{issue_number}")
    verified_labels = verified.get("labels") if isinstance(verified, dict) else None
    if not isinstance(verified_labels, list):
        raise RuntimeError("Issue label read-back was incomplete")
    verified_names = [item.get("name") for item in verified_labels if isinstance(item, dict)]
    if remove.intersection(verified_names) or set(verified_names) != set(desired):
        raise RuntimeError("Gateway Inbox label policy read-back failed")
    return True


def main() -> int:
    token = os.environ.get("GH_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    issue_number = os.environ.get("ISSUE_NUMBER", "")
    if not token or "/" not in repository or not issue_number.isdigit():
        raise SystemExit("Required Gateway Inbox label-policy context is missing")
    changed = enforce_issue_label(token, repository, int(issue_number))
    print("Removed an ineligible Gateway Inbox label." if changed else "Gateway Inbox label policy is satisfied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
