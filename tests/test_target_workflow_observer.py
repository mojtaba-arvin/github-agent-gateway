from __future__ import annotations

import hashlib
import json
import os
import unittest
from unittest.mock import patch

from scripts import observe_target_workflows as observer


GATEWAY = "mojtaba-arvin/github-agent-gateway"
TARGET = "mojtaba-arvin/agent-native"
REQUEST_ID = "target-observer-test-01"
BODY = "gateway-request:v1\n" + json.dumps({
    "schema_version": 1,
    "request_id": REQUEST_ID,
    "operation": "workflow.dispatch",
    "target": {"repository": TARGET},
    "params": {},
}, separators=(",", ":"))
DIGEST = hashlib.sha256(BODY.encode()).hexdigest()


def fixture():
    issue = {"number": 7, "body": BODY, "user": {"id": 6056661, "login": "mojtaba-arvin", "type": "User"}}
    marker = {
        "schema_version": 1, "request_id": REQUEST_ID, "request_digest": DIGEST,
        "actor_id": 6056661, "repository": TARGET, "workflow_id": 88,
        "workflow_path": ".github/workflows/ci.yml", "run_id": 123,
        "run_url": f"https://github.com/{TARGET}/actions/runs/123",
        "head_sha": "a" * 40, "head_branch": "main", "target_ref": "main",
        "status": "target_running", "observed_at": "2026-12-11T10:00:00Z",
    }
    comment = {"id": 99, "user": {"id": observer.BOT_ID, "login": observer.BOT_LOGIN},
               "body": observer.MARKER + "\n" + json.dumps(marker)}
    return issue, comment, marker


class ObserverWorkflowTriggerTests(unittest.TestCase):
    def test_apply_completion_wakes_observer_without_self_dispatch_loop(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-target-workflow-observer.yml").read_text(encoding="utf-8")
        self.assertIn("      - Gateway Issue Inbox durable Apply queue", workflow)
        self.assertIn("  schedule:", workflow)
        self.assertIn("  workflow_dispatch:", workflow)
        self.assertNotIn("      - Gateway target workflow lifecycle observer", workflow)


class PaginationSafetyTests(unittest.TestCase):
    def test_canonical_repository_id_path_is_bound_to_exact_repo_and_endpoint(self):
        self.assertTrue(observer.pagination_path_is_allowed(
            "https://api.github.com/repositories/123/issues?per_page=100&page=2",
            "/repos/owner/repo/issues",
            123,
        ))
        self.assertTrue(observer.pagination_path_is_allowed(
            "https://api.github.com/repos/owner/repo/issues?per_page=100&page=2",
            "/repos/owner/repo/issues",
            123,
        ))
        self.assertFalse(observer.pagination_path_is_allowed(
            "https://api.github.com/repositories/456/issues?per_page=100&page=2",
            "/repos/owner/repo/issues",
            123,
        ))
        self.assertFalse(observer.pagination_path_is_allowed(
            "https://api.github.com/repos/owner/repo/pulls?per_page=100&page=2",
            "/repos/owner/repo/issues",
            123,
        ))
        self.assertFalse(observer.pagination_path_is_allowed(
            "https://evil.invalid/repositories/123/issues?per_page=100&page=2",
            "/repos/owner/repo/issues",
            123,
        ))

    @patch("scripts.observe_target_workflows.request")
    def test_paginate_follows_canonical_repository_id_link(self, request):
        request.side_effect = [
            ([{"number": 1}], {
                "link": '<https://api.github.com/repositories/123/issues?per_page=100&page=2>; rel="next"'
            }),
            ([{"number": 2}], {}),
        ]
        items = observer.paginate(
            "token",
            "/repos/owner/repo/issues?per_page=100",
            "/repos/owner/repo/issues",
            123,
        )
        self.assertEqual([item["number"] for item in items], [1, 2])
        self.assertEqual(
            request.call_args_list[1].args[2],
            "/repositories/123/issues?per_page=100&page=2",
        )

    @patch("scripts.observe_target_workflows.request")
    def test_paginate_rejects_foreign_repository_before_following_link(self, request):
        request.return_value = ([], {
            "link": '<https://api.github.com/repositories/456/issues?per_page=100&page=2>; rel="next"'
        })
        with self.assertRaisesRegex(ValueError, "exact repository identity or endpoint"):
            observer.paginate(
                "token",
                "/repos/owner/repo/issues?per_page=100",
                "/repos/owner/repo/issues",
                123,
            )
        self.assertEqual(request.call_count, 1)


class TargetMarkerValidationTests(unittest.TestCase):
    def test_accepts_exact_gateway_authored_marker_and_body_digest(self):
        issue, comment, marker = fixture()
        validated = observer.validate_marker(issue, comment, GATEWAY)
        self.assertEqual(validated["request_id"], REQUEST_ID)
        self.assertEqual(validated["repository"], TARGET)
        self.assertEqual(validated["run_id"], 123)
        self.assertEqual(validated["comment_id"], 99)

    def test_accepts_dispatching_marker_as_nonterminal(self):
        issue, comment, marker = fixture()
        issue["state"] = "closed"
        marker["status"] = "dispatching"
        comment["body"] = observer.MARKER + "\n" + json.dumps(marker)
        validated = observer.validate_marker(issue, comment, GATEWAY)
        self.assertEqual(validated["status"], "dispatching")
        self.assertEqual(validated["run_id"], 123)

    def test_rejects_marker_with_wrong_body_digest_or_actor(self):
        issue, comment, marker = fixture()
        marker["request_digest"] = "0" * 64
        comment["body"] = observer.MARKER + "\n" + json.dumps(marker)
        self.assertIsNone(observer.validate_marker(issue, comment, GATEWAY))
        issue, comment, marker = fixture()
        issue["user"]["id"] = 42
        self.assertIsNone(observer.validate_marker(issue, comment, GATEWAY))

    def test_rejects_foreign_or_noncanonical_run_urls(self):
        issue, comment, marker = fixture()
        marker["run_url"] = "https://github.com/other-org/other-repo/actions/runs/123"
        comment["body"] = observer.MARKER + "\n" + json.dumps(marker)
        self.assertIsNone(observer.validate_marker(issue, comment, GATEWAY))

    def test_rejects_non_gateway_comment_author(self):
        issue, comment, marker = fixture()
        comment["user"] = {"id": 123, "login": "untrusted-user"}
        self.assertIsNone(observer.validate_marker(issue, comment, GATEWAY))


class DispatchingMarkerDiscoveryTests(unittest.TestCase):
    @patch("scripts.observe_target_workflows.load_issue_comments")
    @patch("scripts.observe_target_workflows.paginate")
    @patch("scripts.observe_target_workflows.request")
    def test_discovery_keeps_closed_dispatching_request_eligible(self, request, paginate, load_comments):
        issue, comment, marker = fixture()
        issue["state"] = "closed"
        marker["status"] = "dispatching"
        comment["body"] = observer.MARKER + "\n" + json.dumps(marker)
        request.return_value = ({"id": 123, "full_name": GATEWAY}, {})
        paginate.side_effect = [[issue], []]
        load_comments.return_value = {issue["number"]: [comment]}

        records = observer.discover("gateway-token", GATEWAY)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["issue_number"], issue["number"])
        self.assertEqual(records[0]["status"], "dispatching")
        self.assertEqual(records[0]["run_id"], 123)


