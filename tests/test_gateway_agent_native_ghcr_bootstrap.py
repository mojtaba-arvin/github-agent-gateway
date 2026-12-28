import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "gateway-agent-native-ghcr-bootstrap.yml"
CAPABILITIES = ROOT / "docs" / "product" / "capabilities.md"
RUNBOOK = ROOT / "docs" / "operator" / "agent-native-ghcr-package-bootstrap.md"


def job_block(source: str, name: str) -> str:
    match = re.search(
        rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)",
        source,
    )
    if not match:
        raise AssertionError(f"workflow job {name!r} is missing")
    return match.group(1)


class AgentNativeGhcrBootstrapWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = WORKFLOW.read_text(encoding="utf-8")

    def test_dispatch_requires_gateway_and_owner_context(self):
        trigger = self.workflow.split("  workflow_dispatch:", 1)[1].split("\npermissions:", 1)[0]
        for field in (
            "gateway_request_id",
            "gateway_source_issue_number",
            "gateway_requester_id",
            "gateway_requester_login",
            "gateway_target_issue_number",
        ):
            self.assertRegex(trigger, rf"(?ms){field}:\n\s+description:.*?\n\s+required: true")
        auth = job_block(self.workflow, "gateway-dispatch-auth")
        self.assertIn('GATEWAY_ACTOR" == "mojtaba-repository-automation[bot]"', auth)
        self.assertIn('GATEWAY_ACTOR_ID" == "365439602"', auth)
        self.assertIn('GATEWAY_REQUESTER_ID" == "6056661"', auth)
        self.assertIn('GATEWAY_REQUESTER_LOGIN" == "mojtaba-arvin"', auth)
        self.assertIn('GATEWAY_TARGET_ISSUE_NUMBER" == "1192"', auth)

    def test_app_token_is_scoped_to_fixed_target_and_package_write(self):
        block = job_block(self.workflow, "bootstrap-private-packages")
        self.assertIn("actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc", block)
        self.assertIn("repositories: agent-native", block)
        self.assertIn("permission-contents: read", block)
        self.assertIn("permission-packages: write", block)
        self.assertNotIn("secrets.M3_EVALUATOR_REGISTRY_TOKEN", block)
        self.assertNotIn("secrets.PAT", block)

    def test_only_two_fixed_packages_are_published(self):
        block = job_block(self.workflow, "bootstrap-private-packages")
        self.assertIn("agent-native-m3-evaluator-hidden-preflight-v2", block)
        self.assertIn("agent-native-m3-evaluator-evidence-hidden-preflight-v2", block)
        self.assertNotIn("inputs.target_repository", self.workflow)
        self.assertNotIn("inputs.package_name", self.workflow)
        self.assertIn('LABEL org.opencontainers.image.source="https://github.com/mojtaba-arvin/agent-native"', block)

    def test_private_visibility_is_verified_without_mutating_visibility(self):
        block = job_block(self.workflow, "bootstrap-private-packages")
        self.assertIn("docker logout ghcr.io", block)
        self.assertIn('if docker pull "$tag"', block)
        self.assertIn("anonymous_pull_denied", block)
        self.assertIn("authenticated_pull_verified", block)
        self.assertNotIn("gh api --method PATCH", block)
        self.assertNotIn("package_visibility", block)

    def test_summary_artifact_contains_no_credential_material(self):
        block = job_block(self.workflow, "bootstrap-private-packages")
        self.assertIn("agent-native-ghcr-bootstrap-results/summary.json", block)
        self.assertIn("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", block)
        self.assertNotIn("GHCR_TOKEN", block.split("Upload redacted package bootstrap summary", 1)[-1])

    def test_operator_docs_keep_packages_api_not_exposed(self):
        capabilities = CAPABILITIES.read_text(encoding="utf-8")
        runbook = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("does not expose a package-visibility mutation", capabilities)
        self.assertIn("fixed-purpose", capabilities)
        self.assertIn("no pat", runbook.lower())
        self.assertIn("anonymous pull", runbook.lower())
        self.assertIn("fail-closed", runbook.lower())


if __name__ == "__main__":
    unittest.main()
