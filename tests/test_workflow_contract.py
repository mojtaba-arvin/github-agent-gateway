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

    def test_durable_queue_dispatches_lifecycle_observer_from_continuation(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        discover = workflow.split("  discover:", 1)[1]
        self.assertNotIn("  continue:", workflow)
        self.assertNotIn("needs: discover", workflow)
        self.assertNotIn("needs: [discover, apply]", workflow)
        self.assertNotIn("  apply:", workflow)
        self.assertIn("      actions: write", discover)
        self.assertIn("if: always() && steps.scan.outcome == 'success'", discover)
        self.assertIn("actions/workflows/gateway-target-workflow-observer.yml/dispatches", discover)
        self.assertIn("inputs[gateway_request_id]=queue-completion-$QUEUE_RUN_ID", discover)
        self.assertNotIn("  wake-observer:", workflow)
    def test_batch_admission_drains_queue_inline_under_the_serialized_writer_lock(self):
        admission = (ROOT / ".github/workflows/gateway-inbox-batch-admission.yml").read_text(encoding="utf-8")
        queue = (ROOT / ".github/workflows/gateway-inbox-batch-queue.yml").read_text(encoding="utf-8")
        self.assertIn("group: gateway-inbox-state-reconciliation", admission)
        self.assertIn("run: python scripts/recover_gateway_batch_admissions.py", admission)
        self.assertIn("continue-on-error: true", admission)
        self.assertIn("timeout-minutes: 5", admission)
        self.assertIn("run: python scripts/process_gateway_batch_queue.py", admission)
        self.assertNotIn("actions/workflows/gateway-inbox-batch-queue.yml/dispatches", admission)
        self.assertIn('    - cron: "*/5 * * * *"', queue)
        self.assertIn("workflow_dispatch:", queue)
        self.assertNotIn("\n  issues:\n", queue)
        self.assertNotIn("if: github.event_name != 'issues'", queue)
        self.assertIn("group: gateway-inbox-state-reconciliation", queue)

    def test_pending_work_index_refreshes_on_pr_and_issue_branch_events(self):
        workflow = (ROOT / ".github/workflows/pending-actions.yml").read_text(encoding="utf-8")
        self.assertIn("pull_request:", workflow)
        self.assertIn("types: [opened, reopened, synchronize, edited, closed]", workflow)
        condition = workflow.split("    if: >-", 1)[1].split("    runs-on:", 1)[0]
        self.assertIn("github.event_name == 'pull_request'", condition)
        self.assertIn("github.event_name == 'create'", condition)
        self.assertIn("github.event_name == 'delete'", condition)
        self.assertIn("github.event.ref_type == 'branch'", condition)
        self.assertIn("contains(github.event.ref, '/issue-')", condition)
        self.assertIn("contains(github.ref, '/issue-')", condition)
        self.assertIn("github.ref == format('refs/heads/{0}', github.event.repository.default_branch)", condition)


    def test_queue_recovery_is_a_separate_scheduled_workflow(self):
        recovery = (ROOT / ".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        self.assertIn('    - cron: "*/5 * * * *"', recovery)
        self.assertIn("&& 'targeted_reconcile' || 'recovery_only' }}", recovery)
        self.assertNotIn("\nconcurrency:\n", recovery.split("jobs:", 1)[0])
        self.assertIn("group: gateway-stale-run-recovery", recovery)
        self.assertIn("group: gateway-inbox-dispatch-reconciliation", recovery)
        self.assertIn("needs: recover", recovery)
        self.assertIn("timeout-minutes: 5", recovery)

    def test_queue_recovery_supports_single_issue_targeted_reconciliation(self):
        recovery = (ROOT / ".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        processor = (ROOT / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("gateway_reconcile_issue_number:", recovery)
        self.assertIn('default: ""', recovery)
        self.assertIn("GATEWAY_RECONCILE_ISSUE_NUMBER: ${{ github.event_name == 'workflow_dispatch' && inputs.gateway_reconcile_issue_number || '' }}", recovery)
        self.assertIn("GATEWAY_RECOVERY_REQUEST_ID: ${{ github.event_name == 'workflow_dispatch' && inputs.gateway_recovery_request_id || '' }}", recovery)
        self.assertIn('if scan_mode=="targeted_reconcile":', processor)
        self.assertIn("targeted_reconciliation_issue(", processor)
        self.assertIn("GATEWAY_RECONCILE_ISSUE_NUMBER", processor)




if __name__ == "__main__":
    unittest.main()
