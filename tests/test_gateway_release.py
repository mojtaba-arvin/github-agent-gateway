from __future__ import annotations

import unittest
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.validate_gateway_release import (
    ReleaseValidationError,
    validate_release,
)


class GatewayReleaseValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.changelog = """# Changelog

## [Unreleased]

## [1.2.0] - 2026-12-12

### Added
- Add a documented repository capability.

### Security
- Reject an invalid authorization boundary.
"""

    def test_repository_current_release_metadata_validates(self) -> None:
        root = Path(__file__).resolve().parents[1]
        version = (root / "VERSION").read_text(encoding="utf-8").strip()
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        validated, notes = validate_release(version, "v" + version, changelog)
        self.assertEqual(validated, version)
        self.assertIn("### Fixed", notes)

    def test_repository_candidate_cli_validates_temporary_release_fixture(self) -> None:
        root = Path(__file__).resolve().parents[1]
        version = (root / "VERSION").read_text(encoding="utf-8").strip()
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            (fixture / "VERSION").write_text(version + "\n", encoding="utf-8")
            (fixture / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
            notes = fixture / "release-notes.md"
            result = subprocess.run(
                [sys.executable, str(root / "scripts/validate_gateway_release.py"),
                 "--tag", "v" + version, "--root", str(fixture), "--write-notes", str(notes)],
                capture_output=True, text=True, timeout=10, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("validated Gateway release " + version, result.stderr)
            self.assertIn("# GitHub Agent Gateway v" + version, notes.read_text(encoding="utf-8"))

    def test_release_publication_uses_least_privilege_gateway_app_token(self) -> None:
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-product-release.yml").read_text(encoding="utf-8")
        token = workflow.split("Mint least-privilege Gateway Release App token", 1)[1].split("Create or verify GitHub Release", 1)[0]
        self.assertIn("permission-metadata: read", token)
        self.assertIn("permission-contents: write", token)
        self.assertIn("GH_TOKEN: ${{ steps.release-token.outputs.token }}", workflow)
        publish_job = workflow.split("  publish:", 1)[1].split("    steps:", 1)[0]
        self.assertIn("permissions:\n      contents: read", publish_job)
        self.assertNotIn("contents: write", publish_job)
        self.assertNotIn("GH_TOKEN: ${{ github.token }}", workflow)
        self.assertLess(workflow.index("Reconfirm tag target before publication"), workflow.index("Mint least-privilege Gateway Release App token"))
        self.assertLess(workflow.index("Mint least-privilege Gateway Release App token"), workflow.index("Create or verify GitHub Release"))
        self.assertIn("Build release provenance manifest", workflow)
        self.assertIn("Bind exact dated changelog heading into release notes", workflow)
        self.assertLess(workflow.index("Validate release metadata"), workflow.index("Bind exact dated changelog heading into release notes"))
        self.assertLess(workflow.index("Bind exact dated changelog heading into release notes"), workflow.index("Build release provenance manifest"))
        self.assertIn('heading="$(grep -m1 -E', workflow)
        self.assertIn("python3 .gateway-release-tools/scripts/build_gateway_release_manifest.py", workflow)
        self.assertNotIn("ref: main\\n          path: release-tools", workflow)
        self.assertIn("gateway-release-manifest.json#Gateway release provenance manifest", workflow)
        self.assertLess(workflow.index("Validate immutable self-consumer pin"), workflow.index("Run complete test suite on the tagged commit"))
        self.assertIn("--expected-pin-sha", workflow)
        self.assertIn("releases?per_page=100", workflow)
        self.assertIn("permission-issues: write", workflow)
        self.assertIn("permission-pull-requests: write", workflow)
        self.assertIn("gh issue create", workflow)
        self.assertIn('branch="chore/issue-${issue_number}"', workflow)
        self.assertNotIn("gateway-self-pin-${version_slug}", workflow)
        self.assertIn("Closes #$issue_number", workflow)
        self.assertIn("gh pr create --repo", workflow)
        self.assertIn("gh pr merge", workflow)
        self.assertIn("--auto --squash", workflow)
        self.assertLess(workflow.index("Create or verify GitHub Release"), workflow.index("Promote self-consumer pin through an idempotent PR"))
        self.assertLess(workflow.index("Run complete test suite on the tagged commit"), workflow.index("Build release provenance manifest"))
        self.assertLess(workflow.index("Build release provenance manifest"), workflow.index("Create or verify GitHub Release"))

    def test_future_release_title_is_exactly_the_tag(self) -> None:
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-product-release.yml").read_text(encoding="utf-8")
        self.assertIn('--title "$RELEASE_TAG"', workflow)
        self.assertNotIn('--title "GitHub Agent Gateway $RELEASE_TAG"', workflow)

    def test_accepts_matching_stable_release(self) -> None:
        version, notes = validate_release("1.2.0\n", "v1.2.0", self.changelog)
        self.assertEqual(version, "1.2.0")
        self.assertIn("### Added", notes)
        self.assertIn("### Security", notes)

    def test_accepts_matching_prerelease(self) -> None:
        changelog = self.changelog.replace("[1.2.0]", "[1.2.0-rc.1]")
        version, _ = validate_release("1.2.0-rc.1", "v1.2.0-rc.1", changelog)
        self.assertEqual(version, "1.2.0-rc.1")

    def test_rejects_development_version(self) -> None:
        with self.assertRaisesRegex(ReleaseValidationError, "development versions"):
            validate_release("0.1.0-dev.40", "v0.1.0-dev.40", self.changelog)

    def test_rejects_tag_version_mismatch(self) -> None:
        with self.assertRaisesRegex(ReleaseValidationError, "must exactly match"):
            validate_release("1.2.0", "v1.2.1", self.changelog)

    def test_rejects_non_semver_version(self) -> None:
        with self.assertRaisesRegex(ReleaseValidationError, "must be SemVer"):
            validate_release("1.2", "v1.2", self.changelog)

    def test_rejects_missing_changelog_heading(self) -> None:
        with self.assertRaisesRegex(ReleaseValidationError, "no dated version heading"):
            validate_release("1.3.0", "v1.3.0", self.changelog)

    def test_rejects_empty_changelog_section(self) -> None:
        changelog = "# Changelog\n\n## [1.2.0] - 2026-12-12\n"
        with self.assertRaisesRegex(ReleaseValidationError, "is empty"):
            validate_release("1.2.0", "v1.2.0", changelog)

    def test_rejects_section_without_recognized_category(self) -> None:
        changelog = (
            "# Changelog\n\n## [1.2.0] - 2026-12-12\n"
            "### Notes\n- Some text.\n"
        )
        with self.assertRaisesRegex(ReleaseValidationError, "recognized category"):
            validate_release("1.2.0", "v1.2.0", changelog)

    def test_rejects_invalid_release_date(self) -> None:
        changelog = (
            "# Changelog\n\n## [1.2.0] - 2026-13-40\n"
            "### Fixed\n- Fix a release validator edge case.\n"
        )
        with self.assertRaisesRegex(ReleaseValidationError, "valid calendar date"):
            validate_release("1.2.0", "v1.2.0", changelog)

    def test_rejects_category_without_user_facing_bullet(self) -> None:
        changelog = "# Changelog\n\n## [1.2.0] - 2026-12-12\n### Fixed\n"
        with self.assertRaisesRegex(ReleaseValidationError, "user-facing bullet"):
            validate_release("1.2.0", "v1.2.0", changelog)


if __name__ == "__main__":
    unittest.main()
