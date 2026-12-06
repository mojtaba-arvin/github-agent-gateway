from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_branch_name import valid_name
from check_commit_message import validate


class BranchNameTests(unittest.TestCase):
    def test_main_and_every_allowed_type(self):
        self.assertTrue(valid_name("main"))
        for kind in ("feat", "fix", "test", "docs", "refactor", "perf", "ci", "build", "chore", "audit", "quality"):
            with self.subTest(kind=kind):
                self.assertTrue(valid_name(f"{kind}/issue-123-add-policy-tests"))

    def test_invalid_branch_names(self):
        invalid = [
            "master", "develop", "agent/issue-1-agent-task", "feature/issue-1-new-feature",
            "feat/no-issue-marker", "feat/issue-x-no-number", "feat/issue-1-", "Feat/issue-1-uppercase",
            "feat/issue-1/extra/path", "feat/issue-1-add__tests", "feat/issue-1--double",
            "feat/issue-1-add-task\n",
        ]
        for branch in invalid:
            with self.subTest(branch=branch):
                self.assertFalse(valid_name(branch))

    def test_cli_exit_codes_and_diagnostics(self):
        script = ROOT / "scripts" / "check_branch_name.py"
        valid = subprocess.run(
            [sys.executable, str(script), "feat/issue-123-add-policy-tests"],
            capture_output=True, text=True, check=False,
        )
        invalid = subprocess.run(
            [sys.executable, str(script), "feature/no-issue"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(valid.returncode, 0)
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("Invalid branch name", invalid.stderr)


class CommitMessageTests(unittest.TestCase):
    def test_valid_headers(self):
        valid = [
            "feat(router): add scoped dispatch",
            "fix(auth): reject expired tokens",
            "docs: explain runner setup",
            "test(api): cover permission denial",
            "revert(router): restore legacy dispatch",
            "feat(api)!: remove the legacy endpoint\n\nBREAKING CHANGE: clients must use the v2 endpoint",
        ]
        for message in valid:
            with self.subTest(message=message):
                self.assertEqual(validate(message), [])

    def test_merge_exception_requires_merge_commit_metadata(self):
        message = "Merge branch 'main' into feat/issue-1-work"
        self.assertTrue(validate(message))
        self.assertEqual(validate(message, allow_merge=True), [])

    def test_invalid_headers_and_footers(self):
        invalid = [
            "", "updates", "feat: Add uppercase summary", "feat: add period.",
            "unknown(api): add a feature", "feat(BadScope): add route",
            "feat(api)!: remove route", "feat: work", "feat(api): " + "x" * 101,
            "feat(api): remove route\n\nBREAKING CHANGE:",
        ]
        for message in invalid:
            with self.subTest(message=message):
                self.assertTrue(validate(message))

    def test_cli_exit_codes_and_diagnostics(self):
        script = ROOT / "scripts" / "check_commit_message.py"
        valid = subprocess.run(
            [sys.executable, str(script), "--message", "feat(api): add scoped routing"],
            capture_output=True, text=True, check=False,
        )
        invalid = subprocess.run(
            [sys.executable, str(script), "--message", "WIP"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(valid.returncode, 0)
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("Invalid commit message", invalid.stderr)


if __name__ == "__main__":
    unittest.main()
