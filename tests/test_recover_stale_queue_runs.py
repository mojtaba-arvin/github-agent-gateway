from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import process_gateway_queue as queue
from scripts.recover_stale_queue_runs import (
    WORKFLOW_RUN_PAGE_SIZE,
    _workflow_runs,
    cancel_pending_noop_batch_admission,
    cancel_pending_queue_drain_run,
    main,
    parse_exact_stale_run_ids,
    recover_exact_stale_run,
    recover_queue_worker,
    reconcile_recovery,
    repository_pending_noop_batch_admission_inventory,
    repository_pending_queue_drain_inventory,
)


OLD = "2026-12-16T05:00:00Z"
RECENT = "2026-12-16T06:16:00Z"


class FakeGitHub:
    def __init__(self, *, jobs=None, in_progress=None, cancel_conflicts=False, delete_conflicts=False):
        self.workflow = {"id": 77, "path": ".github/workflows/gateway-inbox-queue.yml"}
        self.run = {
            "id": 9001,
            "workflow_id": 77,
            "path": ".github/workflows/gateway-inbox-queue.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "created_at": OLD,
            "status": "queued",
            "name": "Gateway Issue Inbox Apply queue",
        }
        self.jobs = [] if jobs is None else jobs
        self.in_progress = [] if in_progress is None else in_progress
        self.calls = []
        self.cancel_conflicts = cancel_conflicts
        self.delete_conflicts = delete_conflicts
        self.deleted = False

    def __call__(self, token, method, path, payload=None):
        self.calls.append((method, path))
        if path.endswith("/actions/workflows/gateway-inbox-queue.yml"):
            return self.workflow, {}
        if "/actions/workflows/77/runs?status=queued" in path:
            runs = [self.run] if self.run["status"] == "queued" and not self.deleted else []
            return {"total_count": len(runs), "workflow_runs": runs}, {}
        if "/actions/workflows/77/runs?status=in_progress" in path:
            return {"total_count": len(self.in_progress), "workflow_runs": self.in_progress}, {}
        if path.endswith("/actions/runs/9001/jobs?per_page=100"):
            return {"total_count": len(self.jobs), "jobs": self.jobs}, {}
        if path.endswith("/actions/runs/9001") and method == "GET":
            if self.deleted:
                raise queue.QueueAPIError(404, {}, "not found")
            return dict(self.run), {}
        if path.endswith("/actions/runs/9001/cancel") and method == "POST":
            if self.cancel_conflicts:
                raise queue.QueueAPIError(409, {}, "cancel conflict")
            self.run["status"] = "completed"
            self.run["conclusion"] = "cancelled"
            return {}, {}
        if path.endswith("/actions/runs/9001/force-cancel") and method == "POST":
            if self.cancel_conflicts:
                raise queue.QueueAPIError(409, {}, "force-cancel conflict")
            self.run["status"] = "completed"
            self.run["conclusion"] = "cancelled"
            return {}, {}
        if path.endswith("/actions/runs/9001") and method == "DELETE":
            if self.delete_conflicts:
                raise queue.QueueAPIError(409, {}, "delete conflict")
            self.deleted = True
            return {}, {}
        raise AssertionError(f"Unexpected GitHub API call: {method} {path}")


