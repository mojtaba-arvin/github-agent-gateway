from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/openstrategist-source-discovery.yml"
INGESTION_WORKFLOW = ROOT / ".github/workflows/openstrategist-evidence-ingestion.yml"


class OpenStrategistDiscoveryWorkflowTests(unittest.TestCase):
    def test_ingestion_entrypoint_resolves_gateway_package_when_run_as_script(self):
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "openstrategist_ingest.py"), "--help"],
            cwd=tempfile.gettempdir(),
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage:", result.stdout.lower())

    def test_workflow_is_scheduled_only_without_manual_trigger(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('cron: "7,22,37,52 * * * *"', workflow)
        self.assertNotIn("\n  push:", workflow)
        self.assertNotIn("\n  pull_request:", workflow)

    def test_workflow_uses_only_read_permissions_and_gateway_owned_credentials(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertIn("vars.GATEWAY_APP_ID", workflow)
        self.assertIn("secrets.GATEWAY_APP_PRIVATE_KEY", workflow)
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY", workflow.split("run: |", 1)[-1])

    def test_workflow_uploads_only_short_lived_public_inventory(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("openstrategist-public-source-inventory.json", workflow)
        self.assertIn("retention-days: 1", workflow)
        self.assertIn("scripts/openstrategist_collection.py", workflow)
        self.assertNotIn("actions: write", workflow)
        self.assertNotIn("issues: write", workflow)

    def test_ingestion_workflow_is_scheduled_and_gateway_dispatchable(self):
        workflow = INGESTION_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('cron: "31 */6 * * *"', workflow)
        self.assertIn("\n  workflow_dispatch:", workflow)
        self.assertIn("gateway_request_id:", workflow)
        self.assertIn("inputs.gateway_request_id", workflow)
        self.assertNotIn("\n  push:", workflow)
        self.assertNotIn("\n  pull_request:", workflow)
        self.assertIn("permission-contents: write", workflow)
        self.assertIn("permission-pull-requests: write", workflow)
        self.assertIn("permission-checks: read", workflow)
        self.assertIn("GITHUB_RUN_NUMBER", workflow)
        self.assertIn("batch_size:", workflow)
        self.assertIn("type: number", workflow)
        self.assertIn("default: 25", workflow)
        self.assertIn("BATCH_SIZE: ${{ inputs.batch_size || 25 }}", workflow)
        self.assertIn('--batch-size "$BATCH_SIZE"', workflow)
        self.assertIn("safe_bundle_id", workflow)
        self.assertIn("rm -f", workflow)
        self.assertIn("--no-renames --diff-filter=ACM", workflow)
        self.assertIn("--no-renames --diff-filter=D", workflow)
        self.assertIn("persist-credentials: true", workflow)
        self.assertNotIn("OPENSTRATEGIST_EVIDENCE_WRITER_TOKEN", workflow)
        self.assertIn("repositories: openstrategist", workflow)
        self.assertIn("GATEWAY_APP_PRIVATE_KEY", workflow)
        self.assertIn("GATEWAY_APP_PRIVATE_KEY", workflow)
        ingestion_script = (ROOT / "scripts/openstrategist_ingest.py").read_text(encoding="utf-8")
        self.assertIn("audit_evidence_bundle.py", ingestion_script)
        self.assertIn("safe_bundle_filename", ingestion_script)
        self.assertIn("replace", ingestion_script)
        self.assertNotIn("gh pr checks", workflow)
        self.assertIn("check-runs?per_page=100", workflow)
        self.assertIn("policy-gate", workflow)
        self.assertIn("deadline=$((SECONDS + 1200))", workflow)
        self.assertIn("current_head_sha", workflow)
        self.assertIn("gh pr merge", workflow)
        self.assertIn("git -C \"$DESTINATION_DIR\" fetch origin main", workflow)
        self.assertIn("rev-parse \"origin/main:$path\"", workflow)
        self.assertIn("openstrategist-changed-paths.txt", workflow)
        self.assertIn("[OpenStrategist] Collection Inbox", workflow)

    def test_ingestion_uses_collector_with_immutable_full_bundle_identity(self):
        workflow = INGESTION_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("ref: 13ce41432c60bb15a1a7170b7fa38fa6ed2c6b44", workflow)
        self.assertNotIn("ref: 2734c14a041698b6e0acf2f0238a2f4384f22c1f", workflow)
        self.assertNotIn("ref: 130c514799fb088c57eb896b5d98855d6db5bfb5", workflow)
        ingestion_script = (ROOT / "scripts/openstrategist_ingest.py").read_text(encoding="utf-8")
        self.assertIn('"--max-pr-checks", "5"', ingestion_script)
        self.assertIn('collector_environment(token, source_output / "api-usage.json", args.collector_root)', ingestion_script)
        self.assertIn('GATEWAY_API_USAGE_CREDENTIAL_KIND', ingestion_script)
        self.assertIn('source/*/api-usage.json', workflow)

    def test_collection_script_does_not_target_arbitrary_destinations(self):
        script = (ROOT / "scripts/openstrategist_collection.py").read_text(encoding="utf-8")
        self.assertIn('"visibility_policy": "public-and-recently-active-14-days-nonfork-nonarchived"', script)
        self.assertIn("SOURCE_ACTIVITY_WINDOW = timedelta(days=14)", script)
        self.assertIn('"private")', script)
        self.assertNotIn("contents: write", script)
        self.assertIn('"checks": "read"', script)
        self.assertIn("GATEWAY_APP_PRIVATE_KEY", script)


if __name__ == "__main__":
    unittest.main()


def test_source_discovery_supports_manual_read_only_acceptance_runs():
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/openstrategist-source-discovery.yml").read_text(encoding="utf-8")
    assert "  schedule:" in workflow
    assert 'cron: "7,22,37,52 * * * *"' in workflow
    assert "  workflow_dispatch:" in workflow
    dispatch = workflow.split("  workflow_dispatch:", 1)[1].split("\npermissions:", 1)[0]
    assert "gateway_request_id:" in dispatch
    assert "run-name: OpenStrategist source discovery / ${{ inputs.gateway_request_id }}" in workflow
    assert "repositories:" not in dispatch
    assert "private_key:" not in dispatch
    assert "repositories: agent-native" not in workflow
