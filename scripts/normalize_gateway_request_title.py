#!/usr/bin/env python3
"""Normalize titles only for valid Gateway request envelopes."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.api_contract import parse_request

PREFIX = "[Gateway Request] "


def normalize_gateway_request_title(title: str, body: str) -> str | None:
    if not isinstance(body, str) or not body.startswith("gateway-request:v1"):
        return None
    try:
        request = parse_request(body)
    except Exception:
        return None
    if title.startswith(PREFIX):
        return None
    descriptor = " ".join(str(title or "").split())
    if not descriptor:
        descriptor = request.operation + " " + request.request_id
    normalized = PREFIX + descriptor
    if len(normalized) > 200:
        raise ValueError("canonical Gateway Request title exceeds 200 characters")
    return normalized


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-file", default=os.environ.get("GITHUB_EVENT_PATH", ""))
    args = parser.parse_args()
    if not args.event_file:
        raise SystemExit("GitHub issue event payload is unavailable")
    event = json.loads(Path(args.event_file).read_text(encoding="utf-8"))
    issue = event.get("issue") if isinstance(event, dict) else None
    if not isinstance(issue, dict) or "pull_request" in issue:
        return 0
    title = normalize_gateway_request_title(issue.get("title", ""), issue.get("body", ""))
    if title is None:
        print("No title normalization required.")
        return 0
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write("title=" + title + "\n")
    print("A valid Gateway request title requires canonical normalization.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
