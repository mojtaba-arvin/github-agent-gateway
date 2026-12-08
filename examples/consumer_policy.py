"""Example target-repository policy check, run locally before Gateway submission.

This is consumer-owned policy. The Gateway does not load or enforce this file.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from gateway.protocol import parse_protocol_payload
from gateway.task import TaskError


def validate_consumer_request(payload_text: str, policy: dict[str, Any]) -> None:
    request = parse_protocol_payload(payload_text)
    if policy.get("schema_version") != 1:
        raise TaskError("unsupported consumer policy schema_version")
    if request.repository != policy.get("repository"):
        raise TaskError("request target is not allowed by this consumer policy")
    if request.operation not in policy.get("allowed_operations", []):
        raise TaskError("operation is not allowed by this consumer policy")
    if request.operation == "rest.request":
        route = {"method": request.params.get("method"), "path": request.params.get("path")}
        if route not in policy.get("rest_allowlist", []):
            raise TaskError("REST route is not allowed by this consumer policy")
    if request.operation == "graphql.request":
        document = request.params.get("query", "")
        if document not in policy.get("graphql_documents", []):
            raise TaskError("GraphQL document is not approved by this consumer policy")
        if document.lstrip().startswith("mutation") and policy.get("allow_graphql_mutations") is not True:
            raise TaskError("GraphQL mutations are disabled by this consumer policy")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy-file", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        policy = json.loads(args.policy_file.read_text(encoding="utf-8"))
        validate_consumer_request(sys.stdin.read(), policy)
    except (OSError, ValueError, TaskError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print("Allowed by local consumer policy.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
