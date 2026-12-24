from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_branch_name import valid_name
from check_commit_message import validate
import check_pr_commits


class BranchNameTests(unittest.TestCase):
    def test_main_and_every_allowed_type(self):
        self.assertTrue(valid_name("main"))
        self.assertTrue(valid_name("fix/issue-123-recovery-1"))
        for kind in ("feat", "fix", "test", "docs", "refactor", "perf", "ci", "build", "chore", "audit", "quality"):
            with self.subTest(kind=kind):
                self.assertTrue(valid_name(f"{kind}/issue-123"))

    def test_invalid_branch_names(self):
        invalid = [
            "master", "develop", "agent/issue-1-agent-task", "feature/issue-1-new-feature",
            "feat/no-issue-marker", "feat/issue-x-no-number", "feat/issue-01", "feat/issue-0", "Feat/issue-1",
            "feat/issue-1/extra/path", "feat/issue-1-add__tests", "feat/issue-1--double",
            "docs/issue-123-add-policy-tests", "feat/issue-123-extra", "fix/issue-123-recovery-0", "fix/issue-123-recovery-1-extra",
            "feat/issue-1-add-task\n",
        ]
        for branch in invalid:
            with self.subTest(branch=branch):
                self.assertFalse(valid_name(branch))

    def test_cli_exit_codes_and_diagnostics(self):
        script = ROOT / "scripts" / "check_branch_name.py"
        valid = subprocess.run(
            [sys.executable, str(script), "feat/issue-123"],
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
            "docs(agents): align repository guidance with GitHub-native gateway",
            "fix(security): enforce actor authorization in target task workflow",
            "test(workflow): cover pinned Gateway source read qualification",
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



class PullRequestCommitAuditTests(unittest.TestCase):
    def run_audit(self, title, pages):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as event_file:
            json.dump({"pull_request": {"number": 4, "title": title}}, event_file)
            event_path = event_file.name
        environment = {
            "GITHUB_EVENT_PATH": event_path,
            "GITHUB_REPOSITORY": "owner/repository",
            "GITHUB_TOKEN": "test-token",
        }
        try:
            with patch.dict(os.environ, environment), patch("check_pr_commits.api_get", side_effect=pages) as api:
                result = check_pr_commits.main()
                return result, api.call_count
        finally:
            os.unlink(event_path)

    @staticmethod
    def commit(sha, message, parent_count=0):
        return {
            "sha": sha,
            "commit": {"message": message},
            "parents": [{"sha": f"parent-{i}"} for i in range(parent_count)],
        }

    def test_invalid_pr_title_fails(self):
        result, calls = self.run_audit(
            "WIP",
            [[self.commit("head", "feat(api): add route")]],
        )
        self.assertEqual(result, 1)
        self.assertEqual(calls, 1)

    def test_invalid_non_head_commit_fails(self):
        result, calls = self.run_audit(
            "chore(governance): validate pull request commits",
            [[
                self.commit("head", "feat(api): add route"),
                self.commit("older", "updates"),
            ]],
        )
        self.assertEqual(result, 1)
        self.assertEqual(calls, 1)

    def test_pagination_reads_every_page_to_terminal_condition(self):
        first_page = [self.commit(f"sha-{i}", "feat(api): add route") for i in range(100)]
        second_page = [self.commit("sha-100", "fix(api): reject invalid route")]
        result, calls = self.run_audit(
            "chore(governance): validate pull request commits",
            [first_page, second_page],
        )
        self.assertEqual(result, 0)
        self.assertEqual(calls, 2)

    def test_merge_commit_exception_requires_two_parents(self):
        one_parent, _ = self.run_audit(
            "chore(governance): validate pull request commits",
            [[self.commit("merge-one", "Merge branch 'main' into feat/issue-1-work", 1)]],
        )
        two_parents, _ = self.run_audit(
            "chore(governance): validate pull request commits",
            [[self.commit("merge-two", "Merge branch 'main' into feat/issue-1-work", 2)]],
        )
        self.assertEqual(one_parent, 1)
        self.assertEqual(two_parents, 0)

    def test_api_failure_fails_closed(self):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as event_file:
            json.dump({"pull_request": {"number": 4, "title": "chore(governance): validate commits"}}, event_file)
            event_path = event_file.name
        environment = {
            "GITHUB_EVENT_PATH": event_path,
            "GITHUB_REPOSITORY": "owner/repository",
            "GITHUB_TOKEN": "test-token",
        }
        try:
            with patch.dict(os.environ, environment), patch("check_pr_commits.api_get", side_effect=ValueError("bad page")):
                self.assertEqual(check_pr_commits.main(), 2)
        finally:
            os.unlink(event_path)


class GitHookInstallerTests(unittest.TestCase):
    def test_installed_hook_blocks_invalid_and_accepts_valid_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            scripts = root / "scripts"
            scripts.mkdir()
            shutil.copy2(ROOT / "scripts" / "check_commit_message.py", scripts / "check_commit_message.py")
            shutil.copy2(ROOT / "scripts" / "install_git_hooks.py", scripts / "install_git_hooks.py")
            subprocess.run(["git", "-C", str(root), "config", "user.name", "Policy Test"], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "policy-test@example.invalid"], check=True)
            installed = subprocess.run(
                [sys.executable, str(scripts / "install_git_hooks.py")],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)
            hook = root / ".git" / "hooks" / "commit-msg"
            self.assertTrue(hook.exists())
            (root / "fixture.txt").write_text("policy test", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "fixture.txt"], check=True)
            invalid = subprocess.run(
                ["git", "-C", str(root), "commit", "-m", "WIP"],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn("Invalid commit message", invalid.stdout + invalid.stderr)
            valid = subprocess.run(
                ["git", "-C", str(root), "commit", "-m", "feat(test): add policy fixture"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)

if __name__ == "__main__":
    unittest.main()
