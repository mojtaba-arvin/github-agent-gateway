from __future__ import annotations

import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from gateway.batch_lifecycle import (
    authorize_batch_dispatch,
    create_batch_state,
    render_batch_state,
)
from gateway.batch_request import build_batch_body, parse_batch_body
from scripts.process_gateway_batch_queue import (
    QueueError,
    is_active_batch_state,
    latest_state,
    list_open_batch_issues,
    main,
    reconcile_authorized_dispatch,
    select_dispatchable_batches,
)


BATCH_ID = "gateway-batch-20261227-abcd1234"
REPOSITORY = "owner/gateway"


def batch_body(repository="owner/public-repo"):
    return build_batch_body({
        "schema_version": 1,
        "batch_id": BATCH_ID,
        "created_at": "2026-12-27T06:00:00Z",
        "subrequests": [{
            "request": {
                "schema_version": 1,
                "request_id": BATCH_ID + "-001",
                "operation": "rest.repository.metadata.get",
                "target": {"repository": repository},
                "params": {},
            },
            "idempotency_key": BATCH_ID + ":001",
        }],
    })


def initial_state():
    return create_batch_state(
        parse_batch_body(batch_body()),
        issue_number=17708,
        gateway_sha="a" * 40,
        admitted_at="2026-12-27T06:00:00Z",
    )


def comment(state, author="github-actions[bot]"):
    return {"user": {"login": author}, "body": render_batch_state(state)}


def batch_entry(issue_number, repositories, *, profile="serial", worker_count=5, target_concurrency=1, state_status="pending"):
    batch_id = f"gateway-batch-20261228-{issue_number:08d}"
    subrequests = []
    for index, repository in enumerate(repositories, start=1):
        suffix = f"{index:03d}"
        subrequests.append({
            "request": {
                "schema_version": 1,
                "request_id": f"{batch_id}-{suffix}",
                "operation": "rest.repository.metadata.get",
                "target": {"repository": repository},
                "params": {},
            },
            "idempotency_key": f"{batch_id}:{suffix}",
        })
    manifest = {
        "schema_version": 1,
        "batch_id": batch_id,
        "created_at": "2026-12-28T19:00:00Z",
        "subrequests": subrequests,
        "worker_count": worker_count,
        "target_concurrency": target_concurrency,
        "concurrency_profile": profile,
    }
    body = build_batch_body(manifest)
    batch = parse_batch_body(body)
    issue = {"number": issue_number, "body": body}
    state = {
        "issue_number": issue_number,
        "batch_id": batch_id,
        "status": state_status,
        "dispatch_outcome": "not_started" if state_status == "pending" else "dispatched",
    }
    return issue, state, batch