class DispatchingMarkerObserveTests(unittest.TestCase):
    @patch.dict(os.environ, {
        "GH_TOKEN": "gateway-token",
        "GH_APP_TOKEN": "target-token",
        "GATEWAY_REPOSITORY": GATEWAY,
        "GITHUB_STEP_SUMMARY": "",
    }, clear=False)
    @patch("scripts.observe_target_workflows.write_output")
    @patch("scripts.observe_target_workflows.apply_terminal_issue_policy", return_value="closed_completed")
    @patch("scripts.observe_target_workflows.update_gateway_result_target_outcome")
    @patch("scripts.observe_target_workflows.target_state", return_value=(
        "target_succeeded", "target workflow completed successfully", "success"
    ))
    @patch("scripts.observe_target_workflows.load_record")
    @patch("scripts.observe_target_workflows.request")
    def test_dispatching_marker_is_reconciled_to_terminal_success_with_readback(
        self, request, load_record, target_state, update_result, apply_policy, write_output
    ):
        issue, comment, marker = fixture()
        issue["state"] = "closed"
        marker["status"] = "dispatching"
        comment["body"] = observer.MARKER + "\\n" + json.dumps(marker)
        validated = observer.validate_marker(issue, comment, GATEWAY)
        load_record.return_value = (issue, comment, validated)
        updated_body = {}

        def request_side_effect(token, method, path, payload=None):
            if method == "PATCH":
                updated_body["body"] = payload["body"]
                return ({"id": 99, "body": updated_body["body"]}, {})
            if method == "GET":
                return ({"id": 99, "body": updated_body["body"]}, {})
            raise AssertionError("observer must not redispatch or mutate the target")

        request.side_effect = request_side_effect
        observer.observe_command({"issue_number": 7, "comment_id": 99}, GATEWAY)

        self.assertEqual([call.args[1] for call in request.call_args_list], ["PATCH", "GET"])
        observed_marker = observer.parse_json_marker(updated_body["body"], observer.MARKER)
        self.assertEqual(observed_marker["status"], "target_succeeded")
        self.assertEqual(observed_marker["observed_conclusion"], "success")
        target_state.assert_called_once()
        update_result.assert_called_once()
        apply_policy.assert_called_once()
        write_output.assert_any_call("queue_wakeup", "true")


class ObserverResponse:
    status = 200
    headers = {}

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=None):
        return json.dumps(self.payload).encode("utf-8")


class ObserverMutationEvidenceTests(unittest.TestCase):
    def test_observer_mutation_is_recorded_and_same_route_readback_is_attached(self):
        observer.MUTATION_EVIDENCE.clear()
        responses = [ObserverResponse({"id": 9, "body": "created"}),
                     ObserverResponse({"id": 9, "body": "created"})]
        with patch("scripts.observe_target_workflows.urllib.request.urlopen", side_effect=responses):
            observer.request("token", "POST", "/repos/owner/gateway/issues/9/comments", {"body": "created"})
            observer.request("token", "GET", "/repos/owner/gateway/issues/9/comments")
        self.assertEqual(len(observer.MUTATION_EVIDENCE), 1)
        evidence = observer.MUTATION_EVIDENCE[0]
        self.assertEqual(evidence["client"], "target_observer")
        self.assertEqual(evidence["outcome"], "accepted")
        self.assertEqual(evidence["readbacks"][0]["observation"], "found")


