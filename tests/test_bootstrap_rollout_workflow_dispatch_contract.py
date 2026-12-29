from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = (
    ".github/workflows/bootstrap-consumer-discovery.yml",
    ".github/workflows/bootstrap-consumer-release-impact.yml",
)
REQUIRED_INPUTS = (
    "gateway_request_id",
    "source_issue_number",
    "actor_id",
    "actor_login",
)


class BootstrapRolloutWorkflowDispatchContractTests(unittest.TestCase):
    def test_scheduled_workflows_declare_gateway_request_context_inputs(self):
        for relative in WORKFLOWS:
            workflow = (ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("workflow_dispatch:", workflow)
            self.assertIn("inputs.gateway_request_id || github.run_id", workflow)
            for name in REQUIRED_INPUTS:
                self.assertIn(f"      {name}:", workflow)
                self.assertIn("        required: false", workflow)
                self.assertIn("        type: string", workflow)
            self.assertIn('cron: "*/15 * * * *"', workflow)

    def test_consumer_rollout_schedules_preview_and_keeps_manual_apply_controls(self):
        workflow = (ROOT / ".github/workflows/bootstrap-consumer-rollout.yml").read_text(encoding="utf-8")
        self.assertIn("schedule:", workflow)
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("scope_expanded:", workflow)
        self.assertIn("if: github.event_name == 'schedule' || inputs.scope_expanded == true", workflow)
        self.assertIn("mode:", workflow)
        self.assertIn("apply_scope_confirmed:", workflow)
        self.assertIn("github.event_name == 'schedule' && 'preview'", workflow)
        for name in ("source_issue_number", "actor_id", "actor_login"):
            self.assertIn(f"      {name}:", workflow)
        self.assertIn("GATEWAY_SOURCE_ISSUE_NUMBER: ${{ inputs.source_issue_number || '' }}", workflow)
        self.assertIn("GATEWAY_ACTOR_ID: ${{ inputs.actor_id || '' }}", workflow)
        self.assertIn("GATEWAY_ACTOR_LOGIN: ${{ inputs.actor_login || '' }}", workflow)
        self.assertNotIn("GATEWAY_ACTOR_ID: ${{ github.actor_id }}", workflow)
        self.assertNotIn("GATEWAY_ACTOR_LOGIN: ${{ github.actor }}", workflow)

    def test_early_classification_failure_has_always_run_report_readback(self):
        workflow = (ROOT / ".github/workflows/bootstrap-consumer-rollout.yml").read_text(encoding="utf-8")
        self.assertIn("BOOTSTRAP_REPORT_DIR: artifacts/bootstrap-consumer-rollout-report", workflow)
        self.assertIn("BOOTSTRAP_ROLLOUT_REPORT_DIR: artifacts/bootstrap-consumer-rollout-report", workflow)
        self.assertIn('report_path="${BOOTSTRAP_ROLLOUT_REPORT_DIR}/bootstrap-consumer-rollout-report.json"', workflow)
        self.assertIn("BOOTSTRAP_REPORT_SCOPE_EXPANDED:", workflow)
        self.assertIn("id: upload-report", workflow)
        self.assertIn("if: always()", workflow)
        self.assertIn("steps.upload-report.outcome == 'success'", workflow)
        self.assertIn("steps.download-report.outcome == 'success'", workflow)

    def test_discovery_and_classification_remain_read_only(self):
        for relative in WORKFLOWS:
            workflow = (ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("permission-contents: read", workflow)
            self.assertNotIn("permission-contents: write", workflow)


if __name__ == "__main__":
    unittest.main()
