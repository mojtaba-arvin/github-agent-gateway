from __future__ import annotations

import hashlib
import json
import unittest

from gateway.batch_request import build_batch_body, parse_batch_body
from gateway.batch_lifecycle import (
    BatchLifecycleError,
    batch_finalization_digest,
    create_batch_state,
    expire_subrequest_lease,
    finalize_batch_state,
    lease_target_group,
    parse_batch_state,
    record_subrequest_result,
    render_batch_state,
    resume_deferred_batch,
)


BATCH_ID = "gateway-batch-20261227-abcd1234"
GATEWAY_SHA = "a" * 40


def make_batch():
    subrequests = []
    for ordinal, repository in enumerate(
        ("owner/alpha", "owner/alpha", "owner/beta"), start=1
    ):
        suffix = f"{ordinal:03d}"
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
    return parse_batch_body(body)


def initial_state():
    return create_batch_state(
        make_batch(),
        issue_number=17706,
        gateway_sha=GATEWAY_SHA,
        admitted_at="2026-12-27T06:01:00Z",
    )


def evidence_digest(evidence):
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


class BatchLifecycleTests(unittest.TestCase):
    def test_state_marker_round_trips_without_raw_result_payloads(self):
        state = initial_state()
        body = render_batch_state(state)
        self.assertTrue(body.startswith("gateway-batch-state:v1\n"))
        restored = parse_batch_state(body)
        self.assertEqual(restored, state)
        self.assertNotIn('"result":', body)

    def test_state_marker_rejects_duplicate_json_keys(self):
        body = 'gateway-batch-state:v1\n{"schema_version":1,"schema_version":1}'
        with self.assertRaisesRegex(BatchLifecycleError, "duplicate-key JSON"):
            parse_batch_state(body)

    def test_initial_state_preserves_each_subrequest_identity_and_digest(self):
        state = initial_state()
        self.assertEqual(state["status"], "pending")
        self.assertEqual(len(state["subrequests"]), 3)
        self.assertEqual({item["status"] for item in state["subrequests"]}, {"pending"})
        self.assertTrue(all(item["request_digest"].startswith("sha256:") for item in state["subrequests"]))

    def test_same_target_group_is_leased_as_one_worker_and_other_target_is_independent(self):
        state = initial_state()
        state = lease_target_group(
            state,
            batch_digest=state["manifest_digest"],
            dispatch_run_id=9001,
            worker_id="target-alpha",
            repository="OWNER/ALPHA",
            lease_until="2026-12-27T06:20:00Z",
            now="2026-12-27T06:02:00Z",
        )
        alpha = [item for item in state["subrequests"] if item["repository"] == "owner/alpha"]
        beta = [item for item in state["subrequests"] if item["repository"] == "owner/beta"]
        self.assertEqual([item["status"] for item in alpha], ["leased", "leased"])
        self.assertEqual([item["worker_id"] for item in alpha], ["target-alpha", "target-alpha"])
        self.assertEqual([item["status"] for item in beta], ["pending"])
        state = lease_target_group(
            state,
            batch_digest=state["manifest_digest"],
            dispatch_run_id=9001,
            worker_id="target-beta",
            repository="owner/beta",
            lease_until="2026-12-27T06:20:00Z",
            now="2026-12-27T06:02:00Z",
        )
        self.assertEqual({item["status"] for item in state["subrequests"]}, {"leased"})

    def test_changed_manifest_or_different_dispatch_run_cannot_lease(self):
        state = initial_state()
        with self.assertRaisesRegex(BatchLifecycleError, "digest changed"):
            lease_target_group(
                state, batch_digest="sha256:" + "0" * 64, dispatch_run_id=9001,
                worker_id="alpha", repository="owner/alpha",
                lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
            )
        state = lease_target_group(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            worker_id="alpha", repository="owner/alpha",
            lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
        )
        with self.assertRaisesRegex(BatchLifecycleError, "different workflow run"):
            lease_target_group(
                state, batch_digest=state["manifest_digest"], dispatch_run_id=9002,
                worker_id="beta", repository="owner/beta",
                lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
            )

    def test_result_is_bound_to_run_worker_and_canonical_digest(self):
        state = initial_state()
        state = lease_target_group(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            worker_id="alpha", repository="owner/alpha",
            lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
        )
        item = state["subrequests"][0]
        evidence = {"status": "succeeded", "repository": "owner/alpha"}
        digest = evidence_digest(evidence)
        with self.assertRaisesRegex(BatchLifecycleError, "active subrequest lease"):
            record_subrequest_result(
                state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
                request_id=item["request_id"], worker_id="wrong-worker", status="succeeded",
                result=evidence, result_digest=digest, completed_at="2026-12-27T06:03:00Z",
            )
        with self.assertRaisesRegex(BatchLifecycleError, "does not match canonical evidence"):
            record_subrequest_result(
                state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
                request_id=item["request_id"], worker_id="alpha", status="succeeded",
                result=evidence, result_digest="sha256:" + "0" * 64,
                completed_at="2026-12-27T06:03:00Z",
            )
        state = record_subrequest_result(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            request_id=item["request_id"], worker_id="alpha", status="succeeded",
            result=evidence, result_digest=digest, completed_at="2026-12-27T06:03:00Z",
        )
        # An exact duplicate artifact is idempotent.
        state = record_subrequest_result(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            request_id=item["request_id"], worker_id="alpha", status="succeeded",
            result=evidence, result_digest=digest, completed_at="2026-12-27T06:03:00Z",
        )
        with self.assertRaisesRegex(BatchLifecycleError, "conflicting result"):
            record_subrequest_result(
                state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
                request_id=item["request_id"], worker_id="alpha", status="failed",
                result={"status": "failed"}, result_digest=evidence_digest({"status": "failed"}),
                completed_at="2026-12-27T06:03:00Z",
            )

    def test_deferred_outcome_requires_explicit_safe_retry_evidence(self):
        state = initial_state()
        state = lease_target_group(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            worker_id="alpha", repository="owner/alpha",
            lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
        )
        item = state["subrequests"][0]
        evidence = {"status": "deferred"}
        with self.assertRaisesRegex(BatchLifecycleError, "retry_safe=true"):
            record_subrequest_result(
                state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
                request_id=item["request_id"], worker_id="alpha", status="deferred",
                result=evidence, result_digest=evidence_digest(evidence),
                completed_at="2026-12-27T06:03:00Z", retry_at="2026-12-27T06:05:00Z",
            )

    def test_expired_lease_becomes_unresolved_not_pending(self):
        state = initial_state()
        state = lease_target_group(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            worker_id="alpha", repository="owner/alpha",
            lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
        )
        request_id = state["subrequests"][0]["request_id"]
        with self.assertRaisesRegex(BatchLifecycleError, "has not expired"):
            expire_subrequest_lease(
                state, request_id=request_id, expected_worker_id="alpha", expected_dispatch_run_id=9001, expected_dispatch_run_attempt=1,
                now="2026-12-27T06:19:59Z",
            )
        state = expire_subrequest_lease(
            state, request_id=request_id, expected_worker_id="alpha", expected_dispatch_run_id=9001, expected_dispatch_run_attempt=1,
            now="2026-12-27T06:20:01Z",
        )
        item = next(item for item in state["subrequests"] if item["request_id"] == request_id)
        self.assertEqual(item["status"], "unresolved")
        self.assertNotEqual(item["status"], "pending")

    def test_only_due_deferred_items_resume_after_exact_terminal_run(self):
        state = initial_state()
        state = lease_target_group(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            worker_id="alpha", repository="owner/alpha",
            lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
        )
        item = state["subrequests"][0]
        evidence = {"status": "deferred", "retry_safe": True}
        state = record_subrequest_result(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            request_id=item["request_id"], worker_id="alpha", status="deferred",
            result=evidence, result_digest=evidence_digest(evidence),
            completed_at="2026-12-27T06:03:00Z", retry_at="2026-12-27T06:05:00Z",
        )
        second = state["subrequests"][1]
        second_evidence = {"status": "succeeded", "request_id": second["request_id"]}
        state = record_subrequest_result(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            request_id=second["request_id"], worker_id="alpha", status="succeeded",
            result=second_evidence, result_digest=evidence_digest(second_evidence),
            completed_at="2026-12-27T06:03:30Z",
        )
        with self.assertRaisesRegex(BatchLifecycleError, "not conclusively terminal"):
            resume_deferred_batch(
                state, expected_manifest_digest=state["manifest_digest"],
                previous_run_id=9001, previous_run_conclusion="in_progress",
                new_run_id=9002, now="2026-12-27T06:06:00Z",
            )
        with self.assertRaisesRegex(BatchLifecycleError, "no safely deferred"):
            resume_deferred_batch(
                state, expected_manifest_digest=state["manifest_digest"],
                previous_run_id=9001, previous_run_conclusion="failure",
                new_run_id=9002, now="2026-12-27T06:04:59Z",
            )
        resumed = resume_deferred_batch(
            state, expected_manifest_digest=state["manifest_digest"],
            previous_run_id=9001, previous_run_conclusion="failure",
            new_run_id=9002, now="2026-12-27T06:06:00Z",
        )
        self.assertEqual(resumed["dispatch_run_id"], "9002")
        self.assertEqual(resumed["dispatch_run_attempt"], 2)
        self.assertEqual(
            next(entry for entry in resumed["subrequests"] if entry["request_id"] == item["request_id"])["status"],
            "pending",
        )
        self.assertEqual(
            next(entry for entry in resumed["subrequests"] if entry["request_id"] == state["subrequests"][1]["request_id"])["status"],
            "succeeded",
        )

    def test_unresolved_outcome_finalizes_to_manual_review_not_success(self):
        state = initial_state()
        state = lease_target_group(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            worker_id="alpha", repository="owner/alpha",
            lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
        )
        request_id = state["subrequests"][0]["request_id"]
        state = expire_subrequest_lease(
            state, request_id=request_id, expected_worker_id="alpha",
            expected_dispatch_run_id=9001, expected_dispatch_run_attempt=1,
            now="2026-12-27T06:20:01Z",
        )
        # Resolve the other active alpha lease and beta work independently.
        for item in list(state["subrequests"]):
            if item["status"] != "leased":
                continue
            evidence = {"request_id": item["request_id"], "status": "succeeded"}
            state = record_subrequest_result(
                state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
                request_id=item["request_id"], worker_id=item["worker_id"],
                status="succeeded", result=evidence, result_digest=evidence_digest(evidence),
                completed_at="2026-12-27T06:21:00Z",
            )
        state = lease_target_group(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            worker_id="beta", repository="owner/beta",
            lease_until="2026-12-27T06:40:00Z", now="2026-12-27T06:21:00Z",
        )
        beta = next(item for item in state["subrequests"] if item["repository"] == "owner/beta")
        evidence = {"request_id": beta["request_id"], "status": "succeeded"}
        state = record_subrequest_result(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            request_id=beta["request_id"], worker_id="beta", status="succeeded",
            result=evidence, result_digest=evidence_digest(evidence),
            completed_at="2026-12-27T06:22:00Z",
        )
        self.assertEqual(state["status"], "manual_review")
        finalized = finalize_batch_state(state, finalized_at="2026-12-27T06:23:00Z")
        self.assertEqual(finalized["status"], "manual_review")
        self.assertTrue(finalized["final_result_digest"].startswith("sha256:"))

    def test_finalization_requires_every_subrequest_terminal(self):
        state = initial_state()
        with self.assertRaisesRegex(BatchLifecycleError, "remain pending or leased"):
            batch_finalization_digest(state)
        state = lease_target_group(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            worker_id="alpha", repository="owner/alpha",
            lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
        )
        state = lease_target_group(
            state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
            worker_id="beta", repository="owner/beta",
            lease_until="2026-12-27T06:20:00Z", now="2026-12-27T06:02:00Z",
        )
        for item in list(state["subrequests"]):
            evidence = {"request_id": item["request_id"], "status": "succeeded"}
            state = record_subrequest_result(
                state, batch_digest=state["manifest_digest"], dispatch_run_id=9001,
                request_id=item["request_id"], worker_id=item["worker_id"],
                status="succeeded", result=evidence, result_digest=evidence_digest(evidence),
                completed_at="2026-12-27T06:03:00Z",
            )
        self.assertEqual(state["status"], "completed")
        self.assertRegex(batch_finalization_digest(state), r"^sha256:[0-9a-f]{64}$")
        finalized = finalize_batch_state(state, finalized_at="2026-12-27T06:04:00Z")
        self.assertEqual(finalized["status"], "completed")
        self.assertEqual(finalized["final_result_digest"], batch_finalization_digest(state))
        self.assertEqual(finalize_batch_state(finalized, finalized_at="2026-12-27T06:05:00Z"), finalized)


if __name__ == "__main__":
    unittest.main()
