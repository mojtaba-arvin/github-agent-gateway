#!/usr/bin/env python3
"""Verify uploaded CI rehearsal artifacts, state schema, and exact request reconciliation."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.batch_lifecycle import _validate_state
from gateway.batch_request import parse_batch_body
from gateway.batch_sharding import build_worker_shards
from gateway.batch_observability import (
    aggregate_api_usage,
    canonical_digest as usage_digest,
    normalize_api_usage_snapshot,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", default="batch-ci-rehearsal-readback")
    args = parser.parse_args()
    root = Path(args.artifact_dir)
    manifest_path = root / "rehearsal-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1 or not isinstance(files, dict) or not files:
        raise SystemExit("CI rehearsal artifact manifest is invalid")
    for name, expected in files.items():
        path = root / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise SystemExit("CI rehearsal artifact read-back digest mismatch")

    body = (root / "gateway-batch-manifest.txt").read_text(encoding="utf-8")
    batch = parse_batch_body(body)
    state = json.loads((root / "gateway-batch-state.json").read_text(encoding="utf-8"))
    _validate_state(state)
    import jsonschema
    jsonschema.validate(state, json.loads((ROOT / "schemas/gateway-batch-state-v1.schema.json").read_text(encoding="utf-8")))
    report = json.loads((root / "gateway-batch-finalization-report.json").read_text(encoding="utf-8"))
    if (
        state.get("batch_id") != batch.batch_id
        or state.get("manifest_digest") != batch.manifest_digest
        or report.get("batch_id") != batch.batch_id
        or report.get("manifest_digest") != batch.manifest_digest
        or report.get("final_result_digest") != state.get("final_result_digest")
        or report.get("status") != "COMPLETED"
        or state.get("status") != "completed"
    ):
        raise SystemExit("CI rehearsal state and report identities do not reconcile")

    request_ids = []
    target_groups = set()
    usage_snapshots = []
    state_by_id = {item["request_id"]: item for item in state["subrequests"]}
    grouped_state = {}
    for item in state["subrequests"]:
        grouped_state.setdefault(item["repository"].casefold(), []).append(item)
    expected_groups = []
    for target_index, (repository_key, items) in enumerate(sorted(grouped_state.items()), start=1):
        repository = items[0]["repository"]
        owner, repository_name = repository.split("/", 1)
        expected_groups.append({
            "repository": repository,
            "owner": owner,
            "repository_name": repository_name,
            "worker_id": items[0]["result_worker_id"],
            "target_index": target_index,
            "request_ids": [item["request_id"] for item in items],
        })
    expected_shards = build_worker_shards(expected_groups, max_workers=4)
    uploaded_shards = json.loads((root / "worker-shards.json").read_text(encoding="utf-8"))
    if uploaded_shards != expected_shards or len(uploaded_shards) != 4:
        raise SystemExit("CI rehearsal worker shard assignment does not reconcile")
    if any(len(shard["target_groups"]) != 25 for shard in uploaded_shards):
        raise SystemExit("CI rehearsal worker shards are not evenly bounded")
    expected_by_repository = {item["repository"].casefold(): item for item in expected_groups}
    for path in root.glob("target-results-*.json"):
        artifact = json.loads(path.read_text(encoding="utf-8"))
        if (
            artifact.get("batch_id") != batch.batch_id
            or artifact.get("manifest_digest") != batch.manifest_digest
            or artifact.get("dispatch_run_id") != report.get("run_id")
            or artifact.get("dispatch_run_attempt") != report.get("run_attempt")
            or not isinstance(artifact.get("results"), list)
        ):
            raise SystemExit("CI rehearsal worker artifact identity mismatch")
        expected_group = expected_by_repository.get(str(artifact.get("repository", "")).casefold())
        if (
            expected_group is None
            or artifact.get("target_index") != expected_group["target_index"]
            or artifact.get("worker_id") != expected_group["worker_id"]
        ):
            raise SystemExit("CI rehearsal target artifact does not match its assigned shard group")
        target_groups.add(artifact.get("repository"))
        for result in artifact["results"]:
            if not isinstance(result, dict):
                raise SystemExit("CI rehearsal worker result is malformed")
            request_id = result.get("request_id")
            state_item = state_by_id.get(request_id)
            if (
                state_item is None
                or state_item.get("repository") != artifact.get("repository")
                or state_item.get("result_worker_id") != artifact.get("worker_id")
                or state_item.get("request_digest") != result.get("request_digest")
                or result.get("worker_id") != artifact.get("worker_id")
            ):
                raise SystemExit("CI rehearsal worker result identity mismatch")
            evidence = {
                key: result.get(key)
                for key in (
                    "request_id", "request_digest", "operation", "status",
                    "raw_result_digest", "error_code", "api_usage_status", "api_usage_digest",
                )
            }
            expected_digest = "sha256:" + hashlib.sha256(
                json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            if result.get("result_digest") != expected_digest:
                raise SystemExit("CI rehearsal worker result digest mismatch")
            if evidence["api_usage_status"] != "present":
                raise SystemExit("CI rehearsal API usage evidence is missing")
            usage = normalize_api_usage_snapshot(
                result.get("api_usage"),
                expected_operation=result.get("operation"),
            )
            if usage_digest(usage) != evidence["api_usage_digest"]:
                raise SystemExit("CI rehearsal API usage digest mismatch")
            usage_snapshots.append(usage)
            request_ids.append(request_id)
    expected_ids = [item.request.request_id for item in batch.subrequests]
    if sorted(request_ids) != sorted(expected_ids) or len(request_ids) != len(set(request_ids)):
        raise SystemExit("CI rehearsal lost or duplicated subrequest evidence")
    if (
        len(target_groups) != 100
        or report.get("subrequest_count") != 100
        or report.get("target_group_count") != 100
        or report.get("shard_count") != 4
        or report.get("max_parallel_workers") != 4
        or len(expected_ids) != 100
    ):
        raise SystemExit("CI rehearsal 100-request/four-shard envelope does not reconcile")
    if (
        report.get("succeeded_count") != len(expected_ids)
        or report.get("failed_count") != 0
        or report.get("unresolved_count") != 0
    ):
        raise SystemExit("CI rehearsal terminal outcomes do not reconcile")
    expected_usage = aggregate_api_usage(
        usage_snapshots,
        logical_request_count=len(expected_ids),
        missing_usage_count=0,
    )
    if report.get("api_usage") != expected_usage or not expected_usage.get("telemetry_complete"):
        raise SystemExit("CI rehearsal API usage summary does not reconcile")
    if (
        report.get("evidence_class") != "CI_REHEARSAL_ONLY"
        or report.get("capacity_qualified") is not False
        or report.get("end_to_end_elapsed_ms") != 241_000
        or report.get("observed_requests_per_minute") != 24.9
        or "END_TO_END_RATE_BELOW_100_PER_MINUTE" not in report.get("capacity_qualification_reasons", [])
    ):
        raise SystemExit("CI rehearsal must remain explicitly non-capacity evidence under end-to-end qualification")
    print(json.dumps({
        "status": "ARTIFACT_UPLOAD_AND_READBACK_VERIFIED",
        "batch_id": batch.batch_id,
        "target_group_count": len(target_groups),
        "shard_count": len(uploaded_shards),
        "subrequest_count": len(expected_ids),
        "final_result_digest": state["final_result_digest"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
