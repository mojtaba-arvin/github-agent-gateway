#!/usr/bin/env python3
"""Check target visibility without echoing request or repository identifiers."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway.target_visibility import PrivateTargetRejected, check_target_visibility
from gateway.task import TaskError


def output(key: str, value: str) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(f"{key}={value}\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--body-file", required=True)
    parser.add_argument("--policy-file", default=".github/control-plane-policy.json")
    parser.add_argument("--actor-id", required=True, type=int)
    args = parser.parse_args()
    output("private_target", "false")
    try:
        policy = json.loads(Path(args.policy_file).read_text(encoding="utf-8"))
        body = Path(args.body_file).read_text(encoding="utf-8")
        mode = check_target_visibility(
            body,
            policy,
            args.actor_id,
            os.environ.get("GITHUB_REPOSITORY", ""),
            os.environ.get("GITHUB_TOKEN", ""),
        )
    except PrivateTargetRejected:
        output("private_target", "true")
        print("GATEWAY_PRIVATE_OR_UNVERIFIED_TARGET: rejected before App token creation", file=sys.stderr)
        return 3
    except (TaskError, OSError, ValueError, TypeError):
        # The target could not be proven safe; remove the public request rather than
        # retaining an unverified repository identifier or malformed payload.
        output("private_target", "true")
        print("GATEWAY_TARGET_PREFLIGHT_REJECTED", file=sys.stderr)
        return 2
    print("Gateway target visibility preflight passed.")
    output("public_target", str(mode == "public").lower())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
