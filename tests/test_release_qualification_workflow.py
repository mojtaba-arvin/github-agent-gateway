from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PythonReleaseQualificationTests(unittest.TestCase):
    def test_release_preview_dispatches_only_the_fixed_qualification_workflow(self):
        release = (ROOT / "templates/python-pypi-release.yml").read_text(encoding="utf-8")
        preview = release.split("  preview:", 1)[1].split("\n  apply:", 1)[0]
        self.assertIn("actions: write", preview)
        self.assertIn("release-qualification.yml/dispatches", preview)
        self.assertIn("gateway_request_id", preview)
        self.assertIn("source_sha", preview)
        self.assertIn("run.get(\"path\") != \".github/workflows/release-qualification.yml\"", release)
        self.assertIn("QUALIFICATION_CHECK_RUN_ID", release)
        self.assertIn("exact-source release qualification run", release)

    def test_release_apply_revalidates_qualification_after_environment_gate(self):
        release = (ROOT / "templates/python-pypi-release.yml").read_text(encoding="utf-8")
        apply = release.split("  apply:", 1)[1]
        self.assertIn("name: release-approval", apply)
        self.assertIn("independent Environment reviewer identity", apply)
        self.assertIn("Prevent self-review", apply)
        self.assertIn("QUALIFICATION_RUN_ID", apply)
        self.assertIn("run.get(\"conclusion\") != \"success\"", apply)
        self.assertIn("Mint one-repository Release App token after Environment approval", apply)
        self.assertLess(apply.index("release-approval"), apply.index("Mint one-repository Release App token after Environment approval"))

    def test_qualification_runs_full_required_quality_matrix_on_exact_sha(self):
        qualification = (ROOT / "templates/python-pypi-release-qualification.yml").read_text(encoding="utf-8")
        self.assertIn("run-name: Release qualification ${{ inputs.gateway_request_id }}", qualification)
        self.assertIn("requested != os.environ[\"GITHUB_SHA\"]", qualification)
        self.assertIn("uses: ./.github/workflows/tests.yml", qualification)
        self.assertIn("run_adversarial: true", qualification)
        self.assertIn("scope: full", qualification)
        self.assertIn("uses: ./.github/workflows/package-artifacts.yml", qualification)
        self.assertIn("uses: ./.github/workflows/website-data-preflight.yml", qualification)
        self.assertIn("uses: ./.github/workflows/agent-tooling.yml", qualification)
        self.assertIn("uses: ./.github/workflows/openapi-contract.yml", qualification)
        self.assertIn("name: PR gate", qualification)
        self.assertNotIn("contents: write", qualification)
        self.assertNotIn("secrets.RELEASE_APP_PRIVATE_KEY", qualification)
        self.assertIn("no release may proceed", qualification)


if __name__ == "__main__":
    unittest.main()
