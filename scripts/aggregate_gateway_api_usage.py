#!/usr/bin/env python3
"""Aggregate bounded, sanitized Gateway API-usage artifacts for admission observation."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from gateway.admission_observations import (
    MAX_USAGE_SNAPSHOTS,
    aggregate_usage_snapshots,
    build_shadow_decisions,
    policy_from_mapping,
)

MAX_ARTIFACT_BYTES = 1_000_000


def _read_json(path: Path) -> Any:
    if path.stat().st_size > MAX_ARTIFACT_BYTES:
        raise ValueError("input JSON file exceeds the configured safety limit")
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def _render_summary(result: dict[str, Any]) -> str:
    lines = [
        "# Gateway admission observations",
        "",
        f"- Generated at (UTC epoch): {result['generated_at_epoch']}",
        f"- Usage artifacts considered: {result['artifacts_considered']}",
        f"- Valid schema-v4 artifacts: {result['artifacts_valid']}",
        f"- Invalid artifacts: {result['artifacts_invalid']}",
        f"- Stale cost artifacts: {result['stale_cost_artifacts']}",
        f"- Future-dated cost artifacts: {result['future_cost_artifacts']}",
        f"- Fresh installation resource budgets: {len(result['resource_budgets'])}",
        f"- Policy configured: {str(result['policy_configured']).lower()}",
        f"- Shadow decisions enabled: {str(result['shadow_decisions_enabled']).lower()}",
        "",
        "| Operation | Variant | Resource class | Samples | p50 units | p95 units | Evidence |",
        "|---|---|---|---:|---:|---:|---|",
    ]
    for item in result["operation_costs"]:
        lines.append(
            f"| {item['operation']} | {item['operation_variant']} | {item['resource_class']} | {item['sample_count']} | "
            f"{item['p50_cost_units'] if item['p50_cost_units'] is not None else '—'} | "
            f"{item['p95_cost_units'] if item['p95_cost_units'] is not None else '—'} | "
            f"{item['sample_status']} |"
        )
    if not result["operation_costs"]:
        lines.append("| — | — | — | 0 | — | — | no samples |")
    if result.get("shadow_decisions"):
        lines.extend([
            "",
            "| Request | Shadow status | Reason | Blocked resource | Retry at (UTC epoch) |",
            "|---|---|---|---|---:|",
        ])
        for item in result["shadow_decisions"]:
            lines.append(
                f"| {item['request_id']} | {item['status']} | {item['reason']} | "
                f"{item.get('blocked_resource_class') or '—'} | "
                f"{item.get('retry_at_epoch') if item.get('retry_at_epoch') is not None else '—'} |"
            )
    lines.extend(["", "This report is observational only; it does not dispatch, defer, or mutate queue requests.", ""])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--now-epoch", type=int, default=int(time.time()))
    parser.add_argument("--snapshot-max-age-seconds", type=int, required=True)
    parser.add_argument("--cost-sample-max-age-seconds", type=int, required=True)
    parser.add_argument("--policy-json", type=Path)
    parser.add_argument("--candidates-json", type=Path)
    args = parser.parse_args(argv)

    if bool(args.policy_json) != bool(args.candidates_json):
        parser.error("--policy-json and --candidates-json must be supplied together")

    files = sorted(args.input_dir.rglob("gateway-api-usage.json"))
    if len(files) > MAX_USAGE_SNAPSHOTS:
        raise ValueError("usage artifact count exceeds the configured safety limit")
    snapshots = []
    for path in files:
        try:
            snapshots.append(_read_json(path))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            snapshots.append(None)

    result = aggregate_usage_snapshots(
        snapshots,
        now_epoch=args.now_epoch,
        snapshot_max_age_seconds=args.snapshot_max_age_seconds,
        cost_sample_max_age_seconds=args.cost_sample_max_age_seconds,
    )
    if args.policy_json and args.candidates_json:
        policy = policy_from_mapping(_read_json(args.policy_json))
        candidates = _read_json(args.candidates_json)
        result["policy_configured"] = True
        result["shadow_decisions_enabled"] = True
        result["shadow_decisions"] = build_shadow_decisions(
            result, candidates, policy, now_epoch=args.now_epoch,
        )
    _write_json(args.output, result)
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(_render_summary(result), encoding="utf-8")
    print(
        "Aggregated "
        f"{result['artifacts_valid']}/{result['artifacts_considered']} valid usage artifacts; "
        f"shadow_decisions_enabled={str(result['shadow_decisions_enabled']).lower()}."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"admission observation failed: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1)
