"""Run exact result-event reconciliation or a scheduled manual-review sweep."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.process_gateway_queue import main as queue_main


def trusted_result_issue_number(event: dict) -> int | None:
    comment = event.get("comment") or {}
    issue = event.get("issue") or {}
    if (
        (comment.get("user") or {}).get("login") not in {"github-actions[bot]", "mojtaba-repository-automation[bot]"}
        or not str(comment.get("body") or "").startswith("gateway-result:v1")
        or "pull_request" in issue
        or type(issue.get("number")) is not int
        or issue["number"] <= 0
    ):
        return None
    return issue["number"]


def main() -> int:
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    scan_mode = "manual_review"
    if event_name == "issue_comment":
        event_path = os.environ.get("GITHUB_EVENT_PATH", "")
        if not event_path:
            raise SystemExit("issue_comment event path is missing")
        with open(event_path, encoding="utf-8") as handle:
            event = json.load(handle)
        issue_number = trusted_result_issue_number(event)
        if issue_number is None:
            print("Gateway result event ignored: not an exact trusted bot-authored result comment.")
            return 0
        os.environ["GATEWAY_RECONCILE_ISSUE_NUMBER"] = str(issue_number)
        os.environ.pop("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER", None)
        scan_mode = "targeted_reconcile"
    elif event_name in {"schedule", "workflow_dispatch"}:
        os.environ.pop("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER", None)
        os.environ.pop("GATEWAY_RECONCILE_ISSUE_NUMBER", None)
    else:
        print("Gateway result reconciliation ignored: unsupported event.")
        return 0

    os.environ["QUEUE_SCAN_MODE"] = scan_mode
    return queue_main()


if __name__ == "__main__":
    raise SystemExit(main())
