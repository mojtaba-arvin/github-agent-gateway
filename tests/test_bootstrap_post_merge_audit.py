from __future__ import annotations

import json
import unittest

from scripts.reconcile_bootstrap_post_merge_audit import (
    build_audit_request,
    parse_request_body,
    template_update_context,
    workflow_cancel_context,
)


class BootstrapPostMergeAuditTests(unittest.TestCase):
    def _issue(self, mode="apply", status="EXISTING_PR_UPDATED"):
        request = {
            "schema_version": 1,
            "request_id": "gateway-template-update-1234",
            "operation": "bootstrap.adoption",
            "target": {"repository": "target/project"},
            "params": {"contract_version": 1, "operation": "template_update_apply"},
        }
        issue = {
            "number": 123,
            "body": "gateway-request:v1\n" + json.dumps(request),
        }
        result = {
            "operation": "bootstrap.adoption",
            "status": "ok",
            "data": {
                "template_update_mode": mode,
                "adoption_status": status,
                "pull_request_number": 77,
            },
        }
        comment = {
            "id": 456,
            "user": {"login": "github-actions[bot]"},
            "body": "\n".join([
                "gateway-result:v1", "", "Request: gateway-template-update-1234",
                "Status: ok", "Workflow run: https://github.com/gateway/actions/runs/99",
                "", "JSON result:", json.dumps(result),
            ]),
        }
        return issue, [comment]

    def test_only_successful_template_apply_with_pr_is_pending_merge_audit(self):
        issue, comments = self._issue()
        context = template_update_context(issue, comments)
        self.assertEqual(context, {
            "source_issue_number": 123,
            "source_request_id": "gateway-template-update-1234",
            "target_repository": "target/project",
            "pull_request_number": 77,
        })

    def test_preview_partial_and_non_template_operations_are_not_selected(self):
        issue, comments = self._issue(mode="preview")
        self.assertIsNone(template_update_context(issue, comments))
        issue, comments = self._issue(status="PARTIAL")
        self.assertIsNone(template_update_context(issue, comments))
        issue, comments = self._issue()
        request = parse_request_body(issue["body"])
        request["operation"] = "bootstrap.self_adoption"
        issue["body"] = "gateway-request:v1\n" + json.dumps(request)
        self.assertIsNone(template_update_context(issue, comments))

    def test_audit_request_has_exact_gh021_parameters_and_merge_binding(self):
        merge_sha = "a" * 40
        request_id, body = build_audit_request(123, "target/project", 77, merge_sha)
        request = parse_request_body(body)
        self.assertEqual(request["request_id"], request_id)
        self.assertEqual(request["operation"], "bootstrap.adoption")
        self.assertEqual(request["target"], {"repository": "target/project"})
        self.assertEqual(set(request["params"]), {
            "contract_version", "operation", "merged_pr_number", "merge_sha"
        })
        self.assertEqual(request["params"]["operation"], "repository_admin_audit")
        self.assertEqual(request["params"]["merged_pr_number"], 77)
        self.assertEqual(request["params"]["merge_sha"], merge_sha)

    def test_partial_workflow_cancel_is_reconciled_only_for_exact_run_identity(self):
        request_id = "gateway-cancel-50089484334"
        run_id = 50089484334
        request = {
            "schema_version": 1,
            "request_id": request_id,
            "operation": "workflow.run.cancel",
            "target": {"repository": "target/project"},
            "params": {"run_id": run_id},
        }
        issue = {"number": 8111, "body": "gateway-request:v1\\n" + json.dumps(request)}
        result = {
            "operation": "workflow.run.cancel",
            "status": "partial",
            "data": {
                "run_id": run_id,
                "status": "in_progress",
                "outcome": "cancellation_pending",
            },
        }
        comment = {
            "id": 789,
            "user": {"login": "github-actions[bot]"},
            "body": "\\n".join([
                "gateway-result:v1", "", "Request: " + request_id,
                "Status: partial", "Workflow run: https://github.com/gateway/actions/runs/99",
                "", "JSON result:", json.dumps(result),
            ]),
        }
        context = workflow_cancel_context(issue, [comment])
        self.assertEqual(context["kind"], "workflow_cancel_reconcile")
        self.assertEqual(context["run_id"], run_id)
        result["data"]["run_id"] = run_id + 1
        comment["body"] = comment["body"].replace(json.dumps({
            "operation": "workflow.run.cancel",
            "status": "partial",
            "data": {"run_id": run_id, "status": "in_progress", "outcome": "cancellation_pending"},
        }), json.dumps(result))
        self.assertIsNone(workflow_cancel_context(issue, [comment]))

    def test_invalid_merge_sha_is_rejected(self):
        with self.assertRaises(ValueError):
            build_audit_request(123, "target/project", 77, "not-a-sha")


if __name__ == "__main__":
    unittest.main()
