from __future__ import annotations

import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TASK_TYPES = ["inspect", "test", "build"]


class CanonicalContractTests(unittest.TestCase):
    def test_schema_has_exact_standard_task_allowlist(self):
        schema = json.loads((ROOT / "schemas/task-v1.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["properties"]["task_type"]["enum"], EXPECTED_TASK_TYPES)

    def test_policy_example_has_exact_standard_task_allowlist(self):
        policy = json.loads((ROOT / ".github/agent-policy.example.json").read_text(encoding="utf-8"))
        self.assertEqual(policy["enabled_task_types"], EXPECTED_TASK_TYPES)

    def test_repository_policy_has_exact_standard_task_allowlist(self):
        policy = json.loads((ROOT / ".github/agent-policy.json").read_text(encoding="utf-8"))
        self.assertEqual(policy["enabled_task_types"], EXPECTED_TASK_TYPES)

    def test_task_workflow_and_template_are_identical(self):
        workflow = (ROOT / ".github/workflows/agent-task.yml").read_text(encoding="utf-8")
        template = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow, template)



    def test_task_workflow_is_read_only_and_requires_merged_ancestry(self):
        workflow = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        self.assertNotIn("contents: write", workflow)
        self.assertNotIn("cleanup-branches", workflow)
        self.assertIn("fetch-depth: 0", workflow)
        self.assertIn('policy/.github/agent-gateway.json', workflow)
        self.assertIn('gateway_config.get("gateway_ref")', workflow)
        self.assertNotIn('policy.get("gateway_ref")', workflow)
        self.assertIn('git -C policy merge-base --is-ancestor "$task_ref" HEAD', workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("github.event.issue.pull_request == null", workflow)
        self.assertIn("!startsWith(github.event.issue.body || '', 'gateway-request:v1')", workflow)
        self.assertIn("contains(fromJSON", workflow)

    def test_gateway_issue_inbox_payload_cannot_trigger_local_task_workflow(self):
        workflow = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        inbox_issue_body = (
            "gateway-request:v1\\n"
            '{"params":{"inputs":{"task_body":"agent-task:v1\\n{}"}}}'
        )
        self.assertTrue(inbox_issue_body.startswith("gateway-request:v1"))
        self.assertIn("agent-task:v1", inbox_issue_body)
        condition = workflow.split("    if: >-", 1)[1].split("    runs-on:", 1)[0]
        guard = "!startsWith(github.event.issue.body || '', 'gateway-request:v1')"
        self.assertEqual(condition.count(guard), 2)
        self.assertLess(condition.index(guard), condition.index("github.event_name == 'issues'"))
        self.assertLess(condition.rindex(guard), condition.index("github.event_name == 'issue_comment'"))
        self.assertIn("inspect", workflow)
        self.assertIn("build", workflow)

    def test_task_workflow_supports_central_gateway_dispatch_with_bound_request_context(self):
        workflow = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("run-name: Agent task / ${{ inputs.gateway_request_id }}", workflow)
        self.assertIn("github.event.issue.number && format('issue-{0}', github.event.issue.number)", workflow)
        self.assertIn("gateway_source_issue_number:", workflow)
        self.assertIn("gateway_requester_id:", workflow)
        self.assertIn("gateway_requester_login:", workflow)
        self.assertIn("task_body:", workflow)
        self.assertIn("Verify central Gateway dispatch provenance", workflow)
        self.assertIn('if issue.get("pull_request"):', workflow)
        self.assertNotIn('issue.get("state") != "open"', workflow)
        self.assertIn("mojtaba-repository-automation[bot]", workflow)
        self.assertIn('payload.get("operation") != "workflow.dispatch"', workflow)
        self.assertIn('params.get("inputs") or {}).get("task_body") != task_body', workflow)
        self.assertIn('inputs.gateway_requester_id', workflow)
        self.assertIn('github.event_name == \'workflow_dispatch\'', workflow)

    def test_durable_queue_wakes_lifecycle_observer_after_reconciliation(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        wake = workflow.split("  wake-observer:", 1)[1]
        self.assertIn("needs: [discover, apply, recovery-dispatch, continue]", wake)
        self.assertIn("if: always() && needs.discover.result == 'success'", wake)
        self.assertIn("    permissions:\n      actions: write", wake)
        self.assertIn("actions/workflows/gateway-target-workflow-observer.yml/dispatches", wake)
        self.assertIn("inputs[gateway_request_id]=queue-completion-$QUEUE_RUN_ID", wake)


    def test_queue_recovery_is_a_separate_dispatchable_workflow(self):
        root = Path(__file__).resolve().parents[1]
        queue = (root / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        recovery = (root / ".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        self.assertIn("gateway-inbox-recovery.yml/dispatches", queue)
        self.assertIn("workflow_dispatch:", recovery)
        self.assertIn("QUEUE_SCAN_MODE: recovery_only", recovery)
        self.assertIn("group: gateway-inbox-lease-recovery", recovery)


if __name__ == "__main__":
    unittest.main()