class StaleQueueWorkerRecoveryTests(unittest.TestCase):
    def test_explicit_rate_limit_defers_queue_wake_with_safe_retry_metadata(self):
        now = queue.epoch("2026-12-16T06:16:00Z")
        headers = {
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": str(now + 120),
            "x-ratelimit-resource": "core",
        }
        error = queue.QueueAPIError(403, headers, "API rate limit exceeded")
        with patch.object(queue, "api", side_effect=error):
            result = recover_queue_worker("token", "owner", "repo", now)
        from gateway.rate_limit import retry_at_iso, safe_rate_limit_headers
        safe_headers = safe_rate_limit_headers(headers)
        self.assertTrue(result["rate_limit_deferred"])
        self.assertFalse(result["dispatch_required"])
        self.assertEqual(result["http_status"], 403)
        self.assertEqual(result["rate_limit_headers"], safe_headers)
        self.assertEqual(result["retry_at"], retry_at_iso(safe_headers, now_epoch=now))
        self.assertEqual(result["cancelled_run_ids"], [])

    def test_permission_denied_403_is_not_misclassified_as_rate_limit(self):
        error = queue.QueueAPIError(403, {}, "Resource not accessible by integration")
        with patch.object(queue, "api", side_effect=error):
            with self.assertRaises(queue.QueueAPIError):
                recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))

    def test_main_writes_rate_limit_retry_metadata_to_step_summary_and_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "output.txt"
            summary_path = Path(directory) / "summary.md"
            summary = {
                "repository_stale_inventory": {"available": True, "cancelled_run_ids": []},
                "repository_inventory_deferred": False,
                "queue_worker_recovery": {
                    "workflow_id": None,
                    "queued_before": None,
                    "in_progress_before": None,
                    "cancelled_run_ids": [],
                    "skipped": [],
                    "queued_after": None,
                    "in_progress_after": None,
                    "dispatch_required": False,
                    "rate_limit_deferred": True,
                    "http_status": 403,
                    "rate_limit_headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1797488280"},
                    "retry_at": "2026-12-16T06:18:00Z",
                },
            }
            with patch.dict(os.environ, {
                "GH_TOKEN": "test-token",
                "GITHUB_REPOSITORY": "owner/repo",
                "GITHUB_OUTPUT": str(output_path),
                "GITHUB_STEP_SUMMARY": str(summary_path),
            }):
                with patch("scripts.recover_stale_queue_runs.reconcile_recovery", return_value=summary):
                    self.assertEqual(main(), 0)
            output = output_path.read_text(encoding="utf-8")
            step_summary = summary_path.read_text(encoding="utf-8")
            self.assertIn("dispatch_required=false", output)
            self.assertIn("rate_limit_deferred=true", output)
            self.assertIn("rate_limit_retry_at=2026-12-16T06:18:00Z", output)
            self.assertIn("x-ratelimit-remaining", output)
            self.assertIn("Queue wake deferred by explicit GitHub rate limit", step_summary)
            self.assertIn("Retry at (UTC): 2026-12-16T06:18:00Z", step_summary)
            self.assertNotIn("API rate limit exceeded", step_summary)

    def test_incomplete_repository_inventory_does_not_block_exact_queue_worker_recovery(self):
        repository_inventory = {"available": False, "error_type": "QueueAPIError"}
        queue_worker = {
            "workflow_id": 77,
            "queued_before": 0,
            "in_progress_before": 0,
            "cancelled_run_ids": [],
            "skipped": [],
            "queued_after": 0,
            "in_progress_after": 0,
            "dispatch_required": True,
        }
        pending_inventory = {"available": True, "sample_limited": False, "cancelled_run_ids": [], "outcomes": []}
        with patch.object(
            queue, "repository_queued_run_inventory", return_value=repository_inventory
        ) as inventory:
            with patch(
                "scripts.recover_stale_queue_runs.repository_pending_queue_drain_inventory",
                return_value=pending_inventory,
            ) as queue_drain:
                with patch(
                    "scripts.recover_stale_queue_runs.repository_pending_noop_batch_admission_inventory",
                    return_value=pending_inventory,
                ) as pending:
                    with patch(
                        "scripts.recover_stale_queue_runs.recover_queue_worker",
                        return_value=queue_worker,
                    ) as worker:
                        result = reconcile_recovery(
                            "token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z")
                        )
        inventory.assert_called_once()
        queue_drain.assert_called_once_with("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        pending.assert_called_once_with("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        worker.assert_called_once_with("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertTrue(result["repository_inventory_deferred"])
        self.assertTrue(result["queue_worker_recovery"]["dispatch_required"])

    def test_stale_zero_job_queue_worker_is_cancelled_and_one_wake_is_authorized(self):
        fake = FakeGitHub()
        with patch.object(queue, "api", side_effect=fake), patch.object(queue.time, "sleep", return_value=None):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertEqual(result["cancelled_run_ids"], [9001])
        self.assertEqual(result["queued_after"], 0)
        self.assertEqual(result["in_progress_after"], 0)
        self.assertTrue(result["dispatch_required"])
        self.assertIn(("POST", "/repos/owner/repo/actions/runs/9001/cancel"), fake.calls)

    def test_stale_queued_worker_with_assigned_jobs_is_not_cancelled(self):
        fake = FakeGitHub(jobs=[{"id": 55, "status": "queued"}])
        with patch.object(queue, "api", side_effect=fake), patch.object(queue.time, "sleep", return_value=None):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["queued_after"], 1)
        self.assertFalse(result["dispatch_required"])
        self.assertNotIn(("POST", "/repos/owner/repo/actions/runs/9001/cancel"), fake.calls)

    def test_in_progress_worker_is_never_cancelled_or_overlapped(self):
        active = {
            "id": 9002,
            "workflow_id": 77,
            "path": ".github/workflows/gateway-inbox-queue.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "created_at": OLD,
            "status": "in_progress",
            "name": "Gateway Issue Inbox Apply queue",
        }
        fake = FakeGitHub(in_progress=[active])
        fake.run["status"] = "completed"
        with patch.object(queue, "api", side_effect=fake):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["in_progress_after"], 1)
        self.assertFalse(result["dispatch_required"])
        self.assertFalse(any(method == "POST" for method, _ in fake.calls))

    def test_force_cancel_is_scoped_to_exact_main_queue_workflow(self):
        fake = FakeGitHub()
        fake.run["path"] = ".github/workflows/other-workflow.yml"
        with patch.object(queue, "api", side_effect=fake), patch.object(queue.time, "sleep", return_value=None):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["queued_after"], 1)
        self.assertFalse(result["dispatch_required"])
        self.assertEqual(result["skipped"], [{"run_id": 9001, "reason": "not_exact_queue_worker"}])
        self.assertFalse(any(method == "POST" for method, _ in fake.calls))

    def test_queue_worker_cancel_409_uses_force_cancel_after_exact_zero_job_recheck(self):
        class ConflictGitHub(FakeGitHub):
            def __call__(self, token, method, path, payload=None):
                if path.endswith("/actions/runs/9001/cancel") and method == "POST":
                    self.calls.append((method, path))
                    raise queue.QueueAPIError(409, {}, "conflict")
                return super().__call__(token, method, path, payload)

        fake = ConflictGitHub()
        with patch.object(queue, "api", side_effect=fake), patch.object(queue.time, "sleep", return_value=None):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertEqual(result["cancelled_run_ids"], [9001])
        self.assertEqual(result["queued_after"], 0)
        self.assertTrue(result["dispatch_required"])
        self.assertIn(("POST", "/repos/owner/repo/actions/runs/9001/cancel"), fake.calls)
        self.assertIn(("POST", "/repos/owner/repo/actions/runs/9001/force-cancel"), fake.calls)

    def test_delete_409_dispatches_one_serialized_replacement_after_exact_zero_job_readback(self):
        fake = FakeGitHub(cancel_conflicts=True, delete_conflicts=True)
        with patch.object(queue, "api", side_effect=fake), patch.object(queue.time, "sleep", return_value=None):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["deleted_run_ids"], [])
        self.assertEqual(result["queued_after"], 1)
        self.assertEqual(result["in_progress_after"], 0)
        self.assertTrue(result["dispatch_required"])
        self.assertEqual(result["replacement_dispatch_run_id"], 9001)
        self.assertEqual(result["skipped"], [{"run_id": 9001, "reason": "delete_conflict_replacement_candidate"}])
        self.assertIn(("POST", "/repos/owner/repo/actions/runs/9001/cancel"), fake.calls)
        self.assertIn(("POST", "/repos/owner/repo/actions/runs/9001/force-cancel"), fake.calls)
        self.assertIn(("DELETE", "/repos/owner/repo/actions/runs/9001"), fake.calls)
        self.assertGreaterEqual(sum(1 for method, path in fake.calls if method == "GET" and path.endswith("/actions/runs/9001/jobs?per_page=100")), 4)

    def test_delete_success_requires_404_readback_before_replacement(self):
        fake = FakeGitHub(cancel_conflicts=True)
        with patch.object(queue, "api", side_effect=fake), patch.object(queue.time, "sleep", return_value=None):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertEqual(result["deleted_run_ids"], [9001])
        self.assertEqual(result["queued_after"], 0)
        self.assertTrue(result["dispatch_required"])
        self.assertIsNone(result["replacement_dispatch_run_id"])
        self.assertTrue(fake.deleted)

    def test_status_filtered_total_count_is_not_treated_as_filtered_run_count(self):
        fake = FakeGitHub()
        original = fake.__call__

        def filtered_api(token, method, path, payload=None):
            if "/actions/workflows/77/runs?status=queued" in path:
                runs = [fake.run] if fake.run["status"] == "queued" else []
                return {"total_count": 2, "workflow_runs": runs}, {}
            if "/actions/workflows/77/runs?status=in_progress" in path:
                return {"total_count": 2, "workflow_runs": []}, {}
            return original(token, method, path, payload)

        with patch.object(queue, "api", side_effect=filtered_api), patch.object(queue.time, "sleep", return_value=None):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertEqual(result["cancelled_run_ids"], [9001])
        self.assertTrue(result["dispatch_required"])

    def test_empty_status_filtered_page_is_complete_even_with_nonzero_workflow_total(self):
        fake = FakeGitHub()

        def empty_filtered_api(token, method, path, payload=None):
            if path.endswith("/actions/workflows/gateway-inbox-queue.yml"):
                return fake.workflow, {}
            if "/actions/workflows/77/runs?status=queued" in path:
                return {"total_count": 1, "workflow_runs": []}, {}
            if "/actions/workflows/77/runs?status=in_progress" in path:
                return {"total_count": 1, "workflow_runs": []}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=empty_filtered_api):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"))
        self.assertEqual(result["queued_before"], 0)
        self.assertEqual(result["in_progress_before"], 0)
        self.assertTrue(result["dispatch_required"])

    def test_missing_link_with_full_page_retries_empty_filtered_continuation(self):
        runs = [
            {"id": 1000 + index, "status": "queued", "created_at": OLD}
            for index in range(WORKFLOW_RUN_PAGE_SIZE)
        ]
        calls = []
        responses = [
            ({"total_count": 5000, "workflow_runs": runs}, {}),
            ({"total_count": 5000, "workflow_runs": []}, {}),
            ({"total_count": WORKFLOW_RUN_PAGE_SIZE, "workflow_runs": runs}, {}),
        ]

        def paged_api(token, method, path, payload=None):
            calls.append(path)
            return responses.pop(0)

        with patch.object(queue, "api", side_effect=paged_api), patch(
            "scripts.recover_stale_queue_runs.time.sleep", return_value=None
        ):
            result = _workflow_runs("token", "owner", "repo", 77, "queued")
        self.assertEqual(len(result), WORKFLOW_RUN_PAGE_SIZE)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], calls[2])
        self.assertIn("page=2", calls[1])

    def test_recent_queued_worker_is_not_cancelled(self):
        fake = FakeGitHub()
        fake.run["created_at"] = RECENT
        with patch.object(queue, "api", side_effect=fake):
            result = recover_queue_worker("token", "owner", "repo", queue.epoch("2026-12-16T06:16:30Z"))
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["queued_after"], 1)
        self.assertFalse(result["dispatch_required"])
        self.assertFalse(any(method == "POST" for method, _ in fake.calls))


