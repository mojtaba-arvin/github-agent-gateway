#!/usr/bin/env python3
"""Exercise the full batch state and sanitized artifact contract without network calls."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.batch_lifecycle import (
    authorize_batch_dispatch,
    correlate_batch_dispatch,
    create_batch_state,
    finalize_batch_state,
    lease_all_target_groups,
    record_subrequest_result,
)
from gateway.batch_request import build_batch_body, parse_batch_body


BATCH_ID = "gateway-batch-20261227-deadbeef"
ISSUE_NUMBER = 17708
RUN_ID = 9001
RUN_ATTEMPT = 1


def canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def build_fixture_batch():
    subrequests = []
    for index, repository in enumerate(
        ["fixture/public-alpha", "fixture/public-alpha", "fixture/public-beta"],
        start=1,
    ):
        suffix = f"{index:03d}"
        subrequests.append({
            "request": {
                "schema_version": 1,
                "request_id": f"{BATCH_ID}-{suffix}",
                "operation": "rest.repository.metadata.get",
                "target": {"repository": repository},
                "params": {},
            },
            "idempotency_key": f"{BATCH_ID}:{suffix}",
        })
    body = build_batch_body({
        "schema_version": 1,
        "batch_id": BATCH_ID,
        "created_at": "2026-12-27T06:00:00Z",
        "subrequests": subrequests,
    })
    return body, parse_batch_body(body)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default="batch-ci-rehearsal")
    args = parser.parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    body, batch = build_fixture_batch()
    state = create_batch_state(
        batch,
        issue_number=ISSUE_NUMBER,
        gateway_sha="a" * 40,
        admitted_at="2026-12-27T06:00:00Z",
    )
    dispatch_key = BATCH_ID + ":dispatch:1"
    state = authorize_batch_dispatch(
        state,
        batch_digest=batch.manifest_digest,
        dispatch_key=dispatch_key,
        now="2026-12-27T06:01:00Z",
    )
    state = correlate_batch_dispatch(
        state,
        batch_digest=batch.manifest_digest,
        dispatch_key=dispatch_key,
        run_id=RUN_ID,
        run_attempt=RUN_ATTEMPT,
    )
    state = lease_all_target_groups(
        state,
        batch_digest=batch.manifest_digest,
        dispatch_run_id=RUN_ID,
        dispatch_run_attempt=RUN_ATTEMPT,
        worker_prefix="ci-rehearsal",
        lease_until="2026-12-27T06:30:00Z",
        now="2026-12-27T06:02:00Z",
    )

    grouped = {}
    for item in state["subrequests"]:
        grouped.setdefault(item["repository"].casefold(), []).append(item)
    for target_index, (repository_key, items) in enumerate(sorted(grouped.items()), start=1):
        repository = items[0]["repository"]
        worker_id = items[0]["worker_id"]
        results = []
        for item in items:
            evidence = {
                "request_id": item["request_id"],
                "request_digest": item["request_digest"],
                "operation": item["operation"],
                "status": "succeeded",
                "raw_result_digest": sha(("fixture-result:" + item["request_id"]).encode("utf-8")),
                "error_code": "",
            }
            result_digest = sha(canonical(evidence))
            state = record_subrequest_result(
                state,
                batch_digest=batch.manifest_digest,
                dispatch_run_id=RUN_ID,
                dispatch_run_attempt=RUN_ATTEMPT,
                request_id=item["request_id"],
                worker_id=worker_id,
                status="succeeded",
                result=evidence,
                result_digest=result_digest,
                completed_at="2026-12-27T06:03:00Z",
            )
            results.append({
                **evidence,
                "result_digest": result_digest,
                "completed_at": "2026-12-27T06:03:00Z",
                "worker_id": worker_id,
            })
        artifact = {
            "schema_version": 1,
            "batch_id": BATCH_ID,
            "manifest_digest": batch.manifest_digest,
            "issue_number": ISSUE_NUMBER,
            "dispatch_run_id": RUN_ID,
            "dispatch_run_attempt": RUN_ATTEMPT,
            "repository": repository,
            "worker_id": worker_id,
            "target_index": target_index,
            "results": results,
        }
        (output_dir / f"target-results-{target_index}.json").write_text(
            json.dumps(artifact, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )

    state = finalize_batch_state(state, finalized_at="2026-12-27T06:04:00Z")
    report = {
        "status": state["status"].upper(),
        "batch_id": batch.batch_id,
        "manifest_digest": batch.manifest_digest,
        "run_id": RUN_ID,
        "run_attempt": RUN_ATTEMPT,
        "subrequest_count": len(state["subrequests"]),
        "succeeded_count": sum(1 for item in state["subrequests"] if item["status"] == "succeeded"),
        "failed_count": sum(1 for item in state["subrequests"] if item["status"] == "failed"),
        "unresolved_count": sum(1 for item in state["subrequests"] if item["status"] == "unresolved"),
        "final_result_digest": state["final_result_digest"],
    }
    (output_dir / "gateway-batch-finalization-report.json").write_text(
        json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    (output_dir / "gateway-batch-state.json").write_text(
        json.dumps(state, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    (output_dir / "gateway-batch-manifest.txt").write_text(body, encoding="utf-8")

    manifest = {}
    for path in sorted(output_dir.iterdir()):
        if path.is_file() and path.name != "rehearsal-manifest.json":
            manifest[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    (output_dir / "rehearsal-manifest.json").write_text(
        json.dumps({"schema_version": 1, "files": manifest}, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "status": "CI_REHEARSAL_COMPLETED",
        "batch_id": BATCH_ID,
        "target_group_count": len(grouped),
        "subrequest_count": len(state["subrequests"]),
        "final_status": state["status"],
        "final_result_digest": state["final_result_digest"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
