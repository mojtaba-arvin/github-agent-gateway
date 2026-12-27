#!/usr/bin/env python3
"""Reject a reused Gateway batch ID using one exact GraphQL search window."""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gateway.batch_duplicate import BatchDuplicateCheckError, assert_unique_batch_id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--issue-number", required=True, type=int)
    args = parser.parse_args()
    try:
        assert_unique_batch_id(
            os.environ.get("GH_TOKEN", ""),
            os.environ.get("GITHUB_REPOSITORY", ""),
            args.batch_id,
            args.issue_number,
        )
    except BatchDuplicateCheckError:
        raise SystemExit("Gateway batch duplicate check failed; admission is withheld") from None
    print("Gateway batch ID is unique within the repository.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
