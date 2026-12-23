from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ReleaseWorkflowSecurityTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / "templates/python-pypi-release.yml").read_text(encoding="utf-8")

    def test_release_workflow_is_separate_and_pr_excluded(self):
        self.assertIn("agent-release:v1", self.workflow)
        self.assertIn("github.event.issue.pull_request == null", self.workflow)
        self.assertIn("release-approval", self.workflow)
        self.assertNotIn("permissions:\n      contents: write", self.workflow)

    def test_release_app_token_is_narrow_and_created_after_approval(self):
        self.assertIn("RELEASE_GATE_SENTINEL", self.workflow)
        self.assertIn("permission-contents: write", self.workflow)
        self.assertIn("permission-metadata: read", self.workflow)
        self.assertIn("actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc", self.workflow)
        self.assertLess(self.workflow.index("RELEASE_GATE_SENTINEL"), self.workflow.index("Mint one-repository Release App token"))
        self.assertNotIn("permission-administration: write", self.workflow)

    def test_release_only_pushes_annotated_tag_and_never_bypasses_protection(self):
        self.assertIn('git tag -a "$TAG" "$SOURCE_SHA"', self.workflow)
        self.assertIn('refs/tags/$TAG', self.workflow)
        self.assertNotIn("--force", self.workflow)
        self.assertNotIn("bypass", self.workflow.lower())

    def test_release_requires_exact_head_evidence_and_publish_readback(self):
        self.assertIn("PR gate", self.workflow)
        self.assertIn("verify_release_evidence.py --scope all", self.workflow)
        self.assertIn("uv lock --check", self.workflow)
        self.assertIn("Publish to PyPI", self.workflow)
        self.assertIn("releases/tags/$TAG", self.workflow)
        self.assertIn("https://pypi.org/pypi/", self.workflow)
        self.assertIn("GATEWAY_EXPECTED_DIGEST", self.workflow)


class GatewayProductReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / ".github/workflows/gateway-product-release.yml").read_text(encoding="utf-8")

    def test_release_tooling_checkout_does_not_persist_read_only_workflow_token(self):
        start = self.workflow.index("- name: Check out current release tooling")
        end = self.workflow.index("- name: Set up Python", start)
        checkout = self.workflow[start:end]
        self.assertIn("persist-credentials: false", checkout)

    def test_self_pin_git_push_uses_the_dedicated_promotion_app_token(self):
        promotion = self.workflow[self.workflow.index("- name: Promote self-consumer pin through an idempotent PR"):]
        self.assertIn("GH_TOKEN: ${{ steps.promotion-token.outputs.token }}", promotion)
        self.assertIn("gh auth setup-git", promotion)
        self.assertIn('git push origin "$branch"', promotion)

    def test_self_pin_promotion_pr_title_uses_policy_safe_version_slug(self):
        self.assertIn('--title "chore(release): promote gateway self-pin $version_slug"', self.workflow)
        self.assertNotIn('--title "chore(release): promote gateway self-pin to $RELEASE_TAG"', self.workflow)

if __name__ == "__main__":
    unittest.main()
