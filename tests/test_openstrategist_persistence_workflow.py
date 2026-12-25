from __future__ import annotations

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/openstrategist-evidence-persistence.yml"


class OpenStrategistEvidencePersistenceWorkflowTests(unittest.TestCase):
    def test_persistence_requires_gateway_identity_and_exact_source_run(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        dispatch = workflow.split("  workflow_dispatch:", 1)[1].split("\npermissions:", 1)[0]
        for name in (
            "gateway_request_id",
            "gateway_source_issue_number",
            "gateway_requester_id",
            "gateway_requester_login",
            "source_artifact_run_id",
        ):
            self.assertIn(f"      {name}:", dispatch)
            match = re.search(rf"(?ms)^      {re.escape(name)}:\n(.*?)(?=^      [a-z_]+:|\\Z)", dispatch)
            self.assertIsNotNone(match, name)
            self.assertIn("required: true", match.group(1), name)
        attempt_section = dispatch.split("      source_artifact_attempt:", 1)[1]
        self.assertIn("required: true", attempt_section)
        self.assertIn('default: "1"', attempt_section)
        self.assertIn(r'^[1-9][0-9]{0,3}        self.assertIn('".github/workflows/openstrategist-evidence-ingestion.yml"', workflow)
        self.assertIn('run.get("conclusion") != "success"', workflow)
        self.assertIn('run.get("head_branch") != "main"', workflow)
        self.assertIn('matches[0].get("expired") is not False', workflow)

    def test_artifact_replay_is_exact_and_pinned_to_source_run_attempt(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("openstrategist-public-evidence-${{ inputs.source_artifact_run_id }}-${{ inputs.source_artifact_attempt }}", workflow)
        self.assertIn("run-id: ${{ inputs.source_artifact_run_id }}", workflow)
        self.assertIn("github-token: ${{ github.token }}", workflow)
        self.assertIn("actions/download-artifact@fa0a91b85d4f404e444e00e005971372dc801d16", workflow)
        self.assertIn("openstrategist-ingestion/bundles", workflow)
        self.assertIn('find "$BUNDLE_DIR" -type f -name \'*.json\' -print0', workflow)
        self.assertIn('cp -- "$source_file" "$target_file"', workflow)
        self.assertIn("scripts/persist_evidence_bundles.py", workflow)
        self.assertIn("--input-dir", workflow)
        self.assertIn("--output-root data/ingestion/github", workflow)

    def test_write_token_is_exact_destination_scoped_and_only_used_for_pr(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("repositories: openstrategist", workflow)
        self.assertIn("permission-contents: write", workflow)
        self.assertIn("permission-pull-requests: write", workflow)
        self.assertIn("permission-contents: read", workflow)
        self.assertIn("repository: mojtaba-arvin/openstrategist", workflow)
        self.assertLess(workflow.index("Validate Gateway identity"), workflow.index("Mint exact-destination Gateway write token"))
        self.assertLess(workflow.index("Stage newly persisted canonical bundles"), workflow.index("Mint exact-destination Gateway write token"))
        self.assertIn("git push origin", workflow)
        self.assertIn("gh pr create", workflow)
        self.assertNotIn("git push origin main", workflow)
        self.assertIn("feat/issue-312-source-bundles-", workflow)
        self.assertIn('git commit -m "feat(evidence): persist gateway evidence bundles"', workflow)

    def test_idempotent_replay_does_not_create_branch_or_pr(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("git diff --cached --quiet", workflow)
        self.assertIn("idempotent replay created no branch or PR", workflow)
        self.assertIn("Only new canonical files are added", workflow)

    def test_workflow_does_not_write_to_source_repositories_or_enable_default_persistence(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("permissions:\n  actions: read\n  contents: read", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertNotIn("push:", workflow)
        self.assertIn("No source repository is written", workflow)


if __name__ == "__main__":
    unittest.main()
, workflow)
        self.assertIn('run.get("run_attempt") != expected_attempt', workflow)
        self.assertIn("mojtaba-repository-automation[bot]", workflow)
        self.assertIn('".github/workflows/openstrategist-evidence-ingestion.yml"', workflow)
        self.assertIn('run.get("conclusion") != "success"', workflow)
        self.assertIn('run.get("head_branch") != "main"', workflow)
        self.assertIn('matches[0].get("expired") is not False', workflow)

    def test_artifact_replay_is_exact_and_pinned_to_source_run_attempt(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("openstrategist-public-evidence-${{ inputs.source_artifact_run_id }}-${{ inputs.source_artifact_attempt }}", workflow)
        self.assertIn("run-id: ${{ inputs.source_artifact_run_id }}", workflow)
        self.assertIn("github-token: ${{ github.token }}", workflow)
        self.assertIn("actions/download-artifact@fa0a91b85d4f404e444e00e005971372dc801d16", workflow)
        self.assertIn("openstrategist-ingestion/bundles", workflow)
        self.assertIn("scripts/persist_evidence_bundles.py", workflow)
        self.assertIn("--input-dir", workflow)
        self.assertIn("--output-root data/ingestion/github", workflow)

    def test_write_token_is_exact_destination_scoped_and_only_used_for_pr(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("repositories: openstrategist", workflow)
        self.assertIn("permission-contents: write", workflow)
        self.assertIn("permission-pull-requests: write", workflow)
        self.assertIn("repository: mojtaba-arvin/openstrategist", workflow)
        self.assertIn("git push origin", workflow)
        self.assertIn("gh pr create", workflow)
        self.assertNotIn("git push origin main", workflow)
        self.assertIn("feat/issue-312-source-bundles-", workflow)
        self.assertIn('git commit -m "feat(evidence): persist gateway evidence bundles"', workflow)

    def test_idempotent_replay_does_not_create_branch_or_pr(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("git diff --cached --quiet", workflow)
        self.assertIn("idempotent replay created no branch or PR", workflow)
        self.assertIn("Only new canonical files are added", workflow)

    def test_workflow_does_not_write_to_source_repositories_or_enable_default_persistence(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("permissions:\n  actions: read\n  contents: read", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertNotIn("push:", workflow)
        self.assertIn("No source repository is written", workflow)


if __name__ == "__main__":
    unittest.main()
