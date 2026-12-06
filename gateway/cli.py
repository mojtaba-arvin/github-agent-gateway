"""Command-line entry point for repository-local task validation."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .task import Task, TaskError, strict_json_loads, validate_policy

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-body-json", default=os.environ.get("GATEWAY_TASK_BODY_JSON", ""))
    parser.add_argument("--actor-id", default=os.environ.get("GATEWAY_ACTOR_ID", ""))
    parser.add_argument("--policy", default=os.environ.get("GATEWAY_POLICY_PATH", ".github/agent-policy.json"))
    args = parser.parse_args(argv)
    try:
        if not args.actor_id.isdigit() or int(args.actor_id) <= 0:
            raise TaskError("authenticated actor ID must be a positive integer")
        if not args.task_body_json:
            raise TaskError("task body is required")
        body = strict_json_loads(args.task_body_json)
        if not isinstance(body, str):
            raise TaskError("task body binding must be a JSON string")
        policy = strict_json_loads(Path(args.policy).read_text(encoding="utf-8"))
        task = Task.parse(body)
        gateway_ref = validate_policy(policy, actor_id=int(args.actor_id), task=task)
        print(json.dumps({
            "valid": True,
            "request_id": task.request_id,
            "task_type": task.task_type,
            "ref": task.ref,
            "gateway_ref": gateway_ref,
        }, sort_keys=True))
        return 0
    except (OSError, json.JSONDecodeError, TaskError, TypeError) as exc:
        print(f"task validation failed: {exc}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