class ExactStaleRunRecoveryTests(unittest.TestCase):
    def test_exact_closed_pr_run_is_deleted_after_cancel_conflict_and_404_readback(self):
        run = {
            "id": 47899537455,
            "workflow_id": 88,
            "path": ".github/workflows/policy.yml",
            "event": "pull_request",
            "head_branch": "fix/issue-136-pin-gateway-contracts",
            "created_at": OLD,
            "status": "queued",
            "name": "Repository policy",
        }
        state = {"deleted": False}
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if path.endswith(f"/actions/runs/{run['id']}") and method == "GET":
                if state["deleted"]:
                    raise queue.QueueAPIError(404, {}, "not found")
                return dict(run), {}
            if "/pulls?state=all&head=" in path:
                return [{"number": 174, "state": "closed", "merged_at": None}], {}
            if path.endswith("/branches/fix%2Fissue-136-pin-gateway-contracts"):
                raise queue.QueueAPIError(404, {}, "not found")
            if path.endswith(f"/actions/runs/{run['id']}/jobs?per_page=100"):
                return {"total_count": 0, "jobs": []}, {}
            if path.endswith(f"/actions/runs/{run['id']}/cancel") and method == "POST":
                raise queue.QueueAPIError(409, {}, "provider conflict")
            if path.endswith(f"/actions/runs/{run['id']}") and method == "DELETE":
                state["deleted"] = True
                return {}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = recover_exact_stale_run(
                "token", "owner", "repo", run["id"], queue.epoch("2026-12-16T06:16:00Z")
            )
        self.assertEqual(result["outcome"], "deleted_verified")
        self.assertEqual(result["source_pr_numbers"], [174])
        self.assertIn(("DELETE", f"/repos/owner/repo/actions/runs/{run['id']}"), calls)
        self.assertTrue(calls[-1][0] == "GET" and calls[-1][1].endswith(f"/actions/runs/{run['id']}"))

    def test_exact_run_with_open_pr_is_never_cancelled_or_deleted(self):
        run = {
            "id": 47899537455,
            "workflow_id": 88,
            "path": ".github/workflows/policy.yml",
            "event": "pull_request",
            "head_branch": "active-branch",
            "created_at": OLD,
            "status": "queued",
        }
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if path.endswith(f"/actions/runs/{run['id']}") and method == "GET":
                return dict(run), {}
            if "/pulls?state=all&head=" in path:
                return [{"number": 174, "state": "open", "merged_at": None}], {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = recover_exact_stale_run(
                "token", "owner", "repo", run["id"], queue.epoch("2026-12-16T06:16:00Z")
            )
        self.assertEqual(result["outcome"], "source_pr_active_or_ambiguous")
        self.assertFalse(any(method in {"POST", "DELETE"} for method, _ in calls))

    def test_exact_run_with_assigned_jobs_is_never_cancelled_or_deleted(self):
        run = {
            "id": 47899537455,
            "workflow_id": 88,
            "path": ".github/workflows/policy.yml",
            "event": "pull_request",
            "head_branch": "retired-branch",
            "created_at": OLD,
            "status": "queued",
        }
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if path.endswith(f"/actions/runs/{run['id']}") and method == "GET":
                return dict(run), {}
            if "/pulls?state=all&head=" in path:
                return [{"number": 174, "state": "closed", "merged_at": None}], {}
            if path.endswith("/branches/retired-branch"):
                raise queue.QueueAPIError(404, {}, "not found")
            if path.endswith(f"/actions/runs/{run['id']}/jobs?per_page=100"):
                return {"total_count": 1, "jobs": [{"id": 9}]}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = recover_exact_stale_run(
                "token", "owner", "repo", run["id"], queue.epoch("2026-12-16T06:16:00Z")
            )
        self.assertEqual(result["outcome"], "assigned_jobs")
        self.assertFalse(any(method in {"POST", "DELETE"} for method, _ in calls))

    def test_exact_run_id_parser_is_bounded_and_rejects_duplicates(self):
        self.assertEqual(parse_exact_stale_run_ids("12, 34"), [12, 34])
        with self.assertRaisesRegex(ValueError, "unique"):
            parse_exact_stale_run_ids("12,12")
        with self.assertRaisesRegex(ValueError, "one to five"):
            parse_exact_stale_run_ids("1,2,3,4,5,6")


class RepositoryStaleRunCancellationTests(unittest.TestCase):
    def test_terminal_source_and_zero_jobs_are_required_before_repository_run_cancel(self):
        run = {
            "id": 42,
            "workflow_id": 88,
            "path": ".github/workflows/repository-policy.yml",
            "event": "pull_request",
            "head_branch": "deleted-branch",
            "created_at": OLD,
            "status": "queued",
            "name": "Repository policy",
            "display_title": "Repository policy / pull/123",
        }
        state = {"run": dict(run)}
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if path == "/repos/owner/repo/actions/runs?status=queued&per_page=100":
                return {"total_count": 1, "workflow_runs": [run]}, {}
            if path.startswith("/search/issues?"):
                return {"items": []}, {}
            if path.startswith("/repos/owner/repo/pulls?"):
                return [], {}
            if path.endswith("/branches/deleted-branch"):
                raise queue.QueueAPIError(404, {}, "not found")
            if path.endswith("/actions/runs/42/jobs?per_page=100"):
                return {"total_count": 0, "jobs": []}, {}
            if path.endswith("/actions/runs/42") and method == "GET":
                return dict(state["run"]), {}
            if path.endswith("/actions/runs/42/cancel") and method == "POST":
                state["run"]["status"] = "completed"
                state["run"]["conclusion"] = "cancelled"
                return {}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api), patch.object(queue.time, "sleep", return_value=None):
            result = queue.repository_queued_run_inventory(
                "token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"), cancel_stale=True
            )
        self.assertTrue(result["available"])
        self.assertEqual(result["cancelled_run_ids"], [42])
        self.assertEqual(result["inventory"][0]["classification"], "stale_cancelled")
        self.assertIn(("POST", "/repos/owner/repo/actions/runs/42/cancel"), calls)

    def test_closed_prior_409_request_is_retried_only_after_exact_zero_job_readback(self):
        import urllib.parse
        run = {
            "id": 45,
            "workflow_id": 88,
            "path": ".github/workflows/repository-policy.yml",
            "event": "pull_request",
            "head_branch": "deleted-branch",
            "created_at": OLD,
            "status": "queued",
            "name": "Repository policy",
            "display_title": "Repository policy / pull/126",
        }
        state = {"run": dict(run)}
        cancel_issue = {
            "number": 6710,
            "title": "[Gateway Request] workflow.run.cancel — stale run",
            "state": "closed",
            "body": "gateway-request:v1\\n{}",
            "labels": [{"name": "gateway-request"}],
        }

        def fake_api(token, method, path, payload=None):
            decoded = urllib.parse.unquote_plus(path)
            if path == "/repos/owner/repo/actions/runs?status=queued&per_page=100":
                return {"total_count": 1, "workflow_runs": [run]}, {}
            if path.startswith("/search/issues?"):
                return ({"items": [cancel_issue]} if "workflow.run.cancel" in decoded else {"items": []}), {}
            if path.startswith("/repos/owner/repo/pulls?"):
                return [], {}
            if path.endswith("/branches/deleted-branch"):
                raise queue.QueueAPIError(404, {}, "not found")
            if path.endswith("/actions/runs/45/jobs?per_page=100"):
                return {"total_count": 0, "jobs": []}, {}
            if path.endswith("/actions/runs/45") and method == "GET":
                return dict(state["run"]), {}
            if path.endswith("/actions/runs/45/cancel") and method == "POST":
                state["run"]["status"] = "completed"
                state["run"]["conclusion"] = "cancelled"
                return {}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api), patch.object(queue.time, "sleep", return_value=None):
            result = queue.repository_queued_run_inventory(
                "token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"), cancel_stale=True
            )
        self.assertTrue(result["available"])
        self.assertEqual(result["cancelled_run_ids"], [45])
        self.assertEqual(result["inventory"][0]["prior_cancel_request_numbers"], [6710])
        self.assertEqual(result["inventory"][0]["classification"], "stale_cancelled")

    def test_second_409_is_read_back_and_left_manual_review_without_failing_queue_inventory(self):
        import urllib.parse
        run = {
            "id": 47,
            "workflow_id": 88,
            "path": ".github/workflows/repository-policy.yml",
            "event": "pull_request",
            "head_branch": "deleted-branch",
            "created_at": OLD,
            "status": "queued",
            "name": "Repository policy",
            "display_title": "Repository policy / pull/128",
        }
        cancel_issue = {
            "number": 6713,
            "title": "[Gateway Request] workflow.run.cancel — stale run",
            "state": "closed",
            "body": "gateway-request:v1\\n{}",
            "labels": [{"name": "gateway-request"}],
        }

        def fake_api(token, method, path, payload=None):
            decoded = urllib.parse.unquote_plus(path)
            if path == "/repos/owner/repo/actions/runs?status=queued&per_page=100":
                return {"total_count": 1, "workflow_runs": [run]}, {}
            if path.startswith("/search/issues?"):
                return ({"items": [cancel_issue]} if "workflow.run.cancel" in decoded else {"items": []}), {}
            if path.startswith("/repos/owner/repo/pulls?"):
                return [], {}
            if path.endswith("/branches/deleted-branch"):
                raise queue.QueueAPIError(404, {}, "not found")
            if path.endswith("/actions/runs/47/jobs?per_page=100"):
                return {"total_count": 0, "jobs": []}, {}
            if path.endswith("/actions/runs/47") and method == "GET":
                return dict(run), {}
            if path.endswith("/actions/runs/47/cancel") and method == "POST":
                raise queue.QueueAPIError(409, {}, "conflict")
            if path.endswith("/actions/runs/47") and method == "DELETE":
                raise queue.QueueAPIError(409, {}, "delete conflict")
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = queue.repository_queued_run_inventory(
                "token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"), cancel_stale=True
            )
        self.assertTrue(result["available"])
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["inventory"][0]["classification"], "manual_review_required")
        self.assertEqual(result["inventory"][0]["cancellation"], "conflict_revalidated_manual_review")

    def test_closed_pr_missing_branch_and_zero_job_run_is_deleted_after_cancel_409(self):
        run = {
            "id": 49,
            "workflow_id": 88,
            "path": ".github/workflows/repository-policy.yml",
            "event": "pull_request",
            "head_branch": "retired-branch",
            "created_at": OLD,
            "status": "queued",
            "name": "Repository policy",
            "display_title": "Repository policy / pull/130",
        }
        state = {"run": dict(run), "deleted": False}
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if path == "/repos/owner/repo/actions/runs?status=queued&per_page=100":
                return {"total_count": 1, "workflow_runs": [run]}, {}
            if path.startswith("/search/issues?"):
                return {"items": []}, {}
            if path.startswith("/repos/owner/repo/pulls?"):
                return [{"number": 130, "title": "Retired PR", "state": "closed", "merged_at": None}], {}
            if path.endswith("/branches/retired-branch"):
                raise queue.QueueAPIError(404, {}, "not found")
            if path.endswith("/actions/runs/49/jobs?per_page=100"):
                return {"total_count": 0, "jobs": []}, {}
            if path.endswith("/actions/runs/49") and method == "GET":
                if state["deleted"]:
                    raise queue.QueueAPIError(404, {}, "not found")
                return dict(state["run"]), {}
            if path.endswith("/actions/runs/49/cancel") and method == "POST":
                raise queue.QueueAPIError(409, {}, "conflict")
            if path.endswith("/actions/runs/49") and method == "DELETE":
                state["deleted"] = True
                return {}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = queue.repository_queued_run_inventory(
                "token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"), cancel_stale=True
            )
        self.assertTrue(result["available"])
        self.assertEqual(result["deleted_run_ids"], [49])
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["inventory"][0]["classification"], "stale_deleted")
        self.assertIn(("DELETE", "/repos/owner/repo/actions/runs/49"), calls)
        self.assertTrue(calls[-1][0] == "GET" and calls[-1][1].endswith("/actions/runs/49"))

    def test_open_prior_cancel_request_remains_manual_review(self):
        import urllib.parse
        run = {
            "id": 46,
            "workflow_id": 88,
            "path": ".github/workflows/repository-policy.yml",
            "event": "pull_request",
            "head_branch": "deleted-branch",
            "created_at": OLD,
            "status": "queued",
            "name": "Repository policy",
            "display_title": "Repository policy / pull/127",
        }
        cancel_issue = {
            "number": 6712,
            "title": "[Gateway Request] workflow.run.cancel — stale run",
            "state": "open",
            "body": "gateway-request:v1\\n{}",
            "labels": [{"name": "gateway-request"}],
        }
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            decoded = urllib.parse.unquote_plus(path)
            if path == "/repos/owner/repo/actions/runs?status=queued&per_page=100":
                return {"total_count": 1, "workflow_runs": [run]}, {}
            if path.startswith("/search/issues?"):
                return ({"items": [cancel_issue]} if "workflow.run.cancel" in decoded else {"items": []}), {}
            if path.startswith("/repos/owner/repo/pulls?"):
                return [], {}
            if path.endswith("/branches/deleted-branch"):
                raise queue.QueueAPIError(404, {}, "not found")
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = queue.repository_queued_run_inventory(
                "token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"), cancel_stale=True
            )
        self.assertTrue(result["available"])
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["inventory"][0]["classification"], "manual_review_required")
        self.assertFalse(any(method == "POST" for method, _ in calls))

    def test_sample_limited_repository_inventory_defers_broad_cancellation(self):
        run = {
            "id": 48,
            "workflow_id": 88,
            "path": ".github/workflows/repository-policy.yml",
            "event": "pull_request",
            "head_branch": "deleted-branch",
            "created_at": OLD,
            "status": "queued",
            "name": "Repository policy",
            "display_title": "Repository policy / pull/129",
        }
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if path == "/repos/owner/repo/actions/runs?status=queued&per_page=100":
                return {"total_count": 2, "workflow_runs": [run]}, {}
            if path.startswith("/search/issues?"):
                return {"items": []}, {}
            if path.startswith("/repos/owner/repo/pulls?"):
                return [], {}
            if path.endswith("/branches/deleted-branch"):
                raise queue.QueueAPIError(404, {}, "not found")
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api), patch.object(queue, "cancel_verified_stale_queued_run", return_value="cancelled_verified") as cancel:
            result = queue.repository_queued_run_inventory(
                "token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"), cancel_stale=True
            )
        self.assertTrue(result["available"])
        self.assertTrue(result["sample_limited"])
        self.assertTrue(result["cleanup_deferred"])
        self.assertEqual(result["cancelled_run_ids"], [48])
        self.assertEqual(result["inventory"][0]["classification"], "stale_cancelled")
        cancel.assert_called_once()

    def test_unknown_source_state_is_ambiguous_and_never_cancelled(self):
        run = {
            "id": 44,
            "workflow_id": 88,
            "path": ".github/workflows/repository-policy.yml",
            "event": "pull_request",
            "head_branch": "uncertain-branch",
            "created_at": OLD,
            "status": "queued",
            "name": "Repository policy",
            "display_title": "Repository policy / pull/125",
        }
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if path == "/repos/owner/repo/actions/runs?status=queued&per_page=100":
                return {"total_count": 1, "workflow_runs": [run]}, {}
            if path.startswith("/search/issues?"):
                return {"items": []}, {}
            if path.startswith("/repos/owner/repo/pulls?"):
                return [{"number": 125, "title": "Unknown", "state": "unknown", "merged_at": None}], {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = queue.repository_queued_run_inventory(
                "token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"), cancel_stale=True
            )
        self.assertTrue(result["available"])
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["inventory"][0]["classification"], "ambiguous")
        self.assertFalse(any(method == "POST" for method, _ in calls))

    def test_open_or_ambiguous_source_remains_untouched(self):
        run = {
            "id": 43,
            "workflow_id": 88,
            "path": ".github/workflows/repository-policy.yml",
            "event": "pull_request",
            "head_branch": "active-branch",
            "created_at": OLD,
            "status": "queued",
            "name": "Repository policy",
            "display_title": "Repository policy / pull/124",
        }

        def fake_api(token, method, path, payload=None):
            if path == "/repos/owner/repo/actions/runs?status=queued&per_page=100":
                return {"total_count": 1, "workflow_runs": [run]}, {}
            if path.startswith("/search/issues?"):
                return {"items": []}, {}
            if path.startswith("/repos/owner/repo/pulls?"):
                return [{"number": 124, "title": "Active", "state": "open", "merged_at": None}], {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = queue.repository_queued_run_inventory(
                "token", "owner", "repo", queue.epoch("2026-12-16T06:16:00Z"), cancel_stale=True
            )
        self.assertTrue(result["available"])
        self.assertEqual(result["cancelled_run_ids"], [])
        self.assertEqual(result["inventory"][0]["classification"], "active")


    def test_workflow_run_inventory_follows_next_link_and_exhausts_all_pages(self):
        first = {
            "total_count": 101,
            "workflow_runs": [{"id": run_id} for run_id in range(1, 101)],
        }
        second = {"total_count": 101, "workflow_runs": [{"id": 101}]}
        link = (
            '<https://api.github.com/repos/owner/repo/actions/workflows/77/runs'
            '?status=queued&per_page=100&page=2>; rel="next"'
        )
        responses = [(first, {"link": link}), (second, {})]
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append(path)
            return responses.pop(0)

        with patch.object(queue, "api", side_effect=fake_api):
            runs = _workflow_runs("token", "owner", "repo", 77, "queued")

        self.assertEqual(len(runs), 101)
        self.assertEqual([run["id"] for run in runs], list(range(1, 102)))
        self.assertEqual(len(calls), 2)
        self.assertIn("page=2", calls[1])

    def test_workflow_run_inventory_synthesizes_exact_next_page_when_link_header_is_missing(self):
        first = {
            "total_count": 101,
            "workflow_runs": [{"id": run_id} for run_id in range(1, 101)],
        }
        second = {"total_count": 101, "workflow_runs": [{"id": 101}]}
        responses = [(first, {}), (second, {})]
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append(path)
            return responses.pop(0)

        with patch.object(queue, "api", side_effect=fake_api):
            runs = _workflow_runs("token", "owner", "repo", 77, "queued")

        self.assertEqual([run["id"] for run in runs], list(range(1, 102)))
        self.assertEqual(len(calls), 2)
        self.assertIn("status=queued", calls[1])
        self.assertIn("per_page=100", calls[1])
        self.assertIn("page=2", calls[1])

    def test_workflow_run_inventory_treats_empty_filtered_page_as_complete(self):
        payload = {"total_count": 101, "workflow_runs": []}
        with patch.object(queue, "api", return_value=(payload, {})) as api_call:
            runs = _workflow_runs("token", "owner", "repo", 77, "queued")
        self.assertEqual(runs, [])
        self.assertEqual(api_call.call_count, 1)

    def test_workflow_run_inventory_rejects_foreign_pagination_host(self):
        payload = {"total_count": 2, "workflow_runs": [{"id": 1}]}
        headers = {
            "link": (
                '<https://example.invalid/repos/owner/repo/actions/workflows/77/runs'
                '?status=queued&per_page=100&page=2>; rel="next"'
            )
        }
        with patch.object(queue, "api", return_value=(payload, headers)):
            with self.assertRaisesRegex(ValueError, "unexpected API URL"):
                _workflow_runs("token", "owner", "repo", 77, "queued")

    def test_workflow_run_inventory_rejects_duplicate_ids_across_pages(self):
        first = {"total_count": 2, "workflow_runs": [{"id": 1}]}
        second = {"total_count": 2, "workflow_runs": [{"id": 1}]}
        link = (
            '<https://api.github.com/repos/owner/repo/actions/workflows/77/runs'
            '?status=queued&per_page=100&page=2>; rel="next"'
        )
        responses = [(first, {"link": link}), (second, {})]
        with patch.object(queue, "api", side_effect=lambda *args: responses.pop(0)):
            with self.assertRaisesRegex(ValueError, "duplicate run"):
                _workflow_runs("token", "owner", "repo", 77, "queued")


if __name__ == "__main__":
    unittest.main()



class WorkflowRunInventoryRetryTests(unittest.TestCase):
    """Regression coverage for issue #7325's bounded inventory retry."""
    def test_transient_empty_page_restarts_exact_query_once(self):
        full_page = {
            "total_count": 101,
            "workflow_runs": [{"id": run_id} for run_id in range(1, 101)],
        }
        empty_page = {"total_count": 101, "workflow_runs": []}
        stable_page = {
            "total_count": 100,
            "workflow_runs": [{"id": run_id} for run_id in range(1, 101)],
        }
        responses = [(full_page, {}), (empty_page, {}), (stable_page, {})]
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append(path)
            return responses.pop(0)

        with patch.object(queue, "api", side_effect=fake_api), patch(
            "scripts.recover_stale_queue_runs.time.sleep", return_value=None
        ):
            runs = _workflow_runs("token", "owner", "repo", 77, "in_progress")

        self.assertEqual([run["id"] for run in runs], list(range(1, 101)))
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], calls[2])
        self.assertIn("status=in_progress", calls[0])
        self.assertIn("page=2", calls[1])

    def test_persistent_empty_page_still_fails_closed_after_one_retry(self):
        full_page = {
            "total_count": 101,
            "workflow_runs": [{"id": run_id} for run_id in range(1, 101)],
        }
        empty_page = {"total_count": 101, "workflow_runs": []}
        responses = [(full_page, {}), (empty_page, {}), (full_page, {}), (empty_page, {})]
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append(path)
            return responses.pop(0)

        with patch.object(queue, "api", side_effect=fake_api), patch(
            "scripts.recover_stale_queue_runs.time.sleep", return_value=None
        ):
            with self.assertRaisesRegex(ValueError, "made no progress"):
                _workflow_runs("token", "owner", "repo", 77, "queued")

        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[0], calls[2])


