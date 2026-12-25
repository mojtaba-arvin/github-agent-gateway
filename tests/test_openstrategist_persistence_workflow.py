from __future__ import annotations

from pathlib import Path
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
            "source_artifact_attempt",
            "tracking_issue_number",
        ):
            self.assertIn(f"      {name}:", dispatch)
        self.assertGreaterEqual(dispatch.count("required: true"), 7)
        attempt_section = dispatch.split("      source_artifact_attempt:", 1)[1]
        self.assertIn('default: "1"', attempt_section)
        self.assertIn("mojtaba-repository-automation[bot]", workflow)
        self.assertIn('".github/workflows/openstrategist-evidence-ingestion.yml"', workflow)
        self.assertIn('run.get("conclusion") != "success"', workflow)
        self.assertIn('run.get("head_branch") != "main"', workflow)
        self.assertIn('run.get("run_attempt") != expected_attempt', workflow)
        self.assertIn('matches[0].get("expired") is not False', workflow)

    def test_artifact_replay_is_exact_and_pinned_to_source_run_attempt(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("openstrategist-public-evidence-${{ inputs.source_artifact_run_id }}-${{ inputs.source_artifact_attempt }}", workflow)
        self.assertIn("run-id: ${{ inputs.source_artifact_run_id }}", workflow)
        self.assertIn("github-token: ${{ github.token }}", workflow)
        self.assertIn("actions/download-artifact@fa0a91b85d4f404e444e00e005971372dc801d16", workflow)
        self.assertIn("openstrategist-ingestion/bundles", workflow)
        self.assertIn('find "$BUNDLE_DIR" -type f -name', workflow)
        self.assertIn("*.json", workflow)
        self.assertIn('cp -- "$source_file" "$target_file"', workflow)
        self.assertIn("scripts.evidence_contract", workflow)
        self.assertIn("scripts.audit_evidence_bundle", workflow)
        self.assertIn("python -m scripts.persist_evidence_bundles", workflow)
        self.assertIn("working-directory: openstrategist-destination", workflow)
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
        self.assertIn("gh pr merge", workflow)
        self.assertIn("--auto", workflow)
        self.assertIn("--squash", workflow)
        self.assertNotIn("git push origin main", workflow)
        self.assertIn('branch="feat/issue-${TRACKING_ISSUE_NUMBER}-recovery-${GITHUB_RUN_ID}"', workflow)
        self.assertIn("Refs #${TRACKING_ISSUE_NUMBER}.", workflow)
        self.assertNotIn("issue-312", workflow)
        self.assertNotIn("Refs #312", workflow)
        self.assertIn('git commit -m "feat(evidence): persist gateway evidence bundles"', workflow)

    def test_target_tracking_issue_is_open_feat_issue_with_gateway_marker_before_persist(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("tracking_issue_number:", workflow)
        self.assertIn("permission-issues: read", workflow)
        self.assertIn("Validate OpenStrategist persistence tracking issue", workflow)
        self.assertIn('issue.get("state") != "open"', workflow)
        self.assertIn('"pull_request" in issue', workflow)
        self.assertIn("gateway-evidence-persistence:v1", workflow)
        self.assertIn('r"^feat\\([a-z0-9-]+\\):\\s+\\S"', workflow)
        self.assertLess(
            workflow.index("Validate Gateway identity and exact source artifact"),
            workflow.index("Mint exact-destination Gateway issue-read token"),
        )
        self.assertLess(
            workflow.index("Validate OpenStrategist persistence tracking issue"),
            workflow.index("Mint exact-destination Gateway write token"),
        )
        self.assertLess(
            workflow.index("Validate OpenStrategist persistence tracking issue"),
            workflow.index("Open normal pull request for newly persisted bundles"),
        )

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
