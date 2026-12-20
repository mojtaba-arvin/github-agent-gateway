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
        self.assertIn("gateway_request_id:", workflow)
        self.assertIn("inputs.gateway_request_id", workflow.splitlines()[2])
        self.assertNotIn("schedule:", workflow)
        self.assertIn("snapshot_max_age_seconds:", workflow)
        self.assertIn("cost_sample_max_age_seconds:", workflow)
        self.assertIn("required: true", workflow)

    def test_queue_exports_candidate_artifact_after_apply_dispatch_step(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github/workflows/gateway-inbox-queue.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("GATEWAY_ADMISSION_CANDIDATES_FILE: gateway-admission-candidates.json", workflow)
        self.assertIn("gateway-admission-candidates-${{ github.run_id }}", workflow)
        self.assertIn("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", workflow)
        self.assertIn("retention-days: 7", workflow)
        self.assertLess(
            workflow.index("name: Dispatch admitted Apply requests asynchronously"),
            workflow.index("name: Upload privacy-safe admission candidates for shadow observation"),
        )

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
        self.assertIn("PYTHONPATH: ${{ github.workspace }}", workflow)
        self.assertIn("GATEWAY_ADMISSION_POLICY_JSON", workflow)
        self.assertIn("vars.GATEWAY_ADMISSION_POLICY_JSON", workflow)
        self.assertIn("candidates/latest.json", workflow)
        self.assertIn("--policy-json", workflow)
        self.assertIn("--candidates-json", workflow)
        self.assertIn("retention-days: 7", workflow)

    def test_exact_candidate_artifact_input_is_pinned_without_latest_fallback(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github/workflows/gateway-admission-observer.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("candidate_artifact_id:", workflow)
        self.assertIn("Optional exact candidate artifact ID to pin", workflow)
        self.assertIn("CANDIDATE_ARTIFACT_ID: ${{ inputs.candidate_artifact_id }}", workflow)
        self.assertIn('if [ -n "$CANDIDATE_ARTIFACT_ID" ]; then', workflow)
        self.assertIn('--candidate-artifact-id "$CANDIDATE_ARTIFACT_ID"', workflow)
        self.assertIn("scripts/download_gateway_api_usage_artifacts.py", workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("issues: write", workflow)
        self.assertNotIn("pull-requests: write", workflow)

    def test_one_run_policy_input_is_read_only_and_does_not_change_repository_configuration(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github/workflows/gateway-admission-observer.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("shadow_policy_json:", workflow)
        self.assertIn("Optional one-run policy JSON for read-only shadow evaluation", workflow)
        self.assertIn("SHADOW_POLICY_JSON: ${{ inputs.shadow_policy_json }}", workflow)
        self.assertIn('POLICY_JSON="${SHADOW_POLICY_JSON:-$GATEWAY_ADMISSION_POLICY_JSON}"', workflow)
        self.assertIn('printf \'%s\' "$POLICY_JSON" > admission-policy.json', workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("issues: write", workflow)
        self.assertNotIn("pull-requests: write", workflow)


if __name__ == "__main__":
    unittest.main()