class PendingNoopBatchAdmissionInventoryTests(unittest.TestCase):
    def test_inventory_only_attempts_stale_exact_gateway_request_admission_runs(self):
        now = queue.epoch("2026-12-16T06:16:00Z")
        request_run = {
            "id": 9101,
            "workflow_id": 88,
            "path": ".github/workflows/gateway-inbox-batch-admission.yml",
            "event": "issues",
            "head_branch": "main",
            "created_at": OLD,
            "status": "pending",
            "name": "Gateway Batch admission",
            "display_title": "[Gateway Request] GH-019 read live evaluator protection",
        }
        batch_run = {
            **request_run,
            "id": 9102,
            "display_title": "[Gateway Batch] five-worker read cohort",
        }
        other_run = {**request_run, "id": 9103, "path": ".github/workflows/other.yml"}
        with patch.object(
            queue,
            "api_with_workflow_job_token",
            return_value=({"total_count": 3, "workflow_runs": [request_run, batch_run, other_run]}, {}),
        ):
            with patch(
                "scripts.recover_stale_queue_runs.cancel_pending_noop_batch_admission",
                return_value={"run_id": 9101, "outcome": "cancelled_verified"},
            ) as cancel:
                result = repository_pending_noop_batch_admission_inventory(
                    "token", "owner", "repo", now
                )

        cancel.assert_called_once_with("token", "owner", "repo", request_run, now)
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(result["cancelled_run_ids"], [9101])
        self.assertEqual(result["attempted_count"], 1)

class PendingNoopBatchAdmissionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.run = {
            "id": 9002,
            "workflow_id": 88,
            "path": ".github/workflows/gateway-inbox-batch-admission.yml",
            "event": "issues",
            "head_branch": "main",
            "head_sha": "abc123",
            "created_at": OLD,
            "status": "pending",
            "name": "Gateway Batch admission",
            "display_title": "[Gateway Request] GH-019 read live agent-native evaluator protection",
        }
        self.issue = {
            "number": 18279,
            "title": self.run["display_title"],
            "state": "open",
            "body": "gateway-request:v1\n{}",
        }
        self.now = queue.epoch("2026-12-16T06:16:00Z")

    def test_exact_gateway_request_pending_run_force_cancels_after_409_without_deleting(self):
        calls = []
        live_run = dict(self.run)

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if method == "GET" and path.startswith("/search/issues?q="):
                if "workflow.run.cancel" in path:
                    return {"items": []}, {}
                return {"items": [self.issue]}, {}
            if method == "GET" and path.endswith("/actions/runs/9002/jobs?per_page=100"):
                return {"total_count": 0, "jobs": []}, {}
            if method == "GET" and path.endswith("/actions/runs/9002"):
                return dict(live_run), {}
            if method == "POST" and path.endswith("/actions/runs/9002/cancel"):
                raise queue.QueueAPIError(409, {}, "pending run not cancellable by normal endpoint")
            if method == "POST" and path.endswith("/actions/runs/9002/force-cancel"):
                live_run.update({"status": "completed", "conclusion": "cancelled"})
                return {}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = cancel_pending_noop_batch_admission(
                "token", "owner", "repo", self.run, self.now
            )

        self.assertEqual(result["outcome"], "cancelled_verified")
        self.assertEqual(result["source_issue_number"], 18279)
        self.assertIn(("POST", "/repos/owner/repo/actions/runs/9002/force-cancel"), calls)
        self.assertFalse(any(method == "DELETE" for method, _ in calls))
        self.assertEqual(sum(path.endswith("/actions/runs/9002/jobs?per_page=100") for _, path in calls), 2)

    def test_batch_issue_body_is_never_cancelled(self):
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if method == "GET" and path.startswith("/search/issues?q="):
                return {"items": [{**self.issue, "body": "gateway-batch:v1\n{}"}]}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = cancel_pending_noop_batch_admission(
                "token", "owner", "repo", self.run, self.now
            )

        self.assertEqual(result["outcome"], "source_issue_not_gateway_request")
        self.assertFalse(any(method == "POST" for method, _ in calls))

    def test_pending_run_with_assigned_job_is_not_cancelled(self):
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if method == "GET" and path.startswith("/search/issues?q="):
                if "workflow.run.cancel" in path:
                    return {"items": []}, {}
                return {"items": [self.issue]}, {}
            if method == "GET" and path.endswith("/actions/runs/9002/jobs?per_page=100"):
                return {"total_count": 1, "jobs": [{"id": 7}]}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = cancel_pending_noop_batch_admission(
                "token", "owner", "repo", self.run, self.now
            )

        self.assertEqual(result["outcome"], "assigned_jobs")
        self.assertFalse(any(method == "POST" for method, _ in calls))

    def test_exact_recovery_routes_pending_issue_event_to_narrow_noop_handler(self):
        with patch.object(queue, "api", return_value=(dict(self.run), {})):
            with patch(
                "scripts.recover_stale_queue_runs.cancel_pending_noop_batch_admission",
                return_value={"run_id": 9002, "outcome": "cancelled_verified"},
            ) as handler:
                result = recover_exact_stale_run("token", "owner", "repo", 9002, self.now)

        self.assertEqual(result["outcome"], "cancelled_verified")
        handler.assert_called_once_with("token", "owner", "repo", self.run, self.now)

    def test_force_cancel_conflict_requires_manual_review_without_delete(self):
        calls = []
        live_run = dict(self.run)

        def fake_api(token, method, path, payload=None):
            calls.append((method, path))
            if method == "GET" and path.startswith("/search/issues?q="):
                if "workflow.run.cancel" in path:
                    return {"items": []}, {}
                return {"items": [self.issue]}, {}
            if method == "GET" and path.endswith("/actions/runs/9002/jobs?per_page=100"):
                return {"total_count": 0, "jobs": []}, {}
            if method == "GET" and path.endswith("/actions/runs/9002"):
                return dict(live_run), {}
            if method == "POST" and path.endswith("/actions/runs/9002/cancel"):
                raise queue.QueueAPIError(409, {}, "cancel conflict")
            if method == "POST" and path.endswith("/actions/runs/9002/force-cancel"):
                raise queue.QueueAPIError(409, {}, "force-cancel conflict")
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = cancel_pending_noop_batch_admission(
                "token", "owner", "repo", self.run, self.now
            )

        self.assertEqual(result["outcome"], "force_cancel_conflict_manual_review")
        self.assertFalse(any(method == "DELETE" for method, _ in calls))


