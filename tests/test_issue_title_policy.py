from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_issue_title import validate


class IssueTitleTests(unittest.TestCase):
    def test_valid_conventional_issue_titles(self):
        valid = [
            "feat(protocol): add stable gateway instance locator",
            "fix(inbox): handle missing branch references",
            "enhancement(execution): support pull request branch updates",
            "security(auth): enforce operation-scoped authorization",
            "test(qualification): verify child execution attestation",
            "docs(operations): explain failure recovery",
            "research(execution): evaluate isolated child execution",
            "ci(workflow): validate issue titles",
        ]
        for title in valid:
            with self.subTest(title=title):
                self.assertEqual(validate(title), [])

    def test_reserved_gateway_transport_titles_remain_valid(self):
        valid = [
            "[Gateway Request] workflow.dispatch — owner/repository: run preview",
            "[Gateway Protocol] rest.repository.metadata.get request-20261210-0001",
            "[Gateway Batch] gateway-batch-20261227-abcd1234 — 100 read-only requests",
        ]
        for title in valid:
            with self.subTest(title=title):
                self.assertEqual(validate(title), [])

    def test_invalid_titles(self):
        invalid = [
            "", "Add branch update support", "feature(protocol): add branch updates",
            "feat(Protocol): add branch updates", "feat(protocol): Add branch updates",
            "feat(protocol): updates", "feat(protocol): add branch updates.",
            "feat(protocol): ", "feat(protocol): " + "x" * 100,
            "[Gateway Request] ", "[Gateway Protocol] ", "[Gateway Batch] ",
        ]
        for title in invalid:
            with self.subTest(title=title):
                self.assertTrue(validate(title))

    def test_cli_exit_codes_and_diagnostics(self):
        script = ROOT / "scripts" / "check_issue_title.py"
        valid = subprocess.run(
            [sys.executable, str(script), "--title", "feat(api): add request validation"],
            capture_output=True, text=True, check=False,
        )
        invalid = subprocess.run(
            [sys.executable, str(script), "--title", "WIP"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(valid.returncode, 0)
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("Invalid Issue title", invalid.stderr)