class BatchQueueTests(unittest.TestCase):
    def test_serial_profile_preserves_single_active_batch_default(self):
        first = batch_entry(17710, ["owner/repo-a"], profile="serial")
        second = batch_entry(17711, ["owner/repo-b"], profile="serial")
        selected, reason = select_dispatchable_batches([], [first, second])
        self.assertEqual(selected, [first])
        self.assertIsNone(reason)

    def test_parallel_profile_selects_four_disjoint_batches_with_twenty_in_process_target_slots(self):
        pending = [
            batch_entry(
                17720 + index,
                [f"owner/cohort-{index:02d}-{target:02d}" for target in range(25)],
                profile="parallel-experiment",
                worker_count=1,
                target_concurrency=5,
            )
            for index in range(4)
        ]
        selected, reason = select_dispatchable_batches([], pending)
        self.assertEqual(selected, pending)
        self.assertIsNone(reason)
        self.assertEqual(sum(batch.effective_target_slots for _, _, batch in selected), 20)

    def test_parallel_profile_caps_aggregate_target_slots_at_twenty(self):
        active = batch_entry(
            17725,
            [f"owner/active-{target:02d}" for target in range(25)],
            profile="parallel-experiment",
            worker_count=4,
            target_concurrency=5,
            state_status="running",
        )
        pending = batch_entry(
            17726,
            [f"owner/pending-{target:02d}" for target in range(25)],
            profile="parallel-experiment",
            worker_count=1,
            target_concurrency=5,
        )
        selected, reason = select_dispatchable_batches([active], [pending])
        self.assertEqual(selected, [])
        self.assertEqual(reason, "NO_PARALLEL_CAPACITY")

    def test_parallel_profile_caps_active_batches_at_four(self):
        pending = [
            batch_entry(
                17730 + index,
                [f"owner/cap-{index:02d}-{target:02d}" for target in range(25)],
                profile="parallel-experiment",
                worker_count=5,
            )
            for index in range(5)
        ]
        selected, reason = select_dispatchable_batches([], pending)
        self.assertEqual(len(selected), 4)
        self.assertIsNone(reason)

    def test_parallel_profile_allows_disjoint_batches_with_active_parallel_batch(self):
        active = batch_entry(17740, ["owner/active-a", "owner/active-b"], profile="parallel-experiment", state_status="running")
        pending = [
            batch_entry(17741, ["owner/pending-a"], profile="parallel-experiment"),
            batch_entry(17742, ["owner/pending-b"], profile="parallel-experiment"),
        ]
        selected, reason = select_dispatchable_batches([active], pending)
        self.assertEqual(selected, pending)
        self.assertIsNone(reason)

    def test_parallel_profile_blocks_overlapping_target_reservation(self):
        active = batch_entry(17750, ["owner/shared", "owner/active"], profile="parallel-experiment", state_status="running")
        pending = batch_entry(17751, ["owner/shared", "owner/other"], profile="parallel-experiment")
        selected, reason = select_dispatchable_batches([active], [pending])
        self.assertEqual(selected, [])
        self.assertEqual(reason, "TARGET_RESERVATION_CONFLICT")

    def test_serial_active_batch_blocks_parallel_profile(self):
        active = batch_entry(17760, ["owner/active"], profile="serial", state_status="running")
        pending = batch_entry(17761, ["owner/pending"], profile="parallel-experiment")
        selected, reason = select_dispatchable_batches([active], [pending])
        self.assertEqual(selected, [])
        self.assertEqual(reason, "ACTIVE_SERIAL_BATCH")

    def test_manual_review_active_batch_blocks_parallel_dispatch(self):
        active = batch_entry(17770, ["owner/active"], profile="parallel-experiment", state_status="manual_review")
        pending = batch_entry(17771, ["owner/pending"], profile="parallel-experiment")
        selected, reason = select_dispatchable_batches([active], [pending])
        self.assertEqual(selected, [])
        self.assertEqual(reason, "MANUAL_REVIEW")

    def test_parallel_profile_preserves_fifo_before_serial_batch(self):
        first = batch_entry(17780, ["owner/first"], profile="parallel-experiment")
        second = batch_entry(17781, ["owner/second"], profile="serial")
        third = batch_entry(17782, ["owner/third"], profile="parallel-experiment")
        selected, reason = select_dispatchable_batches([], [first, second, third])
        self.assertEqual(selected, [first])
        self.assertIsNone(reason)

    def test_parallel_profile_enforces_aggregate_worker_cap(self):
        active = [
            batch_entry(
                17790 + index,
                [f"owner/active-{index}-{target}" for target in range(25)],
                profile="parallel-experiment",
                worker_count=5,
                state_status="running",
            )
            for index in range(3)
        ]
        fits = batch_entry(17793, [f"owner/fits-{target}" for target in range(25)], profile="parallel-experiment", worker_count=5)
        exceeds = batch_entry(17794, ["owner/exceeds"], profile="parallel-experiment", worker_count=1)
        selected, reason = select_dispatchable_batches(active, [fits, exceeds])
        self.assertEqual(selected, [fits])
        self.assertIsNone(reason)

    def test_completed_dispatched_batch_does_not_block_next_batch(self):
        self.assertFalse(is_active_batch_state({
            "status": "completed",
            "dispatch_outcome": "dispatched",
        }))

    def test_nonterminal_batch_states_keep_the_single_active_slot(self):
        for status in ("dispatching", "running", "manual_review"):
            with self.subTest(status=status):
                self.assertTrue(is_active_batch_state({
                    "status": status,
                    "dispatch_outcome": "dispatched",
                }))

    def test_pending_batch_does_not_reserve_active_slot(self):
        self.assertFalse(is_active_batch_state({
            "status": "pending",
            "dispatch_outcome": "not_started",
        }))

    def test_latest_state_uses_last_trusted_append_only_marker(self):
        state = initial_state()
        authorized = authorize_batch_dispatch(
            state,
            batch_digest=state["manifest_digest"],
            dispatch_key=BATCH_ID + ":dispatch:1",
            now="2026-12-27T06:01:00Z",
        )
        result = latest_state(
            [comment(state), comment(authorized)],
            17708,
            batch_body(),
        )
        self.assertEqual(result["status"], "dispatching")
        self.assertEqual(result["dispatch_outcome"], "authorized")

    def test_untrusted_marker_is_ignored(self):
        result = latest_state([comment(initial_state(), author="attacker")], 17708, batch_body())
        self.assertIsNone(result)

    def test_malformed_trusted_marker_fails_closed(self):
        with self.assertRaisesRegex(QueueError, "malformed"):
            latest_state([{
                "user": {"login": "github-actions[bot]"},
                "body": "gateway-batch-state:v1\nnot-json",
            }], 17708, batch_body())

    def test_state_for_changed_manifest_fails_closed(self):
        state = initial_state()
        body = batch_body("owner/other-repo")
        with self.assertRaisesRegex(QueueError, "does not match"):
            latest_state([comment(state)], 17708, body)

    def test_exact_authorized_run_is_read_back_without_replay(self):
        state = authorize_batch_dispatch(
            initial_state(),
            batch_digest=initial_state()["manifest_digest"],
            dispatch_key=BATCH_ID + ":dispatch:1",
            now="2026-12-27T06:01:00Z",
        )
        run = {
            "path": ".github/workflows/gateway-inbox-batch-apply.yml",
            "display_title": f"Gateway Batch Apply {BATCH_ID} {state['dispatch_key']}",
            "head_branch": "main",
            "status": "in_progress",
            "id": 1234,
        }
        with patch("scripts.process_gateway_batch_queue.api", return_value={"workflow_runs": [run]}), patch(
            "scripts.process_gateway_batch_queue.append_state"
        ) as append:
            result = reconcile_authorized_dispatch(
                "token", REPOSITORY, {"number": 17708}, state
            )
        self.assertEqual(result, state)
        append.assert_not_called()

    def test_authorized_dispatch_without_run_expires_to_manual_review(self):
        state = authorize_batch_dispatch(
            initial_state(),
            batch_digest=initial_state()["manifest_digest"],
            dispatch_key=BATCH_ID + ":dispatch:1",
            now="2026-12-27T06:01:00Z",
        )
        with patch("scripts.process_gateway_batch_queue.api", return_value={"workflow_runs": []}), patch(
            "scripts.process_gateway_batch_queue.append_state"
        ) as append:
            result = reconcile_authorized_dispatch(
                "token", REPOSITORY, {"number": 17708}, state
            )
        self.assertEqual(result["status"], "manual_review")
        self.assertEqual(result["dispatch_outcome"], "ambiguous")
        append.assert_called_once()

    def test_multiple_matching_runs_are_quarantined(self):
        state = authorize_batch_dispatch(
            initial_state(),
            batch_digest=initial_state()["manifest_digest"],
            dispatch_key=BATCH_ID + ":dispatch:1",
            now="2026-12-27T06:01:00Z",
        )
        run = {
            "path": ".github/workflows/gateway-inbox-batch-apply.yml",
            "display_title": f"Gateway Batch Apply {BATCH_ID} {state['dispatch_key']}",
            "head_branch": "main",
            "id": 1234,
        }
        with patch("scripts.process_gateway_batch_queue.api", return_value={"workflow_runs": [run, dict(run, id=1235)]}), patch(
            "scripts.process_gateway_batch_queue.append_state"
        ) as append:
            result = reconcile_authorized_dispatch(
                "token", REPOSITORY, {"number": 17708}, state
            )
        self.assertEqual(result["status"], "manual_review")
        append.assert_called_once()


    def test_open_batch_inventory_does_not_depend_on_eventually_consistent_label_filter(self):
        candidate = {"number": 17708, "body": batch_body(), "labels": []}
        ordinary = {"number": 17709, "body": "ordinary issue", "labels": []}
        pull_request = {
            "number": 17710, "body": batch_body(), "labels": [],
            "pull_request": {"url": "https://api.github.com/repos/owner/gateway/pulls/17710"},
        }
        with patch("scripts.process_gateway_batch_queue.api", return_value=[candidate, ordinary, pull_request]) as request:
            issues = list_open_batch_issues("token", REPOSITORY)
        self.assertEqual(issues, [candidate])
        path = request.call_args.args[2]
        self.assertIn("/issues?state=open&sort=created&direction=asc", path)
        self.assertNotIn("labels=gateway-batch", path)

    def test_unlabelled_batch_with_trusted_admission_state_is_dispatchable(self):
        body = batch_body()
        state = initial_state()
        candidate = {"number": 17708, "body": body, "labels": []}
        output = io.StringIO()
        with patch.dict(os.environ, {"GH_TOKEN": "token", "GITHUB_REPOSITORY": REPOSITORY}, clear=True), \
             patch("scripts.process_gateway_batch_queue.list_open_batch_issues", return_value=[candidate]), \
             patch("scripts.process_gateway_batch_queue.list_comments", return_value=[comment(state)]), \
             patch("scripts.process_gateway_batch_queue.append_state") as append, \
             patch("scripts.process_gateway_batch_queue.dispatch_batch") as dispatch, \
             redirect_stdout(output):
            result = main()
        self.assertEqual(result, 0)
        append.assert_called_once()
        dispatch.assert_called_once()
        self.assertIn('"issue_number": 17708', output.getvalue())

    def test_unlabelled_batch_without_trusted_state_is_ignored(self):
        candidate = {"number": 17708, "body": batch_body(), "labels": []}
        output = io.StringIO()
        with patch.dict(os.environ, {"GH_TOKEN": "token", "GITHUB_REPOSITORY": REPOSITORY}, clear=True), \
             patch("scripts.process_gateway_batch_queue.list_open_batch_issues", return_value=[candidate]), \
             patch("scripts.process_gateway_batch_queue.list_comments", return_value=[]), \
             patch("scripts.process_gateway_batch_queue.dispatch_batch") as dispatch, \
             redirect_stdout(output):
            result = main()
        self.assertEqual(result, 0)
        dispatch.assert_not_called()
        self.assertIn('"status": "NO_PENDING_BATCH"', output.getvalue())

    def test_labelled_batch_without_trusted_state_fails_closed(self):
        candidate = {"number": 17708, "body": batch_body(), "labels": [{"name": "gateway-batch"}]}
        output = io.StringIO()
        with patch.dict(os.environ, {"GH_TOKEN": "token", "GITHUB_REPOSITORY": REPOSITORY}, clear=True), \
             patch("scripts.process_gateway_batch_queue.list_open_batch_issues", return_value=[candidate]), \
             patch("scripts.process_gateway_batch_queue.list_comments", return_value=[]), \
             patch("scripts.process_gateway_batch_queue.dispatch_batch") as dispatch, \
             redirect_stdout(output):
            result = main()
        self.assertEqual(result, 2)
        dispatch.assert_not_called()
        self.assertIn("GATEWAY_BATCH_QUEUE_FAILED_CLOSED", output.getvalue())

if __name__ == "__main__":
    unittest.main()