class UnconfirmedCancelReconciliationTests(unittest.TestCase):
    def fixture(self):
        request_id = "cancel-reconcile-test-01"
        body = "gateway-request:v1\n" + json.dumps({
            "schema_version": 1,
            "request_id": request_id,
            "operation": "workflow.run.cancel",
            "target": {"repository": TARGET},
            "params": {"run_id": 123},
        }, separators=(",", ":"))
        digest = hashlib.sha256(body.encode()).hexdigest()
        result = {
            "operation": "workflow.run.cancel",
            "request_id": request_id,
            "status": "result_unconfirmed",
            "data": {
                "repository": TARGET,
                "run_id": 123,
                "workflow_id": 88,
                "workflow_path": ".github/workflows/ci.yml",
                "head_sha": "a" * 40,
                "head_branch": "main",
                "target_ref": "main",
                "run_url": f"https://github.com/{TARGET}/actions/runs/123",
            },
        }
        comment_body = (
            "gateway-result:v1\n\n"
            f"Request: {request_id}\n"
            f"Request digest: {digest}\n"
            f"Target repository: {TARGET}\n"
            "Preview workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/1\n"
            "Queue workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/2\n"
            "Actor ID: 6056661\n"
            "Gateway App: mojtaba-repository-automation[bot]\n"
            "Status: result_unconfirmed\n"
            "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/3\n\n"
            "JSON result:\n" + json.dumps(result, sort_keys=True, indent=2)
        )
        issue = {
            "number": 88,
            "body": body,
            "state": "open",
            "labels": [{"name": "gateway-manual-review"}],
            "user": {"id": 6056661, "login": "mojtaba-arvin", "type": "User"},
        }
        comment = {
            "id": 199,
            "body": comment_body,
            "created_at": "2026-12-19T02:00:00Z",
            "user": {"id": observer.RESULT_BOT_ID, "login": observer.RESULT_BOT_LOGIN},
        }
        return issue, comment

    def test_authenticates_unconfirmed_cancel_result_for_read_only_reconciliation(self):
        issue, comment = self.fixture()
        record = observer.validate_unconfirmed_cancel_result(issue, comment, GATEWAY)
        self.assertEqual(record["reconcile_kind"], "unconfirmed_cancel")
        self.assertEqual(record["run_id"], 123)
        self.assertEqual(record["request_id"], "cancel-reconcile-test-01")

    @patch("scripts.observe_target_workflows.load_issue_comments")
    @patch("scripts.observe_target_workflows.paginate")
    @patch("scripts.observe_target_workflows.request")
    def test_discovery_includes_authenticated_unconfirmed_cancellations(self, request, paginate, load_comments):
        issue, comment = self.fixture()
        request.return_value = ({"id": 123, "full_name": GATEWAY}, {})
        paginate.side_effect = [[], [issue]]
        load_comments.return_value = {issue["number"]: [comment]}
        records = observer.discover("gateway-token", GATEWAY)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["reconcile_kind"], "unconfirmed_cancel")
        self.assertEqual(records[0]["run_id"], 123)

    @patch("scripts.observe_target_workflows.load_issue_comments")
    @patch("scripts.observe_target_workflows.paginate")
    @patch("scripts.observe_target_workflows.request")
    def test_discovery_fetches_comments_only_for_cancel_request_envelopes(self, request, paginate, load_comments):
        issue, _ = self.fixture()
        other_issue = {
            "number": 89,
            "body": "gateway-request:v1\\n" + json.dumps({
                "schema_version": 1,
                "request_id": "ordinary-dispatch",
                "operation": "workflow.dispatch",
                "target": {"repository": TARGET},
                "params": {},
            }),
            "state": "closed",
            "labels": [{"name": "gateway-manual-review"}],
            "user": {"id": 6056661, "login": "mojtaba-arvin", "type": "User"},
        }
        malformed_issue = {
            "number": 90,
            "body": "legacy manual-review issue without a request envelope",
            "state": "closed",
            "labels": [{"name": "gateway-manual-review"}],
            "user": {"id": 6056661, "login": "mojtaba-arvin", "type": "User"},
        }
        request.return_value = ({"id": 123, "full_name": GATEWAY}, {})
        paginate.side_effect = [[], [other_issue, malformed_issue, issue]]
        load_comments.return_value = {}
        records = observer.discover("gateway-token", GATEWAY)
        self.assertEqual(records, [])
        self.assertEqual(load_comments.call_count, 2)
        self.assertEqual(load_comments.call_args_list[0].args[-1], [])
        self.assertEqual(
            [item["number"] for item in load_comments.call_args_list[1].args[-1]],
            [issue["number"]],
        )

    @patch("scripts.observe_target_workflows.request")
    def test_reconciles_only_exact_completed_cancelled_run(self, request):
        issue, comment = self.fixture()
        record = observer.validate_unconfirmed_cancel_result(issue, comment, GATEWAY)
        request.return_value = ({
            "id": 123, "repository": {"full_name": TARGET}, "workflow_id": 88,
            "path": ".github/workflows/ci.yml@refs/heads/main",
            "head_sha": "a" * 40, "head_branch": "main",
            "html_url": f"https://github.com/{TARGET}/actions/runs/123",
            "status": "completed", "conclusion": "cancelled",
        }, {})
        status, summary, conclusion = observer.unconfirmed_cancel_state("target-token", record)
        self.assertEqual(status, "target_cancelled")
        self.assertEqual(conclusion, "cancelled")
        self.assertIn("completed/cancelled", summary)

class TargetRunObservationTests(unittest.TestCase):
    def setUp(self):
        self.issue, self.comment, self.marker = fixture()
        self.record = observer.validate_marker(self.issue, self.comment, GATEWAY)

    @patch("scripts.observe_target_workflows.request")
    def test_target_success_requires_exact_run_identity(self, request):
        request.return_value = ({
            "id": 123, "repository": {"full_name": TARGET}, "workflow_id": 88,
            "path": ".github/workflows/ci.yml@refs/heads/main", "head_sha": "a" * 40,
            "head_branch": "main", "html_url": self.record["run_url"],
            "event": "workflow_dispatch", "display_title": f"CI / {REQUEST_ID}",
            "pull_requests": [],
            "status": "completed", "conclusion": "success",
        }, {})
        status, summary, conclusion = observer.target_state("target-token", self.record)
        self.assertEqual(status, "target_succeeded")
        self.assertEqual(conclusion, "success")

    @patch("scripts.observe_target_workflows.request")
    def test_dispatching_marker_can_be_observed_to_terminal_success(self, request):
        issue, comment, marker = fixture()
        marker["status"] = "dispatching"
        comment["body"] = observer.MARKER + "\n" + json.dumps(marker)
        record = observer.validate_marker(issue, comment, GATEWAY)
        request.return_value = ({
            "id": 123, "repository": {"full_name": TARGET}, "workflow_id": 88,
            "path": ".github/workflows/ci.yml@refs/heads/main", "head_sha": "a" * 40,
            "head_branch": "main", "html_url": record["run_url"],
            "event": "workflow_dispatch", "display_title": f"CI / {REQUEST_ID}",
            "status": "completed", "conclusion": "success",
        }, {})
        status, summary, conclusion = observer.target_state("target-token", record)
        self.assertEqual(status, "target_succeeded")
        self.assertEqual(conclusion, "success")

    @patch("scripts.observe_target_workflows.request")
    def test_queued_target_states_are_not_reported_as_running(self, request):
        base = {
            "id": 123, "repository": {"full_name": TARGET}, "workflow_id": 88,
            "path": ".github/workflows/ci.yml@refs/heads/main", "head_sha": "a" * 40,
            "head_branch": "main", "html_url": self.record["run_url"],
            "event": "workflow_dispatch", "display_title": f"CI / {REQUEST_ID}",
            "conclusion": None,
        }
        for state in ("queued", "pending", "waiting", "requested"):
            with self.subTest(state=state):
                request.return_value = ({**base, "status": state}, {})
                status, summary, conclusion = observer.target_state("target-token", self.record)
                self.assertEqual(status, "target_queued")
                self.assertIn("awaiting a runner or approval", summary)
                self.assertIsNone(conclusion)

    @patch("scripts.observe_target_workflows.request")
    def test_in_progress_target_is_reported_as_running(self, request):
        request.return_value = ({
            "id": 123, "repository": {"full_name": TARGET}, "workflow_id": 88,
            "path": ".github/workflows/ci.yml@refs/heads/main", "head_sha": "a" * 40,
            "head_branch": "main", "html_url": self.record["run_url"],
            "event": "workflow_dispatch", "display_title": f"CI / {REQUEST_ID}",
            "status": "in_progress", "conclusion": None,
        }, {})
        status, summary, conclusion = observer.target_state("target-token", self.record)
        self.assertEqual(status, "target_running")
        self.assertIn("executing", summary)
        self.assertIsNone(conclusion)

    @patch("scripts.observe_target_workflows.request")
    def test_target_failure_and_cancellation_are_distinct(self, request):
        base = {
            "id": 123, "repository": {"full_name": TARGET}, "workflow_id": 88,
            "path": ".github/workflows/ci.yml@refs/heads/main", "head_sha": "a" * 40,
            "head_branch": "main", "html_url": self.record["run_url"],
            "event": "workflow_dispatch", "display_title": f"CI / {REQUEST_ID}",
            "status": "completed", "conclusion": "failure",
        }
        request.return_value = (base, {})
        self.assertEqual(observer.target_state("target-token", self.record)[0], "target_failed")
        base["conclusion"] = "cancelled"
        request.return_value = (base, {})
        self.assertEqual(observer.target_state("target-token", self.record)[0], "target_cancelled")

    @patch("scripts.observe_target_workflows.request")
    def test_missing_target_run_is_unavailable_without_retry(self, request):
        request.side_effect = observer.APIError(404)
        status, summary, conclusion = observer.target_state("target-token", self.record)
        self.assertEqual(status, "target_unavailable")
        self.assertIn("not currently visible", summary)
        self.assertIsNone(conclusion)

    @patch("scripts.observe_target_workflows.request")
    def test_foreign_target_run_is_not_accepted(self, request):
        request.return_value = ({
            "id": 123, "repository": {"full_name": "other-org/other-repo"},
            "workflow_id": 88, "path": ".github/workflows/ci.yml@refs/heads/main",
            "head_sha": "a" * 40, "head_branch": "main", "html_url": self.record["run_url"],
            "event": "workflow_dispatch", "display_title": f"CI / {REQUEST_ID}",
            "status": "completed", "conclusion": "success",
        }, {})
        self.assertEqual(observer.target_state("target-token", self.record)[0], "target_unavailable")


