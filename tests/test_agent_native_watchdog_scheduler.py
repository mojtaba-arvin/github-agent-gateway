from pathlib import Path
import unittest


class AgentNativeWatchdogSchedulerContractTests(unittest.TestCase):
    def test_scheduler_keeps_five_minute_offset_cron_and_adds_correlated_manual_dispatch(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/agent-native-process-watchdog-scheduler.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "2-59/5 * * * *"', workflow)
        self.assertNotIn('cron: "*/5 * * * *"', workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("gateway_request_id:", workflow)
        self.assertIn('default: ""', workflow)
        run_name = next(line for line in workflow.splitlines() if line.startswith("run-name:"))
        self.assertNotIn("${{ inputs.gateway_request_id", run_name)
        self.assertIn("github.event_name == 'workflow_dispatch' && github.event.inputs.gateway_request_id || github.run_id", run_name)
        self.assertIn("gateway_request_id: ${{ github.event_name == 'workflow_dispatch' && github.event.inputs.gateway_request_id || '' }}", workflow)
        self.assertIn("uses: ./.github/workflows/agent-native-process-watchdog.yml", workflow)
        watchdog = (root / ".github/workflows/agent-native-process-watchdog.yml").read_text(encoding="utf-8")
        self.assertIn("  workflow_call:", watchdog)
        self.assertIn("GATEWAY_REQUEST_ID: ${{ inputs.gateway_request_id || '' }}", watchdog)

    def test_scheduler_does_not_duplicate_the_watchdog_schedule(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/agent-native-process-watchdog-scheduler.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow.count('cron: "2-59/5 * * * *"'), 1)


if __name__ == "__main__":
    unittest.main()
