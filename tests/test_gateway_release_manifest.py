from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.build_gateway_release_manifest import (
    ARTIFACT_NAME,
    MANIFEST_NAME,
    ManifestValidationError,
    WORKFLOW_PATH,
    build_manifest,
)


class GatewayReleaseManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "VERSION").write_text("1.2.0\n", encoding="utf-8")
        self.changelog = (
            "# Changelog\n\n"
            "## [1.2.0] - 2026-12-19\n\n"
            "### Added\n- A tested release manifest.\n"
        )
        (self.root / "CHANGELOG.md").write_text(self.changelog, encoding="utf-8")
        (self.root / ".github").mkdir()
        (self.root / ".github/agent-gateway.json").write_text(json.dumps({
            "gateway_ref": "a" * 40, "gateway_skill_version": "1.2.0"
        }), encoding="utf-8")
        (self.root / ".github/agent-gateway-skill.json").write_text(json.dumps({
            "source": {"ref": "a" * 40}, "version": "1.2.0"
        }), encoding="utf-8")
        (self.root / "bootstrap-manifest.json").write_text(json.dumps({
            "gateway": {"commit": "a" * 40, "skill_version": "1.2.0"},
            "desired_state": {"components": {"github-agent-gateway": {
                "commit": "a" * 40, "version": "1.2.0"
            }}}
        }), encoding="utf-8")
        self.notes = self.root / "release-notes.md"
        self.notes.write_text(
            "# GitHub Agent Gateway v1.2.0\n\n"
            "## [1.2.0] - 2026-12-19\n\n"
            "### Added\n- A tested release manifest.\n",
            encoding="utf-8",
        )
        self.args = {
            "root": self.root,
            "tag": "v1.2.0",
            "target_sha": "a" * 40,
            "release_notes_path": self.notes,
            "workflow_run_id": 12345,
            "workflow_run_attempt": 2,
            "environ": {
                "GATEWAY_PREVIOUS_RELEASE_TAG": "v1.2.0",
                "GATEWAY_PREVIOUS_RELEASE_SHA": "a" * 40,
            },
        }

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_builds_exact_provenance_manifest(self) -> None:
        manifest = build_manifest(**self.args)
        self.assertEqual(manifest["artifact_name"], ARTIFACT_NAME)
        self.assertEqual(manifest["artifact_file"], MANIFEST_NAME)
        self.assertEqual(manifest["workflow_path"], WORKFLOW_PATH)
        self.assertEqual(manifest["tag"], "v1.2.0")
        self.assertEqual(manifest["target_sha"], "a" * 40)
        self.assertEqual(manifest["workflow_run_id"], 12345)
        self.assertEqual(manifest["workflow_run_attempt"], 2)
        self.assertEqual(manifest["changelog_sha256"], hashlib.sha256(self.changelog.encode()).hexdigest())
        self.assertEqual(manifest["release_notes_sha256"], hashlib.sha256(self.notes.read_bytes()).hexdigest())
        self.assertEqual(manifest["validation_status"], "passed")
        self.assertEqual(manifest["validation_steps"], ["tag-target", "version-changelog", "self-pin-consistency", "full-test-suite"])
        self.assertEqual(manifest["self_pin"], {
            "gateway_ref": "a" * 40, "version": "1.2.0",
            "previous_release_tag": "v1.2.0", "previous_release_target_sha": "a" * 40,
        })
        self.assertEqual(json.loads(json.dumps(manifest))["schema_version"], 1)

    def test_rejects_tag_that_does_not_match_version(self) -> None:
        with self.assertRaisesRegex(ManifestValidationError, "tag must exactly match"):
            build_manifest(**{**self.args, "tag": "v1.2.1"})

    def test_rejects_non_full_target_sha(self) -> None:
        with self.assertRaisesRegex(ManifestValidationError, "full lowercase commit SHA"):
            build_manifest(**{**self.args, "target_sha": "abc123"})

    def test_rejects_non_positive_workflow_identity(self) -> None:
        with self.assertRaisesRegex(ManifestValidationError, "positive integers"):
            build_manifest(**{**self.args, "workflow_run_id": 0})

    def test_rejects_release_notes_without_exact_changelog_heading(self) -> None:
        self.notes.write_text("# Notes\n\nNo dated version heading.\n", encoding="utf-8")
        with self.assertRaisesRegex(ManifestValidationError, "exact dated changelog heading"):
            build_manifest(**self.args)

    def test_rejects_mismatched_github_tag_context(self) -> None:
        with self.assertRaisesRegex(ManifestValidationError, "GITHUB_REF"):
            build_manifest(**{**self.args, "environ": {"GITHUB_REF": "refs/heads/main"}})

    def test_rejects_mismatched_github_commit_context(self) -> None:
        with self.assertRaisesRegex(ManifestValidationError, "GITHUB_SHA"):
            build_manifest(**{**self.args, "environ": {"GITHUB_SHA": "b" * 40}})


if __name__ == "__main__":
    unittest.main()
