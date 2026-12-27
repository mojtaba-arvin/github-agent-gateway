from __future__ import annotations

import unittest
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
    reconcile_authorized_dispatch,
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


class BatchQueueTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