class TargetTrackerIssueLifecycleTests(unittest.TestCase):
    @patch("scripts.observe_target_workflows.request")
    def test_success_closes_tracker_and_removes_active_index(self, request):
        def fake_request(token, method, path, payload=None, **kwargs):
            if method == "GET" and path.endswith("/issues/41"):
                return {"state": "closed", "state_reason": "completed", "assignees": []}, {}
            if method == "GET" and path.endswith("/issues/41/labels?per_page=100"):
                return [], {}
            return None, {}
        request.side_effect = fake_request
        disposition = observer.apply_terminal_issue_policy(
            "gateway-token", GATEWAY, {"number": 41, "state": "open"}, "target_succeeded"
        )
        self.assertEqual(disposition, "closed_completed")
        calls = [(call.args[1], call.args[2], call.args[3] if len(call.args) > 3 else None) for call in request.call_args_list]
        self.assertIn(("DELETE", "/repos/mojtaba-arvin/github-agent-gateway/issues/41/labels/gateway-target-run", None), calls)
        self.assertIn(("PATCH", "/repos/mojtaba-arvin/github-agent-gateway/issues/41",
                       {"state": "closed", "state_reason": "completed", "assignees": []}), calls)

    @patch("scripts.observe_target_workflows.request")
    def test_failure_closes_tracker_after_preserving_outcome_label(self, request):
        label_reads = 0
        def fake_request(token, method, path, payload=None, **kwargs):
            nonlocal label_reads
            if method == "GET" and path.endswith("/labels/gateway-target-failed"):
                return {"name": "gateway-target-failed", "color": "b60205",
                        "description": "Terminal target workflow failed; remediation is separate. No automatic replay."}, {}
            if method == "GET" and path.endswith("/issues/42/labels?per_page=100"):
                label_reads += 1
                return ([{"name": "gateway-target-failed"}] if label_reads == 1 else []), {}
            if method == "GET" and path.endswith("/issues/42"):
                return {"state": "closed", "state_reason": "completed", "assignees": []}, {}
            return None, {}
        request.side_effect = fake_request
        disposition = observer.apply_terminal_issue_policy(
            "gateway-token", GATEWAY, {"number": 42, "state": "open"}, "target_failed"
        )
        self.assertEqual(disposition, "closed_failed")
        calls = [(call.args[1], call.args[2], call.args[3] if len(call.args) > 3 else None) for call in request.call_args_list]
        label_call = ("POST", "/repos/mojtaba-arvin/github-agent-gateway/issues/42/labels",
                      {"labels": ["gateway-target-failed"]})
        close_call = ("PATCH", "/repos/mojtaba-arvin/github-agent-gateway/issues/42",
                      {"state": "closed", "state_reason": "completed", "assignees": []})
        remove_call = ("DELETE", "/repos/mojtaba-arvin/github-agent-gateway/issues/42/labels/gateway-target-run", None)
        self.assertIn(label_call, calls)
        self.assertIn(close_call, calls)
        self.assertIn(remove_call, calls)
        self.assertLess(calls.index(label_call), calls.index(close_call))
        self.assertLess(calls.index(close_call), calls.index(remove_call))

    @patch("scripts.observe_target_workflows.request")
    def test_existing_terminal_label_metadata_is_updated_before_readback(self, request):
        expected = {
            "name": "gateway-target-failed",
            "color": "b60205",
            "description": "Target workflow failed; terminal outcome recorded. Remediation, if required, belongs in a separate Issue. No automatic replay.",
        }

        def fake_request(token, method, path, payload=None, **kwargs):
            if method == "POST" and path.endswith("/labels"):
                raise observer.APIError(422)
            if method == "PATCH" and path.endswith("/labels/gateway-target-failed"):
                self.assertEqual(payload, {
                    "color": expected["color"],
                    "description": expected["description"],
                })
                return expected, {}
            if method == "GET" and path.endswith("/labels/gateway-target-failed"):
                return expected, {}
            return None, {}

        request.side_effect = fake_request
        observer.ensure_issue_label(
            "gateway-token", "mojtaba-arvin", "github-agent-gateway",
            "gateway-target-failed", expected["color"], expected["description"],
        )
        calls = [(call.args[1], call.args[2]) for call in request.call_args_list]
        patch_call = ("PATCH", "/repos/mojtaba-arvin/github-agent-gateway/labels/gateway-target-failed")
        read_call = ("GET", "/repos/mojtaba-arvin/github-agent-gateway/labels/gateway-target-failed")
        self.assertIn(patch_call, calls)
        self.assertIn(read_call, calls)
        self.assertLess(calls.index(patch_call), calls.index(read_call))

    @patch("scripts.observe_target_workflows.request")
    def test_cancelled_run_closes_tracker_after_preserving_outcome_label(self, request):
        label_reads = 0
        def fake_request(token, method, path, payload=None, **kwargs):
            nonlocal label_reads
            if method == "GET" and path.endswith("/labels/gateway-target-cancelled"):
                return {"name": "gateway-target-cancelled", "color": "d4c5f9",
                        "description": "Target workflow cancelled; follow-up is separate. No automatic replay."}, {}
            if method == "GET" and path.endswith("/issues/43/labels?per_page=100"):
                label_reads += 1
                return ([{"name": "gateway-target-cancelled"}] if label_reads == 1 else []), {}
            if method == "GET" and path.endswith("/issues/43"):
                return {"state": "closed", "state_reason": "completed", "assignees": []}, {}
            return None, {}
        request.side_effect = fake_request
        disposition = observer.apply_terminal_issue_policy(
            "gateway-token", GATEWAY, {"number": 43, "state": "open"}, "target_cancelled"
        )
        self.assertEqual(disposition, "closed_cancelled")
        calls = [(call.args[1], call.args[2], call.args[3] if len(call.args) > 3 else None) for call in request.call_args_list]
        label_call = ("POST", "/repos/mojtaba-arvin/github-agent-gateway/issues/43/labels",
                      {"labels": ["gateway-target-cancelled"]})
        close_call = ("PATCH", "/repos/mojtaba-arvin/github-agent-gateway/issues/43",
                      {"state": "closed", "state_reason": "completed", "assignees": []})
        remove_call = ("DELETE", "/repos/mojtaba-arvin/github-agent-gateway/issues/43/labels/gateway-target-run", None)
        self.assertIn(label_call, calls)
        self.assertIn(close_call, calls)
        self.assertIn(remove_call, calls)
        self.assertLess(calls.index(label_call), calls.index(close_call))
        self.assertLess(calls.index(close_call), calls.index(remove_call))

    def test_unavailable_target_requires_finalization_after_one_hour(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        self.assertFalse(observer.target_unavailable_requires_finalization(
            {"created_at": "2026-12-11T11:01:00Z"}, now
        ))
        self.assertTrue(observer.target_unavailable_requires_finalization(
            {"created_at": "2026-12-11T11:00:00Z"}, now
        ))

    @patch("scripts.observe_target_workflows.request")
    def test_running_target_closes_gateway_receipt_but_keeps_read_only_observer_index(self, request):
        def fake_request(token, method, path, payload=None, **kwargs):
            if method == "GET" and path.endswith("/issues/46"):
                return {"state":"closed","state_reason":"completed","assignees":[]}, {}
            if method == "GET" and path.endswith("/issues/46/labels?per_page=100"):
                return ([{"name":"gateway-target-run"}], {})
            return None, {}
        request.side_effect=fake_request
        disposition=observer.close_gateway_receipt_keep_target_observer_index(
            "gateway-token",GATEWAY,{"number":46,"state":"open"}
        )
        self.assertEqual(disposition,"closed_observation_active")
        calls=[(call.args[1],call.args[2],call.args[3] if len(call.args)>3 else None)
            for call in request.call_args_list]
        self.assertIn(("PATCH","/repos/mojtaba-arvin/github-agent-gateway/issues/46",
            {"state":"closed","state_reason":"completed","assignees":[]}),calls)
        self.assertIn(("DELETE","/repos/mojtaba-arvin/github-agent-gateway/issues/46/labels/gateway-request",None),calls)
        self.assertFalse(any(call[1].endswith("/labels/gateway-target-run") for call in calls if call[0]=="DELETE"))

    @patch("scripts.observe_target_workflows.request")
    def test_unavailable_target_closes_gateway_receipt_without_manual_review_or_replay(self, request):
        def fake_request(token, method, path, payload=None, **kwargs):
            if method == "GET" and path.endswith("/labels/gateway-target-unavailable"):
                return {"name":"gateway-target-unavailable","color":"b60205",
                    "description":"Target workflow run could not be observed; Gateway dispatch receipt is finalized. Target follow-up is target-owned; no automatic replay."}, {}
            if method == "GET" and path.endswith("/issues/44"):
                return {"state":"closed","state_reason":"completed","assignees":[]}, {}
            if method == "GET" and path.endswith("/issues/44/labels?per_page=100"):
                return ([{"name":"gateway-target-unavailable"}], {})
            return None, {}
        request.side_effect = fake_request
        disposition = observer.finalize_unavailable_target_receipt(
            "gateway-token", GATEWAY, {"number":44,"state":"open"}
        )
        self.assertEqual(disposition,"closed_unavailable")
        calls=[(call.args[1],call.args[2],call.args[3] if len(call.args)>3 else None)
            for call in request.call_args_list]
        self.assertIn(("POST","/repos/mojtaba-arvin/github-agent-gateway/issues/44/labels",
            {"labels":["gateway-target-unavailable"]}),calls)
        self.assertIn(("PATCH","/repos/mojtaba-arvin/github-agent-gateway/issues/44",
            {"state":"closed","state_reason":"completed","assignees":[]}),calls)
        self.assertIn(("DELETE","/repos/mojtaba-arvin/github-agent-gateway/issues/44/labels/gateway-target-run",None),calls)
        self.assertIn(("DELETE","/repos/mojtaba-arvin/github-agent-gateway/issues/44/labels/gateway-manual-review",None),calls)
        self.assertFalse(any("gateway-manual-review" in str(call) and call.args[1]=="POST"
            for call in request.call_args_list))


    @patch("scripts.observe_target_workflows.request")
    def test_unconfirmed_cancel_is_closed_not_planned_without_manual_review(self, request):
        def fake_request(token, method, path, payload=None, **kwargs):
            if method == "GET" and path.endswith("/labels/gateway-result-unconfirmed"):
                return {"name":"gateway-result-unconfirmed","color":"b60205",
                    "description":"Closed Gateway request receipt with an unconfirmed cancellation outcome; no automatic replay or open manual-review task."}, {}
            if method == "GET" and path.endswith("/issues/45"):
                return {"state":"closed","state_reason":"not_planned","assignees":[]}, {}
            if method == "GET" and path.endswith("/issues/45/labels?per_page=100"):
                return ([{"name":"gateway-result-unconfirmed"}], {})
            return None, {}
        request.side_effect=fake_request
        disposition=observer.finalize_unconfirmed_cancel(
            "gateway-token",GATEWAY,{"number":45,"state":"open"}
        )
        self.assertEqual(disposition,"closed_unconfirmed")
        calls=[(call.args[1],call.args[2],call.args[3] if len(call.args)>3 else None)
            for call in request.call_args_list]
        self.assertIn(("POST","/repos/mojtaba-arvin/github-agent-gateway/issues/45/labels",
            {"labels":["gateway-result-unconfirmed"]}),calls)
        self.assertIn(("PATCH","/repos/mojtaba-arvin/github-agent-gateway/issues/45",
            {"state":"closed","state_reason":"not_planned","assignees":[]}),calls)
        for label in ("gateway-request","gateway-target-run","gateway-manual-review"):
            self.assertIn(("DELETE",f"/repos/mojtaba-arvin/github-agent-gateway/issues/45/labels/{label}",None),calls)


class TerminalTrackerRediscoveryTests(unittest.TestCase):
    def test_terminal_marker_remains_discoverable_for_cleanup_retry(self):
        issue, comment, marker = fixture()
        marker["status"] = "target_succeeded"
        comment["body"] = observer.MARKER + "\n" + json.dumps(marker)
        with patch("scripts.observe_target_workflows.request", return_value=({"id": 123, "full_name": GATEWAY}, {})), patch(
            "scripts.observe_target_workflows.paginate", side_effect=[[issue], []]
        ), patch("scripts.observe_target_workflows.load_issue_comments", return_value={issue["number"]: [comment]}):
            records = observer.discover("gateway-token", GATEWAY)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "target_succeeded")

    @patch.dict(os.environ, {"GH_TOKEN": "gateway-token", "GATEWAY_REPOSITORY": GATEWAY, "GITHUB_STEP_SUMMARY": ""}, clear=False)
    @patch("scripts.observe_target_workflows.apply_terminal_issue_policy", return_value="closed_completed")
    @patch("scripts.observe_target_workflows.update_gateway_result_target_outcome")
    @patch("scripts.observe_target_workflows.target_state")
    @patch("scripts.observe_target_workflows.load_record")
    def test_terminal_cleanup_retries_without_reading_target_or_minting_target_token(
        self, load_record, target_state, update_result, apply_policy
    ):
        issue, comment, marker = fixture()
        marker["status"] = "target_succeeded"
        validated = observer.validate_marker(issue, {
            **comment, "body": observer.MARKER + "\n" + json.dumps(marker)
        }, GATEWAY)
        load_record.return_value = (issue, comment, validated)
        observer.observe_command({"issue_number": 7, "comment_id": 99}, GATEWAY)
        target_state.assert_not_called()
        update_result.assert_called_once()
        apply_policy.assert_called_once()


