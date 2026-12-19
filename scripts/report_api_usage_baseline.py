"""Aggregate sanitized API usage artifacts into a reproducible capacity baseline."""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

GROUP_FIELDS = {
    "api_family", "count", "credential_kind", "elapsed_ms", "method",
    "rate_limit_resource", "route_family", "status_class",
}
RATE_LIMIT_FIELDS = {"credential_kind", "limit", "remaining", "reset", "resource", "used"}
CREDENTIAL_KINDS = {"installation", "app_jwt", "user", "job_token", "anonymous", "unknown"}
SAFE_LABEL = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def nearest_rank(values: list[float | int], percentile: float) -> float | int | None:
    if not values:
        return None
    if not 0 < percentile <= 1:
        raise ValueError("percentile must be in (0, 1]")
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile * len(ordered)))
    return ordered[rank - 1]


def _integer(value: Any, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def load_artifact(path: str | Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise ValueError("unsupported API usage artifact schema")
    for field in ("operation", "capability_id"):
        if not isinstance(payload.get(field), str) or not SAFE_LABEL.fullmatch(payload[field]):
            raise ValueError(f"artifact {field} is missing or unsafe")
    _integer(payload.get("elapsed_ms"), "elapsed_ms")
    _integer(payload.get("request_count"), "request_count")
    groups = payload.get("groups")
    rate_limits = payload.get("rate_limits")
    if not isinstance(groups, list) or not isinstance(rate_limits, list):
        raise ValueError("artifact groups and rate_limits must be arrays")
    for group in groups:
        if not isinstance(group, dict) or set(group) - GROUP_FIELDS:
            raise ValueError("artifact contains an unsupported or unsafe group field")
        if group.get("credential_kind") not in CREDENTIAL_KINDS:
            raise ValueError("artifact contains an unsupported credential kind")
        for field in ("count", "elapsed_ms"):
            _integer(group.get(field), f"group.{field}")
        for field in ("api_family", "method", "route_family", "status_class"):
            if not isinstance(group.get(field), str) or not SAFE_LABEL.fullmatch(group[field]):
                raise ValueError(f"group.{field} is missing or unsafe")
    for snapshot in rate_limits:
        if not isinstance(snapshot, dict) or set(snapshot) - RATE_LIMIT_FIELDS:
            raise ValueError("artifact contains an unsupported or unsafe rate-limit field")
        if snapshot.get("credential_kind") not in CREDENTIAL_KINDS:
            raise ValueError("rate-limit snapshot contains an unsupported credential kind")
        if not isinstance(snapshot.get("resource"), str) or not SAFE_LABEL.fullmatch(snapshot["resource"]):
            raise ValueError("rate-limit snapshot resource is missing or unsafe")
        if snapshot.get("remaining") is not None:
            _integer(int(snapshot["remaining"]), "rate_limits.remaining")
    return payload


def summarize_artifacts(paths: list[str | Path], minimum_samples: int = 5) -> dict[str, Any]:
    if minimum_samples < 1:
        raise ValueError("minimum_samples must be at least one")
    if not paths:
        raise ValueError("at least one usage artifact is required")

    operations: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for path in paths:
        artifact = load_artifact(path)
        operations[(artifact["operation"], artifact["capability_id"])].append(artifact)

    summaries = []
    for (operation, capability_id), samples in sorted(operations.items()):
        group_samples: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
        limit_samples: dict[tuple[str, str], list[int]] = defaultdict(list)
        for sample in samples:
            for group in sample["groups"]:
                key = (
                    group["credential_kind"], group["api_family"], group["route_family"],
                    group["method"], group["status_class"], group.get("rate_limit_resource") or "unknown",
                )
                group_samples[key].append(group)
            for snapshot in sample["rate_limits"]:
                if snapshot.get("remaining") is not None:
                    key = (snapshot["credential_kind"], snapshot["resource"])
                    limit_samples[key].append(int(snapshot["remaining"]))

        groups = []
        for key, observations in sorted(group_samples.items()):
            counts = [item["count"] for item in observations]
            elapsed = [item["elapsed_ms"] for item in observations]
            averages = [item["elapsed_ms"] / item["count"] for item in observations if item["count"] > 0]
            groups.append({
                "credential_kind": key[0],
                "api_family": key[1],
                "route_family": key[2],
                "method": key[3],
                "status_class": key[4],
                "rate_limit_resource": key[5],
                "sample_count": len(observations),
                "request_count_total": sum(counts),
                "group_elapsed_ms_p50": nearest_rank(elapsed, 0.50),
                "group_elapsed_ms_p95": nearest_rank(elapsed, 0.95),
                "average_request_elapsed_ms_p50": round(nearest_rank(averages, 0.50), 2) if averages else None,
                "average_request_elapsed_ms_p95": round(nearest_rank(averages, 0.95), 2) if averages else None,
            })

        rate_limits = []
        for (credential_kind, resource), remaining in sorted(limit_samples.items()):
            rate_limits.append({
                "credential_kind": credential_kind,
                "resource": resource,
                "snapshot_count": len(remaining),
                "minimum_remaining_observed": min(remaining),
                "interpretation": "cumulative snapshots; not per-operation deltas",
            })

        elapsed_values = [sample["elapsed_ms"] for sample in samples]
        request_counts = [sample["request_count"] for sample in samples]
        summaries.append({
            "operation": operation,
            "capability_id": capability_id,
            "sample_count": len(samples),
            "minimum_samples": minimum_samples,
            "meets_minimum_samples": len(samples) >= minimum_samples,
            "request_count_total": sum(request_counts),
            "operation_elapsed_ms_p50": nearest_rank(elapsed_values, 0.50),
            "operation_elapsed_ms_p95": nearest_rank(elapsed_values, 0.95),
            "groups": groups,
            "rate_limit_snapshots": rate_limits,
        })

    return {"schema_version": 1, "minimum_samples": minimum_samples, "operations": summaries}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", nargs="+", help="sanitized API usage JSON artifact files")
    parser.add_argument("--min-samples", type=int, default=5)
    parser.add_argument("--output", help="optional JSON output path; defaults to stdout")
    args = parser.parse_args(argv)
    try:
        report = summarize_artifacts(args.artifacts, args.min_samples)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"API usage baseline failed closed: {exc}", file=sys.stderr)
        return 2
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
