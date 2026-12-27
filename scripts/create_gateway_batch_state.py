#!/usr/bin/env python3
"""Create the first durable state marker for one validated Gateway Batch Issue."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.batch_lifecycle import create_batch_state, render_batch_state
from gateway.batch_request import parse_batch_body


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--body-file", required=True)
    parser.add_argument("--issue-number", required=True, type=int)
    parser.add_argument("--gateway-sha", required=True)
    parser.add_argument("--output-file", default="gateway-batch-state.txt")
    parser.add_argument("--admitted-at")
    args = parser.parse_args()
    admitted_at = args.admitted_at or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    body = Path(args.body_file).read_text(encoding="utf-8")
    batch = parse_batch_body(body)
    state = create_batch_state(
        batch,
        issue_number=args.issue_number,
        gateway_sha=args.gateway_sha,
        admitted_at=admitted_at,
    )
    marker = render_batch_state(state)
    Path(args.output_file).write_text(marker + "\n", encoding="utf-8")
    print("Created initial Gateway batch state marker.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