class UntrustedTargetTrackerTests(unittest.TestCase):
    def test_old_target_tracker_without_a_trusted_marker_is_queued_for_manual_review(self):
        issue, comment, marker = fixture()
        issue["labels"] = [{"name": "gateway-target-run"}]
        issue["created_at"] = "2026-12-11T10:00:00Z"
        with patch("scripts.observe_target_workflows.request", return_value=({"id": 123, "full_name": GATEWAY}, {})), patch(
            "scripts.observe_target_workflows.paginate", side_effect=[[issue], []]
        ), patch("scripts.observe_target_workflows.load_issue_comments", return_value={issue["number"]: []}):
            records = observer.discover("gateway-token", GATEWAY)
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]["untrusted"])
        self.assertEqual(records[0]["disposition"], "manual_review")
        self.assertEqual(records[0]["issue_number"], 7)

    @patch("scripts.observe_target_workflows.paginate", return_value=[])
    @patch("scripts.observe_target_workflows.request")
    def test_untrusted_issue_revalidation_requires_age_and_active_label(self, request, paginate):
        issue, comment, marker = fixture()
        issue["labels"] = [{"name": "gateway-target-run"}]
        issue["created_at"] = "2026-12-11T10:00:00Z"
        request.side_effect = [({"id": 123, "full_name": GATEWAY}, {}), (issue, {})]
        validated, disposition = observer.load_untrusted_target_issue("gateway-token", GATEWAY, 7)
        self.assertEqual(validated["number"], 7)
        self.assertEqual(disposition, "manual_review")
        self.assertEqual(request.call_count, 2)
        paginate.assert_called_once()