class PendingQueueDrainInventoryTests(unittest.TestCase):
    def setUp(self):
        self.now = queue.epoch("2026-12-28T05:45:00Z")

    def run_item(self, run_id, created_at, *, title_prefix="queue-drain", path=None):
        title = f"Gateway Issue Inbox Apply queue / {title_prefix}-{run_id}"
        return {
            "id": run_id,
            "workflow_id": 77,
            "name": title,
            "display_title": title,
            "path": path or ".github/workflows/gateway-inbox-queue.yml",
            "event": "workflow_dispatch",
            "status": "pending",
            "head_branch": "main",
            "head_sha": "abc123",
            "created_at": created_at,
        }

    def test_keeps_newest_and_cancels_only_older_duplicate_queue_drains(self):
        runs = [
            self.run_item(9101, "2026-12-28T05:15:00Z"),
            self.run_item(9102, "2026-12-28T05:20:00Z"),
            self.run_item(9103, "2026-12-28T05:44:00Z"),
            self.run_item(9104, "2026-12-28T05:10:00Z", title_prefix="queue-target-terminal"),
        ]
        payload = {"total_count": len(runs), "workflow_runs": runs}
        with patch.object(queue, "api_with_workflow_job_token", return_value=(payload, {})):
            with patch(
                "scripts.recover_stale_queue_runs.cancel_pending_queue_drain_run",
                side_effect=lambda token, owner, name, run, now: {
                    "run_id": run["id"], "outcome": "cancelled_verified"
                },
            ) as cancel:
                result = repository_pending_queue_drain_inventory(
                    "token", "owner", "repo", self.now
                )

        self.assertEqual(result["keeper_run_id"], 9103)
        self.assertEqual(result["candidate_count"], 3)
        self.assertEqual(result["cancelled_run_ids"], [9102, 9101])
        self.assertEqual(cancel.call_count, 2)
        self.assertFalse(result["sample_limited"])

    def test_preserves_recent_duplicate_and_non_queue_workflows(self):
        runs = [
            self.run_item(9201, "2026-12-28T05:44:30Z"),
            self.run_item(9202, "2026-12-28T05:43:30Z"),
            self.run_item(
                9203,
                "2026-12-28T05:10:00Z",
                title_prefix="queue-target-terminal",
            ),
            self.run_item(
                9204,
                "2026-12-28T05:10:00Z",
                path=".github/workflows/gateway-inbox-apply.yml",
            ),
        ]
        payload = {"total_count": len(runs), "workflow_runs": runs}
        with patch.object(queue, "api_with_workflow_job_token", return_value=(payload, {})):
            with patch("scripts.recover_stale_queue_runs.cancel_pending_queue_drain_run") as cancel:
                result = repository_pending_queue_drain_inventory(
                    "token", "owner", "repo", self.now
                )

        self.assertEqual(result["keeper_run_id"], 9201)
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["eligible_duplicate_count"], 0)
        self.assertEqual(result["cancelled_run_ids"], [])
        cancel.assert_not_called()

    def test_inventory_caps_each_invocation_at_ten_verified_cancellations(self):
        runs = [
            self.run_item(
                9300 + index,
                f"2026-12-28T05:{index:02d}:00Z",
            )
            for index in range(13)
        ]
        payload = {"total_count": len(runs), "workflow_runs": runs}
        with patch.object(queue, "api_with_workflow_job_token", return_value=(payload, {})):
            with patch(
                "scripts.recover_stale_queue_runs.cancel_pending_queue_drain_run",
                side_effect=lambda token, owner, name, run, now: {
                    "run_id": run["id"], "outcome": "cancelled_verified"
                },
            ) as cancel:
                result = repository_pending_queue_drain_inventory(
                    "token", "owner", "repo", self.now
                )

        self.assertEqual(result["attempted_count"], 10)
        self.assertEqual(len(result["cancelled_run_ids"]), 10)
        self.assertEqual(cancel.call_count, 10)
        self.assertTrue(result["sample_limited"])

    def test_cancel_helper_refuses_queue_drain_run_with_assigned_jobs(self):
        run = self.run_item(9401, "2026-12-28T05:15:00Z")

        def fake_api(token, method, path, payload=None):
            if method == "GET" and path.endswith("/actions/runs/9401/jobs?per_page=100"):
                return {"total_count": 1, "jobs": [{"id": 7}]}, {}
            raise AssertionError(f"Unexpected GitHub API call: {method} {path}")

        with patch.object(queue, "api", side_effect=fake_api):
            result = cancel_pending_queue_drain_run(
                "token", "owner", "repo", run, self.now
            )

        self.assertEqual(result["outcome"], "assigned_jobs")


