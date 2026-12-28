import json
import os
import subprocess
import sys
import unittest
import tempfile
from datetime import datetime, timezone
from unittest.mock import patch
from pathlib import Path

from scripts import recover_unadmitted_gateway_requests as recovery


NOW = 2_000_000_000


def issue(number=10, *, created=None, labels=None):
    return {
        "number": number,
        "state": "open",
        "created_at": created or "2020-01-01T00:00:00Z",
        "body": "gateway-request:v1\n" + json.dumps({
            "schema_version": 1, "request_id": f"request-{number}",
            "operation": "workflow.dispatch",
            "target": {"repository": "owner/target"},
            "params": {"workflow": "build.yml", "ref": "main", "inputs": {}},
        }),
        "labels": [{"name": value} for value in (labels or [])],
    }


def metadata(number=10, *, labels=None):
    return {
        "number": number,
        "labels": {"nodes": [{"name": value} for value in (labels or [])]},
    }


def graphql_search(total, nodes, *, has_next=False):
    return {
        "data": {
            "search": {
                "issueCount": total,
                "pageInfo": {"hasNextPage": has_next},
                "nodes": nodes,
            }
        }
    }


def recovery_comment(attempt=1, *, at=None):
    at = at or datetime.fromtimestamp(NOW - 3600, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return {"body": recovery.RECOVERY_MARKER + "\n" + json.dumps({
        "issue_number": 10, "attempt": attempt, "status": "dispatch_accepted", "last_attempt_at": at,
    })}


class UnadmittedGatewayRequestRecoveryTests(unittest.TestCase):
    def test_direct_script_execution_bootstraps_repository_root_without_pythonpath(self):
        root = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("GH_TOKEN", None)
        env["GITHUB_REPOSITORY"] = ""
        result = subprocess.run(
            [sys.executable, str(root / "scripts" / "recover_unadmitted_gateway_requests.py")],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Gateway token and repository are required", result.stderr)
        self.assertNotIn("ModuleNotFoundError", result.stderr)

    def test_only_old_open_unmarked_canonical_request_is_eligible(self):
        eligible, reason = recovery.should_recover_issue(issue(), [], NOW)
        self.assertTrue(eligible)
        self.assertEqual(reason, "eligible")

    def test_recent_finalized_or_already_admitted_requests_are_not_recovered(self):
        recent = issue(created=datetime.fromtimestamp(NOW - 60, timezone.utc).isoformat().replace("+00:00", "Z"))
        self.assertEqual(recovery.should_recover_issue(recent, [], NOW)[1], "too_recent")
        finalized = issue(labels=["gateway-result-unconfirmed"])
        self.assertEqual(recovery.should_recover_issue(finalized, [], NOW)[1], "finalized_or_manual_review")
        admitted = [{"body": "gateway-queue:v1\n{}"}]
        self.assertEqual(recovery.should_recover_issue(issue(), admitted, NOW)[1],
                         "already_has_preview_or_lifecycle_marker")
        previewed = [{"body": "gateway-preview:v1\nStatus: REJECTED"}]
        self.assertEqual(recovery.should_recover_issue(issue(), previewed, NOW)[1],
                         "already_has_preview_or_lifecycle_marker")

    def test_recovery_attempts_obey_backoff_and_escalate_at_limit(self):
        self.assertEqual(recovery.should_recover_issue(issue(), [recovery_comment(1, at=datetime.fromtimestamp(NOW - 60, timezone.utc).isoformat().replace("+00:00", "Z"))], NOW)[1],
                         "recovery_backoff")
        eligible, reason = recovery.should_recover_issue(issue(), [recovery_comment(3)], NOW)
        self.assertTrue(eligible)
        self.assertEqual(reason, "recovery_attempt_limit")

    def test_run_dispatches_exact_issue_and_persists_recovery_receipt(self):
        source = issue()
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path, payload))
            if method == "POST" and path == "/graphql":
                self.assertEqual(set(payload), {"query", "variables"})
                self.assertIsInstance(payload["variables"], dict)
                variables = payload["variables"]
                self.assertEqual(variables["first"], 25)
                query = payload["query"]
                self.assertIn("search(query: $q, type: ISSUE, first: $first)", query)
                self.assertIn("number labels(first: 20)", query)
                self.assertNotIn("body", query)
                self.assertIn('repo:owner/gateway is:issue is:open in:body "gateway-request:v1"', variables["q"])
                for marker in recovery.LIFECYCLE_MARKERS:
                    self.assertIn(f'-in:comments "{marker}"', variables["q"])
                for label in recovery.FINAL_LABELS:
                    self.assertIn(f"-label:{label}", variables["q"])
                self.assertIn("sort:created-asc", variables["q"])
                return graphql_search(1, [metadata(10)]), {}
            if path == "/repos/owner/gateway/issues/10":
                return source, {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/runs?status=queued&per_page=25"):
                return {"total_count": 0, "workflow_runs": []}, {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/runs?status=in_progress&per_page=25"):
                return {"total_count": 0, "workflow_runs": []}, {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/dispatches"):
                return None, {}
            if path.endswith("/issues/10/comments"):
                return {"id": 123}, {}
            raise AssertionError(path)

        with patch.object(recovery.queue, "api", side_effect=fake_api), patch.object(
            recovery.queue, "bounded_pages", return_value=([], True)
        ) as comments_page:
            result = recovery.run("token", "owner/gateway", now=NOW)
        comments_page.assert_called_once_with(
            "token",
            "/repos/owner/gateway/issues/10/comments?per_page=25",
            "owner/gateway",
            "",
            max_pages=recovery.MAX_COMMENT_PAGES,
            max_records=recovery.MAX_COMMENTS_PER_ISSUE,
        )

        self.assertEqual(result["dispatched_issue_numbers"], [10])
        dispatch = next(call for call in calls if call[1].endswith("/gateway-inbox-preview.yml/dispatches"))
        self.assertEqual(dispatch[2], {"ref": "main", "inputs": {"issue_number": "10"}})
        receipt = next(call for call in calls if call[1].endswith("/issues/10/comments"))
        self.assertTrue(receipt[2]["body"].startswith(recovery.RECOVERY_MARKER + "\n"))
        self.assertIn('"attempt": 1', receipt[2]["body"])

    def test_run_reports_incomplete_inventory_from_bounded_search_page(self):
        sources = {number: issue(number) for number in range(10, 35)}
        calls = []
        search_variables = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path, payload))
            if method == "POST" and path == "/graphql":
                self.assertIsInstance(payload["variables"], dict)
                search_variables.append(payload["variables"])
                return graphql_search(26, [metadata(number) for number in range(10, 35)], has_next=True), {}
            if path.startswith("/repos/owner/gateway/issues/") and "/comments" not in path:
                number = int(path.rsplit("/", 1)[1])
                return sources[number], {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/runs?status=queued&per_page=25"):
                return {"total_count": 0, "workflow_runs": []}, {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/runs?status=in_progress&per_page=25"):
                return {"total_count": 0, "workflow_runs": []}, {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/dispatches"):
                return None, {}
            if path.endswith("/comments"):
                return {"id": 123}, {}
            raise AssertionError(path)

        with patch.object(recovery.queue, "api", side_effect=fake_api), patch.object(
            recovery.queue, "bounded_pages", return_value=([], True)
        ):
            result = recovery.run("token", "owner/gateway", now=NOW)

        self.assertEqual(search_variables[0]["first"], 25)
        self.assertIn('repo:owner/gateway is:issue is:open in:body "gateway-request:v1"', search_variables[0]["q"])
        for marker in recovery.LIFECYCLE_MARKERS:
            self.assertIn(f'-in:comments "{marker}"', search_variables[0]["q"])
        for label in recovery.FINAL_LABELS:
            self.assertIn(f"-label:{label}", search_variables[0]["q"])
        self.assertIn("sort:created-asc", search_variables[0]["q"])
        self.assertEqual(result["search_total"], 26)
        self.assertEqual(result["search_page_size"], 25)
        self.assertTrue(result["search_has_next_page"])
        self.assertFalse(result["inventory_complete"])
        self.assertEqual(result["scanned"], 3)
        self.assertEqual(len(result["dispatched_issue_numbers"]), 3)

    def test_run_skips_candidate_when_comment_inventory_is_incomplete(self):
        source = issue()
        def fake_api(token, method, path, payload=None):
            if method == "POST" and path == "/graphql":
                self.assertEqual(payload["variables"]["first"], 25)
                return graphql_search(1, [metadata(10)]), {}
            if path == "/repos/owner/gateway/issues/10":
                return source, {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/runs?status=queued&per_page=25"):
                return {"total_count": 0, "workflow_runs": []}, {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/runs?status=in_progress&per_page=25"):
                return {"total_count": 0, "workflow_runs": []}, {}
            raise AssertionError(path)

        with patch.object(recovery.queue, "api", side_effect=fake_api), patch.object(
            recovery.queue, "bounded_pages", return_value=([], False)
        ):
            result = recovery.run("token", "owner/gateway", now=NOW)

        self.assertEqual(result["dispatched_issue_numbers"], [])
        self.assertEqual(result["skipped"]["comment_inventory_unavailable"], 1)
        self.assertFalse(result["comment_inventory_complete"])
        self.assertFalse(result["inventory_complete"])

    def test_main_exports_bounded_inventory_metadata(self):
        result = {
            "scanned": 3,
            "dispatched_issue_numbers": [10, 11],
            "search_total": 26,
            "search_page_size": 25,
            "search_has_next_page": True,
            "comment_inventory_complete": False,
            "inventory_complete": False,
            "skipped": {},
        }
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            with patch.object(recovery, "run", return_value=result), patch.dict(
                os.environ, {"GITHUB_OUTPUT": str(output), "GH_TOKEN": "token", "GITHUB_REPOSITORY": "owner/gateway"}
            ):
                self.assertEqual(recovery.main(), 0)
            rendered = output.read_text(encoding="utf-8")
        self.assertIn("dispatch_count=2", rendered)
        self.assertIn("scanned=3", rendered)
        self.assertIn("search_total=26", rendered)
        self.assertIn("search_page_size=25", rendered)
        self.assertIn("search_has_next_page=true", rendered)
        self.assertIn("comment_inventory_complete=false", rendered)
        self.assertIn("inventory_complete=false", rendered)

    def test_active_preview_run_prevents_duplicate_dispatch(self):
        source = issue()
        calls = []

        def fake_api(token, method, path, payload=None):
            calls.append((method, path, payload))
            if method == "POST" and path == "/graphql":
                self.assertEqual(payload["variables"]["first"], 25)
                return graphql_search(1, [metadata(10)]), {}
            if path == "/repos/owner/gateway/issues/10":
                return source, {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/runs?status=queued&per_page=25"):
                return {"total_count": 0, "workflow_runs": []}, {}
            if path.endswith("/actions/workflows/gateway-inbox-preview.yml/runs?status=in_progress&per_page=25"):
                return {"total_count": 1, "workflow_runs": [{
                    "event": "workflow_dispatch", "status": "in_progress",
                    "name": "Gateway Issue Inbox preview / issue-10",
                }]}, {}
            raise AssertionError(path)

        with patch.object(recovery.queue, "api", side_effect=fake_api), patch.object(
            recovery.queue, "bounded_pages", return_value=([], True)
        ):
            result = recovery.run("token", "owner/gateway", now=NOW)

        self.assertEqual(result["dispatched_issue_numbers"], [])
        self.assertEqual(result["skipped"]["preview_run_active"], 1)
        self.assertFalse(any(path.endswith("/gateway-inbox-preview.yml/dispatches") for _, path, _ in calls))


if __name__ == "__main__":
    unittest.main()