class StaleTargetRunIndexTests(unittest.TestCase):
    def queue_marker_comment(self):
        marker = {
            "request_id": REQUEST_ID,
            "request_digest": DIGEST,
            "actor_id": "6056661",
            "repository": TARGET,
            "status": "completed",
            "terminal_status": "ok",
            "terminal_result_comment_id": "12345",
        }
        return {
            "id": 100,
            "user": {"id": observer.BOT_ID, "login": observer.BOT_LOGIN},
            "body": "gateway-queue:v1\n" + json.dumps(marker),
        }

    def test_terminal_non_dispatch_queue_result_classifies_target_label_as_stale(self):
        issue, _, _ = fixture()
        issue["labels"] = [{"name": "gateway-target-run"}]
        issue["created_at"] = "2026-12-11T17:40:00Z"
        queue_comment = self.queue_marker_comment()
        with patch("scripts.observe_target_workflows.request", return_value=({"id": 123, "full_name": GATEWAY}, {})), patch(
            "scripts.observe_target_workflows.paginate", side_effect=[[issue], []]
        ), patch("scripts.observe_target_workflows.load_issue_comments", return_value={issue["number"]: [queue_comment]}):
            records = observer.discover("gateway-token", GATEWAY)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["disposition"], "stale_index")

    @patch("scripts.observe_target_workflows.paginate")
    @patch("scripts.observe_target_workflows.request")
    def test_stale_index_requires_matching_terminal_queue_marker(self, request, paginate):
        issue, _, _ = fixture()
        issue["labels"] = [{"name": "gateway-target-run"}]
        request.side_effect = [({"id": 123, "full_name": GATEWAY}, {}), (issue, {})]
        paginate.return_value = [self.queue_marker_comment()]
        validated, disposition = observer.load_untrusted_target_issue("gateway-token", GATEWAY, 7)
        self.assertEqual(validated["number"], 7)
        self.assertEqual(disposition, "stale_index")

    @patch.dict(os.environ, {"GH_TOKEN": "gateway-token", "GATEWAY_REPOSITORY": GATEWAY, "GITHUB_STEP_SUMMARY": ""}, clear=False)
    @patch("scripts.observe_target_workflows.finalize_unavailable_target_receipt")
    @patch("scripts.observe_target_workflows.remove_issue_label")
    @patch("scripts.observe_target_workflows.load_untrusted_target_issue")
    def test_stale_index_is_removed_without_manual_review(self, load_untrusted, remove_label, manual_review):
        issue, _, _ = fixture()
        load_untrusted.return_value = (issue, "stale_index")
        observer.observe_command({"issue_number": 7, "untrusted": True}, GATEWAY)
        remove_label.assert_called_once_with("gateway-token", "mojtaba-arvin", "github-agent-gateway", 7, "gateway-target-run")
        manual_review.assert_not_called()



