#!/usr/bin/env python3
"""Validate an owner-authored, repository-local Gateway recovery Issue."""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import process_gateway_queue as queue


def parse_gateway_recovery_issue(
    token: str, owner: str, name: str, issue_number: int
) -> dict[str, Any]:
    issue, _ = queue.api(
        token, "GET", f"/repos/{owner}/{name}/issues/{issue_number}"
    )
    if (
        issue.get("number") != issue_number
        or issue.get("state") != "open"
        or isinstance(issue.get("pull_request"), dict)
        or not isinstance(issue.get("title"), str)
        or not issue["title"].startswith("[Gateway Recovery]")
    ):
        raise ValueError("source is not an open Gateway Recovery Issue")

    policy_file, _ = queue.api(
        token,
        "GET",
        f"/repos/{owner}/{name}/contents/.github/control-plane-policy.json?ref=main",
    )
    encoded_policy = policy_file.get("content") if isinstance(policy_file, dict) else None
    if not isinstance(encoded_policy, str) or policy_file.get("encoding") != "base64":
        raise ValueError("Gateway control-plane policy content is unavailable")
    policy = json.loads(base64.b64decode(encoded_policy).decode("utf-8"))
    trusted_actor_ids = policy.get("trusted_actor_ids")
    actor = issue.get("user") if isinstance(issue.get("user"), dict) else {}
    actor_id = actor.get("id")
    actor_login = actor.get("login")
    if (
        not isinstance(trusted_actor_ids, list)
        or type(actor_id) is not int
        or actor_id not in trusted_actor_ids
        or actor_login != policy.get("owner")
        or actor_login != owner
    ):
        raise ValueError("recovery Issue author is not the trusted repository owner")

    body = issue.get("body")
    if not isinstance(body, str) or not body.startswith("gateway-recovery:v1\n"):
        raise ValueError("recovery Issue body marker is missing")
    fields: dict[str, str] = {}
    for line in body.splitlines()[1:]:
        if not line.strip():
            continue
        key, separator, value = line.partition("=")
        if not separator or key not in {"run_ids", "reason", "mode"} or key in fields:
            raise ValueError("recovery Issue contains an unknown or duplicate field")
        fields[key] = value.strip()
    mode = fields.get("mode", "exact")
    if mode not in {"exact", "queue-drain"}:
        raise ValueError("recovery Issue mode must be exact or queue-drain")
    raw_ids = fields.get("run_ids")
    if not raw_ids and mode != "queue-drain":
        raise ValueError("exact recovery Issue must provide run_ids")
    parts = [part.strip() for part in raw_ids.split(",")] if raw_ids else []
    if parts and (not 1 <= len(parts) <= 5 or any(not part.isdecimal() for part in parts)):
        raise ValueError("recovery Issue must list one to five positive run IDs")
    run_ids = [int(part) for part in parts]
    if any(run_id <= 0 for run_id in run_ids) or len(set(run_ids)) != len(run_ids):
        raise ValueError("recovery Issue run IDs must be positive and unique")
    return {
        "issue_number": issue_number,
        "actor_id": actor_id,
        "mode": mode,
        "run_ids": run_ids,
        "exact_stale_run_ids": ",".join(str(run_id) for run_id in run_ids),
    }


def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GH_TOKEN", "")
    issue_number_raw = os.environ.get("GATEWAY_RECOVERY_ISSUE_NUMBER", "")
    if "/" not in repository or not token or not issue_number_raw.isdecimal():
        print("Missing recovery Issue validation environment", file=sys.stderr)
        return 2
    owner, name = repository.split("/", 1)
    try:
        result = parse_gateway_recovery_issue(token, owner, name, int(issue_number_raw))
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        print(f"Gateway recovery Issue validation failed: {exc}", file=sys.stderr)
        return 1
    output = os.environ.get("GITHUB_OUTPUT")
    line = f"exact_stale_run_ids={result['exact_stale_run_ids']}\n"
    if output:
        with Path(output).open("a", encoding="utf-8") as handle:
            handle.write(line)
    else:
        sys.stdout.write(line)
    print(
        f"Validated owner recovery Issue #{result['issue_number']} "
        f"in mode {result['mode']} for {len(result['run_ids'])} exact run IDs."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
