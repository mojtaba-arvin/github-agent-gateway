from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TargetWorkflowLifecycleContractTests(unittest.TestCase):
    def test_apply_publishes_separate_target_marker_only_after_dispatch_result(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("Publish a separate trusted target workflow lifecycle marker", workflow)
        self.assertIn("if: success() && steps.execute.outcome == 'success'", workflow)
        self.assertIn('result.get("status") != "dispatched"', workflow)
        self.assertIn('result.get("operation") != "workflow.dispatch"', workflow)
        self.assertIn('"gateway-target-run:v1\\n"', workflow)
        self.assertIn('"request_digest"', workflow)
        self.assertIn('"workflow_id"', workflow)
        self.assertIn('"workflow_path"', workflow)
        self.assertIn('"run_id"', workflow)
        self.assertIn('"target_ref"', workflow)
        self.assertIn('labels[]=gateway-target-run', workflow)

    def test_executor_requires_exact_target_repository_workflow_and_run_identity(self):
        source = (ROOT / "gateway/api_executor.py").read_text(encoding="utf-8")
        self.assertIn('workflow_id = wf.get("id")', source)
        self.assertIn('workflow_path = wf.get("path")', source)
        self.assertIn('r.get("workflow_id") == workflow_id', source)
        self.assertIn('str(((r.get("repository") or {}).get("full_name")) or "").casefold()', source)
        self.assertIn('r.get("path", "").split("@", 1)[0] == workflow_path', source)
        self.assertIn('len(candidates) == 1', source)
        self.assertIn('"dispatched_unmatched"', source)

    def test_observer_wakes_on_smoke_target_completion_and_keeps_periodic_polling(self):
        workflow=(ROOT/".github/workflows/gateway-target-workflow-observer.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "*/5 * * * *"',workflow)
        self.assertIn("workflow_run:",workflow)
        self.assertIn("- Gateway target lifecycle smoke",workflow)
        self.assertIn("- completed",workflow)

    def test_observer_manual_dispatch_is_request_correlated_for_gateway(self):
        workflow = (ROOT / ".github/workflows/gateway-target-workflow-observer.yml").read_text(encoding="utf-8")
        self.assertIn("run-name: Gateway target workflow lifecycle observer / " + "$" + "{{ inputs.gateway_request_id }}", workflow)
        self.assertIn("gateway_request_id:", workflow)
        self.assertIn("required: false", workflow)
        self.assertIn("default: manual", workflow)

    def test_observer_uses_a_separate_single_repository_actions_read_token(self):
        workflow = (ROOT / ".github/workflows/gateway-target-workflow-observer.yml").read_text(encoding="utf-8")
        self.assertIn("permission-actions: read", workflow)
        self.assertIn("repositories: ${{ steps.verify.outputs.target_repository_name }}", workflow)
        self.assertIn("Mint a single-repository Actions-read token", workflow)
        self.assertIn("max-parallel: 5", workflow)
        self.assertIn("Re-fetch and authenticate the exact source marker", workflow)
        self.assertIn("target-app-token.outputs.token", workflow)

    def test_observer_revalidates_issue_digest_and_gateway_bot_marker(self):
        source = (ROOT / "scripts/observe_target_workflows.py").read_text(encoding="utf-8")
        self.assertIn('author.get("login") != BOT_LOGIN', source)
        self.assertIn('hashlib.sha256(body.encode("utf-8")).hexdigest()', source)
        self.assertIn('marker.get("actor_id") != actor_id', source)
        self.assertIn('or run.get("workflow_id") != record["workflow_id"]', source)
        self.assertIn('run.get("event") != "workflow_dispatch"', source)
        self.assertIn('"target_unavailable"', source)
        self.assertIn('request(gateway_token, "PATCH"', source)

    def test_terminal_tracker_reconciliation_is_retryable_and_skips_target_token(self):
        source = (ROOT / "scripts/observe_target_workflows.py").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/gateway-target-workflow-observer.yml").read_text(encoding="utf-8")
        self.assertIn('candidates.append(record)', source)
        self.assertIn('validated["status"] in {"target_succeeded", "target_failed", "target_cancelled"}', source)
        self.assertIn('write_output("needs_target_observation"', source)
        self.assertIn("steps.verify.outputs.needs_target_observation == 'true'", workflow)
        self.assertIn('"state": "closed", "state_reason": "completed", "assignees": []', source)
        self.assertIn('"gateway-target-failed"', source)
        self.assertIn('"gateway-target-cancelled"', source)
        self.assertIn('"gateway-manual-review"', source)

    def test_terminal_non_dispatch_queue_evidence_cleans_stale_target_index(self):
        source = (ROOT / "scripts/observe_target_workflows.py").read_text(encoding="utf-8")
        adr = (ROOT / "docs/architecture/decisions/ADR-0006-issue-lifecycle-reconciliation.md").read_text(encoding="utf-8")
        self.assertIn("has_terminal_non_dispatch_queue_result", source)
        self.assertIn('"stale_index"', source)
        self.assertIn("terminal non-dispatch queue marker", adr)
        self.assertIn("without misclassifying the Issue as manual review", adr)

    def test_adr_0006_separates_age_alerts_from_issue_state_transitions(self):
        adr = (ROOT / "docs/architecture/decisions/ADR-0006-issue-lifecycle-reconciliation.md").read_text(encoding="utf-8")
        self.assertIn("Age alone must never classify a target as succeeded/failed or authorize a retry", adr)
        self.assertIn("60 minutes or more", adr)
        self.assertIn("No automatic replay", adr)
        self.assertIn("Ordinary Issues without a trusted Gateway lifecycle marker are not changed", adr)

    def test_smoke_workflow_exposes_request_id_for_exact_run_correlation(self):
        workflow = (ROOT / ".github/workflows/gateway-target-lifecycle-smoke.yml").read_text(encoding="utf-8")
        self.assertIn("run-name: Gateway target lifecycle smoke / ${{ inputs.gateway_request_id }}", workflow)
        self.assertIn("gateway_source_issue_number:", workflow)
        self.assertIn("gateway_requester_id:", workflow)
        self.assertIn("gateway_requester_login:", workflow)
        self.assertIn("Validate injected Gateway context", workflow)

    def test_ambiguous_dispatch_outcomes_are_manual_review_not_success(self):
        source = (ROOT / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('"dispatched_unmatched":"manual_review"', source)
        self.assertIn('"already_dispatched":"manual_review"', source)


    def test_new_terminal_target_observation_wakes_serialized_apply_queue_once(self):
        source = (ROOT / "scripts/observe_target_workflows.py").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/gateway-target-workflow-observer.yml").read_text(encoding="utf-8")
        self.assertIn('write_output("queue_wakeup", "false")', source)
        self.assertIn('write_output("queue_wakeup", "true")', source)
        self.assertIn("actions: write", workflow)
        self.assertIn("id: observe", workflow)
        self.assertIn("steps.observe.outputs.queue_wakeup == 'true'", workflow)
        self.assertIn("gateway-inbox-queue.yml/dispatches", workflow)
        self.assertIn("queue-target-terminal-", workflow)
        queue = (ROOT / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn("cancel-in-progress: false", queue)


if __name__ == "__main__":
    unittest.main()
