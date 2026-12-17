from __future__ import annotations

import unittest
from unittest.mock import patch

from scripts import process_gateway_queue as queue


class ApplyRunRecoveryIdentityTests(unittest.TestCase):
    def test_legacy_apply_run_match_is_bound_to_exact_queue_worker_sha(self):
        queue_run = {
            "id": 9001,
            "created_at": "2026-12-17T04:00:00Z",
            "head_sha": "a" * 40,
        }
        apply_run = {"id": 9002, "status": "completed", "conclusion": "success"}
        record = {"request_id": "gateway-request-123456", "request_digest": "b" * 64}
        with patch.object(queue, "workflow_run_pages", return_value=([apply_run], True)), \
             patch.object(queue, "is_exact_apply_run", return_value=False), \
             patch.object(queue, "is_exact_legacy_apply_run", return_value=True) as legacy_match:
            matches, complete = queue.apply_runs_for_record(
                "token", "owner/repo", "123", queue_run, record
            )
        self.assertTrue(complete)
        self.assertEqual(matches, [apply_run])
        legacy_match.assert_called_once_with(
            apply_run, "owner/repo", "9002", "gateway-request-123456", "a" * 40
        )

    def test_missing_or_malformed_queue_worker_sha_fails_closed_before_api_lookup(self):
        record = {"request_id": "gateway-request-123456", "request_digest": "b" * 64}
        for queue_run in (
            {"id": 9001, "created_at": "2026-12-17T04:00:00Z"},
            {"id": 9001, "created_at": "2026-12-17T04:00:00Z", "head_sha": "not-a-sha"},
        ):
            with self.subTest(queue_run=queue_run), patch.object(queue, "workflow_run_pages") as inventory:
                matches, complete = queue.apply_runs_for_record(
                    "token", "owner/repo", "123", queue_run, record
                )
            self.assertEqual(matches, [])
            self.assertFalse(complete)
            inventory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
