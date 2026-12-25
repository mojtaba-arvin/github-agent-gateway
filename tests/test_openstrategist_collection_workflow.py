from __future__ import annotations

from pathlib import Path
import re
import unittest

from scripts.openstrategist_collection import configured_max_pages

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/openstrategist-source-discovery.yml"
INGESTION_WORKFLOW = ROOT / ".github/workflows/openstrategist-evidence-ingestion.yml"


class OpenStrategistDiscoveryWorkflowTests(unittest.TestCase):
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

    def test_ingestion_workflow_requires_gateway_identity_and_exact_read_only_scope(self):
        workflow = INGESTION_WORKFLOW.read_text(encoding="utf-8")
        dispatch = workflow.split("  workflow_dispatch:", 1)[1].split("\npermissions:", 1)[0]
        for name in ("gateway_request_id", "gateway_source_issue_number", "gateway_requester_id", "gateway_requester_login", "exact_source_repository_ids"):
            self.assertIn(f"      {name}:", dispatch)
            match = re.search(rf"(?ms)^      {re.escape(name)}:\n(.*?)(?=^      [a-z_]+:|\Z)", dispatch)
            self.assertIsNotNone(match, name)
            self.assertIn("required: true", match.group(1), name)
        self.assertNotIn("\n  schedule:", workflow)
        self.assertNotIn("batch_size:", workflow)
        self.assertNotIn("Persist accepted bundles", workflow)
        self.assertNotIn("gh pr create", workflow)
        self.assertNotIn("gh pr merge", workflow)
        self.assertNotIn("permission-contents: write", workflow)
        self.assertNotIn("permission-pull-requests: write", workflow)
        self.assertIn("permission-contents: read", workflow)
        self.assertIn("mojtaba-repository-automation[bot]", workflow)
        self.assertIn("requested.issubset(allowed)", workflow)
        self.assertIn("expected_owner_id=requester_id", workflow)
        self.assertIn("expected_owner_login=os.environ.get(\"GATEWAY_REQUESTER_LOGIN\", \"\"),", workflow)
        self.assertIn("--expected-owner-id \"$GATEWAY_REQUESTER_ID\"", workflow)
        self.assertIn("--expected-owner-login \"$GATEWAY_REQUESTER_LOGIN\"", workflow)
        self.assertIn("exact_source_repository_ids is limited to 5 repositories per run", workflow)
        self.assertIn("--destination-root", workflow)
        self.assertIn('OPENSTRATEGIST_MAX_PAGES: "1"', workflow)
        self.assertIn('--max-pages-per-endpoint "1"', workflow)
        self.assertIn("source/*/api-usage.json", workflow)
        self.assertIn("retention-days: 7", workflow)

    def test_ingestion_serializes_batches_to_respect_hourly_api_budget(self):
        workflow = INGESTION_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertIn("permission-actions: read", workflow)
        self.assertIn("steps.actions-read-token.outputs.token", workflow)
        self.assertIn("Enforce the owner-portfolio hourly API budget", workflow)
        self.assertIn("actions/workflows/openstrategist-evidence-ingestion.yml/runs?per_page=50&event=workflow_dispatch", workflow)
        self.assertIn("time.sleep(delay)", workflow)
        self.assertIn("timeout-minutes: 90", workflow)
        self.assertIn("group: openstrategist-public-evidence-ingestion", workflow)
        self.assertIn("cancel-in-progress: false", workflow)

    def test_ingest_script_requires_owner_policy_allowlist_ids(self):
        script = (ROOT / "scripts/openstrategist_ingest.py").read_text(encoding="utf-8")
        self.assertIn("allowlisted_repository_ids", script)
        self.assertIn("exact source repository IDs are required; batch discovery is disabled", script)
        self.assertIn("set(exact_repository_ids).issubset(allowed_repository_ids)", script)
        self.assertIn("owner_portfolio_repository_ids", script)
        self.assertIn("--expected-owner-id", script)
        self.assertIn("--expected-owner-login", script)
        self.assertIn("--destination-root", script)
        self.assertIn("--max-pages-per-endpoint", script)

    def test_collection_page_limit_is_bounded_and_configurable(self):
        self.assertEqual(configured_max_pages(None), 20)
        self.assertEqual(configured_max_pages("1"), 1)
        for raw in ("0", "21", "unbounded"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                configured_max_pages(raw)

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
