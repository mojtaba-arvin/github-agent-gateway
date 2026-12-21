from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from scripts import gateway_queue_watchdog as watchdog


class QueueWatchdogDecisionTests(unittest.TestCase):
    def test_active_queue_run_suppresses_duplicate_wake_even_when_forced(self):
        runs = [{"id": 10, "status": "in_progress", "created_at": "2026-12-21T05:00:00Z"}]
        decision = watchdog.queue_wake_decision(runs, 1797834000, force=True)
        self.assertFalse(decision["dispatch"])
        self.assertEqual(decision["reason"], "active_queue_run")
        self.assertEqual(decision["active_run_ids"], [10])

    def test_recent_completed_queue_run_suppresses_watchdog_dispatch(self):
        runs = [{"id": 11, "status": "completed", "created_at": "2026-12-21T06:00:00Z"}]
        decision = watchdog.queue_wake_decision(runs, watchdog.queue.epoch("2026-12-21T06:02:00Z"))
        self.assertFalse(decision["dispatch"])
        self.assertEqual(decision["reason"], "recent_queue_run")

    def test_oldest_gap_triggers_one_queue_wake(self):
        runs = [{"id": 12, "status": "completed", "created_at": "2026-12-21T05:00:00Z"}]
        decision = watchdog.queue_wake_decision(runs, watchdog.queue.epoch("2026-12-21T06:10:00Z"))
        self.assertTrue(decision["dispatch"])
        self.assertEqual(decision["reason"], "queue_schedule_gap")
        self.assertEqual(decision["latest_run_id"], 12)

    def test_missing_queue_run_triggers_one_queue_wake(self):
        decision = watchdog.queue_wake_decision([], watchdog.queue.epoch("2026-12-21T06:10:00Z"))
        self.assertTrue(decision["dispatch"])
        self.assertEqual(decision["reason"], "no_queue_run_seen")

    def test_watchdog_inventory_is_bounded_below_queue_api_response_limit(self):
        # Twenty five-minute scans cover a longer window than the queue job timeout.
        self.assertEqual(watchdog.MAX_QUEUE_RUNS, 20)

    def test_main_dispatches_only_after_stale_queue_readback(self):
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path, payload))
            if method == "GET":
                return {"workflow_runs": [{
                    "id": 42, "status": "completed", "created_at": "2020-01-01T00:00:00Z"
                }]}, {}
            return {}, {}

        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "output.txt")
            summary = os.path.join(directory, "summary.md")
            usage = os.path.join(directory, "usage.json")
            with patch.object(watchdog.queue, "api", side_effect=fake_api), patch.dict(os.environ, {
                "GH_TOKEN": "test-token",
                "GITHUB_REPOSITORY": "mojtaba-arvin/github-agent-gateway",
                "GITHUB_RUN_ID": "12345",
                "GITHUB_OUTPUT": output,
                "GITHUB_STEP_SUMMARY": summary,
                "GATEWAY_API_USAGE_FILE": usage,
                "GATEWAY_QUEUE_WATCHDOG_FORCE": "false",
            }):
                self.assertEqual(watchdog.main(), 0)
            self.assertEqual([call[0] for call in calls], ["GET", "POST"])
            self.assertIn("gateway-inbox-queue.yml/dispatches", calls[1][1])
            self.assertEqual(calls[1][2]["inputs"]["gateway_request_id"], "queue-watchdog-12345")
            self.assertTrue(os.path.exists(usage))
            self.assertIn("queue_schedule_gap", open(output, encoding="utf-8").read())
            self.assertIn("Dispatch accepted: True", open(summary, encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()
