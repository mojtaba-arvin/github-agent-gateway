from __future__ import annotations

import unittest
from pathlib import Path


class AdmissionObserverWorkflowTests(unittest.TestCase):
    def test_observer_is_manual_only_and_requires_explicit_freshness_windows(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github/workflows/gateway-admission-observer.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertIn("snapshot_max_age_seconds:", workflow)
        self.assertIn("cost_sample_max_age_seconds:", workflow)
        self.assertIn("required: true", workflow)

    def test_observer_has_read_only_permissions_and_no_dispatch_side_effects(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github/workflows/gateway-admission-observer.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("actions: read", workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("issues: write", workflow)
        self.assertNotIn("pull-requests: write", workflow)
        self.assertNotIn("dispatch_gateway_apply.py", workflow)
        self.assertIn("scripts/download_gateway_api_usage_artifacts.py", workflow)
        self.assertIn("scripts/aggregate_gateway_api_usage.py", workflow)
        self.assertIn("GATEWAY_ADMISSION_POLICY_JSON", workflow)
        self.assertIn("vars.GATEWAY_ADMISSION_POLICY_JSON", workflow)
        self.assertIn("candidates/latest.json", workflow)
        self.assertIn("--policy-json", workflow)
        self.assertIn("--candidates-json", workflow)
        self.assertIn("retention-days: 7", workflow)


if __name__ == "__main__":
    unittest.main()
