from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/openstrategist-source-discovery.yml"


class OpenStrategistDiscoveryWorkflowTests(unittest.TestCase):
    def test_workflow_is_scheduled_and_has_operator_recovery_dispatch(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('cron: "7,22,37,52 * * * *"', workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("\n  push:", workflow)
        self.assertNotIn("\n  pull_request:", workflow)

    def test_workflow_uses_only_read_permissions_and_gateway_owned_credentials(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertIn("vars.OPENSTRATEGIST_COLLECTOR_APP_ID", workflow)
        self.assertIn("secrets.OPENSTRATEGIST_COLLECTOR_APP_PRIVATE_KEY", workflow)
        self.assertNotIn("OPENSTRATEGIST_COLLECTOR_APP_PRIVATE_KEY", workflow.split("run: |", 1)[-1])

    def test_workflow_uploads_only_short_lived_public_inventory(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("openstrategist-public-source-inventory.json", workflow)
        self.assertIn("retention-days: 1", workflow)
        self.assertIn("scripts/openstrategist_collection.py", workflow)
        self.assertNotIn("actions: write", workflow)
        self.assertNotIn("issues: write", workflow)

    def test_collection_script_does_not_target_arbitrary_destinations(self):
        script = (ROOT / "scripts/openstrategist_collection.py").read_text(encoding="utf-8")
        self.assertIn('"visibility_policy": "public-only"', script)
        self.assertIn('"private")', script)
        self.assertNotIn("contents: write", script)
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY", script)


if __name__ == "__main__":
    unittest.main()
