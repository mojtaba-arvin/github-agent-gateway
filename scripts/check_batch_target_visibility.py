#!/usr/bin/env python3
"""Verify a Gateway Batch v1 against a complete public App installation inventory."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.installation_inventory import (
    InstallationInventoryError,
    fetch_public_installation_inventory,
)
from gateway.target_visibility import (
    BatchTargetNotInstalled,
    PrivateTargetRejected,
    check_batch_target_visibility,
)
from gateway.task import TaskError


def output(values: dict[str, str]) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--body-file", required=True)
    parser.add_argument("--policy-file", default=".github/control-plane-policy.json")
    parser.add_argument("--actor-id", required=True, type=int)
    parser.add_argument("--inventory-output", default="gateway-public-installation-repositories.json")
    args = parser.parse_args()

    try:
        token = os.environ.get("GATEWAY_APP_TOKEN", "")
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        policy = json.loads(Path(args.policy_file).read_text(encoding="utf-8"))
        body = Path(args.body_file).read_text(encoding="utf-8")
        inventory = fetch_public_installation_inventory(token)
        if not inventory.complete:
            raise InstallationInventoryError("App installation inventory is incomplete")
        batch = check_batch_target_visibility(
            body,
            policy,
            args.actor_id,
            repository,
            token,
            inventory.repositories,
        )
        Path(args.inventory_output).write_text(
            json.dumps(list(inventory.repositories), ensure_ascii=False, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        output({
            "batch_id": batch.batch_id,
            "manifest_digest": batch.manifest_digest,
            "subrequest_count": str(len(batch.subrequests)),
            "target_group_count": str(len(batch.target_groups())),
            "public_inventory_count": str(inventory.fetched_count),
            "public_target_count": str(len(inventory.repositories)),
        })
        print("Gateway batch public-installation and actor preflight passed.")
        return 0
    except PrivateTargetRejected:
        print("GATEWAY_BATCH_PRIVATE_OR_UNVERIFIED_TARGET", file=sys.stderr)
        return 3
    except BatchTargetNotInstalled:
        print("GATEWAY_BATCH_TARGET_NOT_INSTALLED", file=sys.stderr)
        return 2
    except (InstallationInventoryError, TaskError, OSError, ValueError, TypeError):
        print("GATEWAY_BATCH_PREFLIGHT_REJECTED", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
