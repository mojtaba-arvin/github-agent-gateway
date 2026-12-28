#!/usr/bin/env python3
"""Build a canonical Gateway Batch v1 Issue title and body from repository names."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.batch_request import build_batch_body, parse_batch_body
from gateway.task import strict_json_loads


def build_batch_issue(
    batch_id: str,
    repositories: list[str],
    created_at: str | None = None,
    worker_count: int | None = None,
    target_concurrency: int | None = None,
    concurrency_profile: str | None = None,
) -> tuple[str, str]:
    if not isinstance(repositories, list) or not repositories or len(repositories) > 100:
        raise ValueError("repositories must contain between 1 and 100 entries")
    if any(not isinstance(repository, str) for repository in repositories):
        raise ValueError("input must be a JSON array of repository full names")
    if created_at is None:
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    subrequests = []
    for index, repository in enumerate(repositories, start=1):
        suffix = f"{index:03d}"
        subrequests.append({
            "request": {
                "schema_version": 1,
                "request_id": f"{batch_id}-{suffix}",
                "operation": "rest.repository.metadata.get",
                "target": {"repository": repository},
                "params": {},
            },
            "idempotency_key": f"{batch_id}:{suffix}",
        })
    manifest = {
        "schema_version": 1,
        "batch_id": batch_id,
        "created_at": created_at,
        "subrequests": subrequests,
    }
    if worker_count is not None:
        manifest["worker_count"] = worker_count
    if target_concurrency is not None:
        manifest["target_concurrency"] = target_concurrency
    if concurrency_profile is not None:
        manifest["concurrency_profile"] = concurrency_profile
    body = build_batch_body(manifest)
    batch = parse_batch_body(body)
    title = f"[Gateway Batch] {batch.batch_id} — {len(batch.subrequests)} read-only requests"
    return title, body


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", required=True, help="Unique gateway-batch-YYYYMMDD-<8-24 lowercase chars> identifier")
    parser.add_argument("--input", required=True, help="JSON file containing an array of public repository full names")
    parser.add_argument("--created-at", help="ISO-8601 timestamp with timezone; defaults to current UTC")
    parser.add_argument(
        "--worker-count",
        type=int,
        choices=range(1, 6),
        help="Manifest-bound worker count (1–5); omitted manifests retain the four-worker default",
    )
    parser.add_argument(
        "--target-concurrency",
        type=int,
        choices=range(1, 6),
        help="Manifest-bound maximum independent target groups executed concurrently inside each shard (1–5; default 1)",
    )
    parser.add_argument(
        "--concurrency-profile",
        choices=("serial", "parallel-experiment"),
        help="Optional queue profile; parallel-experiment is for controlled read-only cohorts only",
    )
    args = parser.parse_args()
    try:
        raw = strict_json_loads(Path(args.input).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise SystemExit(f"Cannot read repository list JSON: {exc}") from None
    if not isinstance(raw, list):
        raise SystemExit("Input JSON must be an array of repository full names")
    try:
        title, body = build_batch_issue(
            args.batch_id, raw, args.created_at, args.worker_count, args.target_concurrency, args.concurrency_profile
        )
    except Exception as exc:
        raise SystemExit(f"Invalid Gateway Batch v1 input: {exc}") from None
    print(title)
    print()
    print(body)
    print()
    print("Admission note: every target must be public and present in the verified Gateway App installation inventory.")
    print("Repeated repositories are grouped and remain sequential; independent target groups may run concurrently within each shard. This command does not create an Issue or apply labels.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
