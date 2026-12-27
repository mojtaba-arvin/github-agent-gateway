#!/usr/bin/env python3
"""Build a canonical Gateway Batch v1 Issue title and body from subrequests JSON."""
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


def build_batch_issue(batch_id: str, subrequests: list[dict], created_at: str | None = None) -> tuple[str, str]:
    if created_at is None:
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    body = build_batch_body({
        "schema_version": 1,
        "batch_id": batch_id,
        "created_at": created_at,
        "subrequests": subrequests,
    })
    batch = parse_batch_body(body)
    title = f"[Gateway Batch] {batch.batch_id} — {len(batch.subrequests)} read-only requests"
    return title, body


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", required=True, help="Unique gateway-batch-YYYYMMDD-<8-24 lowercase chars> identifier")
    parser.add_argument("--input", required=True, help="JSON file containing an array of {request, idempotency_key} subrequests")
    parser.add_argument("--created-at", help="ISO-8601 timestamp with timezone; defaults to current UTC")
    args = parser.parse_args()
    try:
        raw = strict_json_loads(Path(args.input).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise SystemExit(f"Cannot read subrequests JSON: {exc}") from None
    if not isinstance(raw, list):
        raise SystemExit("Input JSON must be an array of subrequest objects")
    try:
        title, body = build_batch_issue(args.batch_id, raw, args.created_at)
    except Exception as exc:
        raise SystemExit(f"Invalid Gateway Batch v1 input: {exc}") from None
    print(title)
    print()
    print(body)
    print()
    print("Admission note: every target must be public and present in the verified Gateway App installation inventory.")
    print("This command only builds an Issue envelope; it does not create an Issue or apply the gateway-batch label.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