class GatewayResultTerminalPublicationTests(unittest.TestCase):
    @patch("scripts.observe_target_workflows.request")
    @patch("scripts.observe_target_workflows.paginate")
    def test_terminal_target_conclusion_is_written_to_exact_gateway_result(self, paginate, request):
        result = {"operation": "workflow.dispatch", "protocol_version": 1, "repository": TARGET,
                  "request_id": REQUEST_ID, "status": "dispatched",
                  "data": {
                      "run_id": 123,
                      "run_url": f"https://github.com/{TARGET}/actions/runs/123",
                      "destination_base_sha": "b" * 40,
                      "plan_digest": "c" * 64,
                      "idempotency_key": "template-update-v1:" + "d" * 64,
                      "plan": {"file_decisions": [
                          {"path": f".agents/generated/{index:03d}.md", "summary": "x" * 100}
                          for index in range(120)
                      ]},
                  }}
        comment = {"id": 555, "user": {"id": observer.RESULT_BOT_ID, "login": observer.RESULT_BOT_LOGIN},
                   "body": "gateway-result:v1\n\nRequest: " + REQUEST_ID + "\nStatus: dispatched\nJSON result:\n" + json.dumps(result)}
        paginate.return_value = [comment]
        record = {"request_id": REQUEST_ID, "run_id": 123, "run_url": result["data"]["run_url"]}
        updated_body = ""
        def fake_request(token, method, path, payload=None, **kwargs):
            nonlocal updated_body
            if method == "PATCH":
                updated_body = payload["body"]
                return None, {}
            if method == "GET" and path == f"/repos/{GATEWAY}":
                return {"id": 123, "full_name": GATEWAY}, {}
            if method == "GET":
                return {"body": updated_body}, {}
            return None, {}
        request.side_effect = fake_request
        observer.update_gateway_result_target_outcome("gateway-token", GATEWAY, 7, record, "target_succeeded", "success")
        patch_call = next(call for call in request.call_args_list if call.args[1] == "PATCH")
        updated = observer.extract_result_json(patch_call.args[3]["body"])
        self.assertIsNotNone(updated)
        self.assertEqual(updated["status"], "dispatched")
        self.assertEqual(updated["data"]["status"], "target_succeeded")
        self.assertEqual(updated["data"]["conclusion"], "success")
        self.assertEqual(updated["data"]["target_workflow"]["status"], "target_succeeded")
        self.assertEqual(updated["data"]["target_workflow"]["conclusion"], "success")
        self.assertEqual(updated["data"]["destination_base_sha"], "b" * 40)
        self.assertEqual(updated["data"]["plan_digest"], "c" * 64)
        self.assertEqual(updated["data"]["idempotency_key"], "template-update-v1:" + "d" * 64)
        body = patch_call.args[3]["body"]
        self.assertIn("JSON result:\n{", body)
        self.assertNotIn(chr(96) * 3 + "json", body)
        self.assertLess(body.index('"plan_digest"'), body.index('"plan"'))
        self.assertLess(body.index('"idempotency_key"'), body.index('"plan"'))

    @patch("scripts.observe_target_workflows.request")
    @patch("scripts.observe_target_workflows.paginate")
    def test_github_actions_bot_result_author_is_accepted(self, paginate, request):
        result = {
            "operation": "workflow.dispatch",
            "protocol_version": 1,
            "repository": TARGET,
            "request_id": REQUEST_ID,
            "status": "dispatched",
            "data": {"run_id": 123, "run_url": f"https://github.com/{TARGET}/actions/runs/123"},
        }
        comment = {
            "id": 556,
            "user": {"id": 41898282, "login": "github-actions[bot]", "type": "Bot"},
            "body": "gateway-result:v1\n\nRequest: " + REQUEST_ID
                + "\nStatus: dispatched\nJSON result:\n" + json.dumps(result),
        }
        paginate.return_value = [comment]
        updated_body = ""
        def fake_request(token, method, path, payload=None, **kwargs):
            nonlocal updated_body
            if method == "PATCH":
                updated_body = payload["body"]
                return None, {}
            if method == "GET" and path == f"/repos/{GATEWAY}":
                return {"id": 123, "full_name": GATEWAY}, {}
            if method == "GET":
                return {"body": updated_body}, {}
            return None, {}
        request.side_effect = fake_request
        observer.update_gateway_result_target_outcome(
            "gateway-token", GATEWAY, 7,
            {"request_id": REQUEST_ID, "run_id": 123, "run_url": result["data"]["run_url"]},
            "target_succeeded", "success",
        )
        self.assertIn("JSON result:\n{", updated_body)
        self.assertNotIn(chr(96) * 3 + "json", updated_body)
        self.assertIn(("github-actions[bot]", 41898282), observer.RESULT_BOT_IDENTITIES)

    @patch("scripts.observe_target_workflows.paginate")
    @patch("scripts.observe_target_workflows.request", return_value=({"id": 123, "full_name": GATEWAY}, {}))
    def test_untrusted_bot_lookalike_is_not_accepted_as_gateway_result(self, request, paginate):
        comment = {"id": 555, "user": {"id": 123456, "login": "untrusted-actions[bot]", "type": "Bot"},
                   "body": "gateway-result:v1\n\nRequest: " + REQUEST_ID}
        paginate.return_value = [comment]
        with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
            observer.update_gateway_result_target_outcome("gateway-token", GATEWAY, 7,
                {"request_id": REQUEST_ID, "run_id": 123, "run_url": "https://github.com/x/y/actions/runs/123"},
                "target_failed", "failure")

    @patch("scripts.observe_target_workflows.paginate", return_value=[])
    @patch("scripts.observe_target_workflows.request", return_value=({"id": 123, "full_name": GATEWAY}, {}))
    def test_missing_result_comment_fails_closed(self, request, paginate):
        with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
            observer.update_gateway_result_target_outcome("gateway-token", GATEWAY, 7,
                {"request_id": REQUEST_ID, "run_id": 123, "run_url": "https://github.com/x/y/actions/runs/123"},
                "target_failed", "failure")


if __name__ == "__main__":
    unittest.main()


