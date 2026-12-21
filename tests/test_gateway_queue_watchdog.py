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


    def test_recent_queue_run_inventory_pages_up_to_one_hundred_runs(self):
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            page = int(path.rsplit("page=", 1)[1])
            runs = [
                {
                    "id": page * 100 + index,
                    "status": "completed",
                    "created_at": f"2026-12-21T06:{page:02d}:{index:02d}Z",
                }
                for index in range(watchdog.QUEUE_RUN_PAGE_SIZE)
            ]
            return {"workflow_runs": runs}, {}

        with patch.object(watchdog.queue, "api", side_effect=fake_api):
            runs = watchdog.recent_queue_runs("token", "owner", "repo")

        self.assertEqual(len(runs), 100)
        self.assertEqual(len(calls), 5)
        self.assertTrue(all("per_page=20&page=" in path for _, path in calls))
        self.assertEqual([int(path.rsplit("page=", 1)[1]) for _, path in calls], [1, 2, 3, 4, 5])
        self.assertEqual(set(runs[0]), {"id", "status", "created_at"})

    def test_recent_queue_run_inventory_stops_after_short_page(self):
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append(path)
            page = int(path.rsplit("page=", 1)[1])
            count = 20 if page == 1 else 3
            runs = [
                {
                    "id": page * 100 + index,
                    "status": "completed",
                    "created_at": "2026-12-21T06:00:00Z",
                }
                for index in range(count)
            ]
            return {"workflow_runs": runs}, {}

        with patch.object(watchdog.queue, "api", side_effect=fake_api):
            runs = watchdog.recent_queue_runs("token", "owner", "repo")

        self.assertEqual(len(runs), 23)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].endswith("per_page=20&page=1"))
        self.assertTrue(calls[1].endswith("per_page=20&page=2"))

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
