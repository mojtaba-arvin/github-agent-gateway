"""Remove obsolete manual-review metadata from finalized Gateway receipts."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
LABEL = "gateway-reconciliation-required"
MAX_ISSUES = 1000


def request(token: str, method: str, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "gateway-finalized-receipt-cleanup",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API {method} {path} failed: HTTP {exc.code}: {detail}") from exc


def patch_for_issue(issue: dict) -> dict | None:
    """Return a minimal metadata patch; preserve unrelated labels and close reason."""
    if issue.get("state") != "closed" or "pull_request" in issue:
        return None
    labels = [
        item.get("name")
        for item in issue.get("labels", [])
        if isinstance(item, dict) and isinstance(item.get("name"), str)
        and item.get("name") != LABEL
    ]
    assignees = issue.get("assignees") or []
    if not any(item.get("name") == LABEL for item in issue.get("labels", []) if isinstance(item, dict)) and not assignees:
        return None
    return {"labels": labels, "assignees": []}


def list_legacy_receipts(token: str, owner: str, name: str) -> list[dict]:
    found: list[dict] = []
    query = urllib.parse.urlencode({"state": "closed", "labels": LABEL, "per_page": 100})
    for page in range(1, 11):
        items = request(token, "GET", f"/repos/{owner}/{name}/issues?{query}&page={page}") or []
        found.extend(item for item in items if isinstance(item, dict))
        if len(found) > MAX_ISSUES:
            raise RuntimeError(f"legacy receipt inventory exceeded the safety limit ({MAX_ISSUES})")
        if len(items) < 100:
            return found
    raise RuntimeError("legacy receipt inventory exceeded the 10-page completeness bound")


def main() -> int:
    token = os.environ.get("GH_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    mode = os.environ.get("CLEANUP_MODE", "preview")
    if not token or repository.count("/") != 1 or mode not in {"preview", "apply"}:
        raise SystemExit("GH_TOKEN, GITHUB_REPOSITORY, and CLEANUP_MODE=preview|apply are required")
    owner, name = repository.split("/", 1)
    issues = list_legacy_receipts(token, owner, name)
    changed = 0
    for issue in issues:
        patch = patch_for_issue(issue)
        if patch is None:
            continue
        number = issue["number"]
        if mode == "preview":
            print(f"PREVIEW #{number}: remove {LABEL}; clear {len(issue.get('assignees') or [])} assignee(s)")
            continue
        updated = request(token, "PATCH", f"/repos/{owner}/{name}/issues/{number}", patch)
        if updated.get("state") != "closed" or updated.get("assignees") or any(
            item.get("name") == LABEL for item in updated.get("labels", [])
        ):
            raise RuntimeError(f"postcondition failed for closed receipt #{number}")
        changed += 1
        print(f"CLEANED #{number}")
    print(f"mode={mode} inventoried={len(issues)} cleaned={changed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