class GatewayRepositoryIdentityTests(unittest.TestCase):
    @patch("scripts.observe_target_workflows.request")
    def test_gateway_repository_identity_requires_exact_name_and_positive_integer_id(self, request):
        request.return_value = ({"id": 123, "full_name": "owner/repo"}, {})
        self.assertEqual(observer.gateway_repository_identity("token", "owner/repo"), ("owner", "repo", 123))
        request.assert_called_once_with("token", "GET", "/repos/owner/repo")

    @patch("scripts.observe_target_workflows.request")
    def test_gateway_repository_identity_rejects_boolean_or_nonpositive_ids(self, request):
        for repository_id in (True, 0, -1):
            with self.subTest(repository_id=repository_id):
                request.return_value = ({"id": repository_id, "full_name": "owner/repo"}, {})
                with self.assertRaisesRegex(ValueError, "identity could not be verified"):
                    observer.gateway_repository_identity("token", "owner/repo")

    @patch("scripts.observe_target_workflows.request")
    def test_gateway_repository_identity_rejects_a_different_repository_name(self, request):
        request.return_value = ({"id": 123, "full_name": "owner/other"}, {})
        with self.assertRaisesRegex(ValueError, "identity could not be verified"):
            observer.gateway_repository_identity("token", "owner/repo")


class PaginationBudgetTests(unittest.TestCase):
    @patch("scripts.observe_target_workflows.paginate", return_value=[])
    @patch("scripts.observe_target_workflows.gateway_repository_identity", return_value=("owner", "repo", 123))
    def test_discovery_bounds_manual_review_enumeration_to_remaining_record_budget(self, identity, paginate):
        observer.discover("token", "owner/repo")
        manual_call = paginate.call_args_list[1]
        self.assertIn("labels=gateway-manual-review", manual_call.args[1])
        self.assertEqual(manual_call.kwargs["max_items"], observer.MAX_RECORDS)

    @patch("scripts.observe_target_workflows.request")
    def test_paginate_stops_at_record_budget_without_following_unneeded_pages(self, request):
        request.return_value = ([{"number": n} for n in range(100)], {
            "link": '<https://api.github.com/repos/owner/repo/issues?per_page=100&page=2>; rel="next"'
        })
        items = observer.paginate(
            "token", "/repos/owner/repo/issues?per_page=100",
            "/repos/owner/repo/issues", 123, max_items=50,
        )
        self.assertEqual(len(items), 50)
        request.assert_called_once()


class GraphQLCommentBatchTests(unittest.TestCase):
    def graph_response(self, comments, *, has_previous=False, cost=4):
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        response.status = 200
        response.headers = {
            "X-RateLimit-Resource": "graphql",
            "X-RateLimit-Remaining": "4900",
        }
        response.read.return_value = json.dumps({
            "data": {
                "repository": {
                    "issue_0": {
                        "comments": {
                            "nodes": comments,
                            "pageInfo": {"hasPreviousPage": has_previous},
                        }
                    }
                },
                "rateLimit": {"cost": cost, "remaining": 4900},
            }
        }).encode()
        return response

    def test_graphql_batch_preserves_comment_and_bot_database_identity_and_point_cost(self):
        node = {
            "databaseId": 99,
            "body": observer.MARKER + "\n" + json.dumps(fixture()[2]),
            "createdAt": "2026-12-19T10:00:00Z",
            "url": "https://github.com/owner/repo/issues/7#issuecomment-99",
            "author": {"login": "github-actions", "databaseId": observer.BOT_ID},
        }
        with patch("scripts.observe_target_workflows.urllib.request.urlopen",
                   return_value=self.graph_response([node], cost=7)), patch(
            "scripts.observe_target_workflows.record_api_request"
        ) as record:
            result = observer.graphql_comment_batch("token", "owner", "repo", [{"number": 7}])
        comments, has_previous = result[7]
        self.assertFalse(has_previous)
        self.assertEqual(comments[0]["id"], 99)
        self.assertEqual(comments[0]["user"], {"login": observer.BOT_LOGIN, "id": observer.BOT_ID})
        self.assertEqual(record.call_args.kwargs["api_family"], "graphql")
        self.assertEqual(record.call_args.kwargs["rate_limit_cost"], 7)

    def test_complete_graphql_window_avoids_rest_comment_pagination(self):
        comment = {"id": 99, "body": observer.MARKER + "\n{}", "user": {"login": observer.BOT_LOGIN, "id": observer.BOT_ID}}
        with patch("scripts.observe_target_workflows.graphql_comment_batch",
                   return_value={7: ([comment], False)}), patch(
            "scripts.observe_target_workflows.paginate"
        ) as rest:
            result = observer.load_issue_comments("token", "owner", "repo", "owner/repo", 123, [{"number": 7}])
        self.assertEqual(result[7], [comment])
        rest.assert_not_called()

    def test_old_graphql_history_falls_back_to_complete_rest_pagination(self):
        recent = [{"id": 99, "body": observer.MARKER + "\n{}", "user": {"login": observer.BOT_LOGIN, "id": observer.BOT_ID}}]
        complete = recent + [{"id": 12, "body": "older marker"}]
        with patch("scripts.observe_target_workflows.graphql_comment_batch",
                   return_value={7: (recent, True)}), patch(
            "scripts.observe_target_workflows.paginate", return_value=complete
        ) as rest:
            result = observer.load_issue_comments("token", "owner", "repo", "owner/repo", 123, [{"number": 7}])
        self.assertEqual(result[7], complete)
        rest.assert_called_once()

    def test_graphql_error_falls_back_to_rest(self):
        complete = [{"id": 99, "body": observer.MARKER + "\n{}", "user": {"login": observer.BOT_LOGIN, "id": observer.BOT_ID}}]
        with patch("scripts.observe_target_workflows.graphql_comment_batch", side_effect=ValueError("incomplete")), patch(
            "scripts.observe_target_workflows.paginate", return_value=complete
        ) as rest:
            result = observer.load_issue_comments("token", "owner", "repo", "owner/repo", 123, [{"number": 7}])
        self.assertEqual(result[7], complete)
        rest.assert_called_once()



    def test_graphql_window_with_unverifiable_bot_identity_falls_back_to_rest(self):
        comment = {
            "id": 99,
            "body": observer.MARKER + "\n{}",
            "user": {"login": observer.BOT_LOGIN, "id": None},
        }
        complete = [{**comment, "user": {"login": observer.BOT_LOGIN, "id": observer.BOT_ID}}]
        with patch("scripts.observe_target_workflows.graphql_comment_batch",
                   return_value={7: ([comment], False)}), patch(
            "scripts.observe_target_workflows.paginate", return_value=complete
        ) as rest:
            result = observer.load_issue_comments("token", "owner", "repo", "owner/repo", 123, [{"number": 7}])
        self.assertEqual(result[7], complete)
        rest.assert_called_once()
