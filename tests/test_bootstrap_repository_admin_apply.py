from __future__ import annotations

import base64
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway import bootstrap_repository_admin_apply as ruleset


REPOSITORY = "example/project"
REPOSITORY_ID = 101
ACTOR_ID = 202
ACTOR_LOGIN = "alice"
HEAD_SHA = "a" * 40


def expected_ruleset():
    return {
        "name": ruleset.BRANCH_RULESET_NAME,
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["~ALL"], "exclude": []}},
        "rules": [{
            "type": "branch_name_pattern",
            "parameters": {
                "name": "Canonical Bootstrap branch names",
                "negate": False,
                "operator": "regex",
                "pattern": ruleset.BRANCH_NAME_PATTERN,
            },
        }],
        "bypass_actors": [],
    }


class FakeClient:
    def __init__(self, *, branch="feat/issue-77", permission="admin", check_status="completed",
                 check_conclusion="success", app_id=ruleset.TRUSTED_PR_GATE_APP_ID,
                 app_slug=ruleset.TRUSTED_PR_GATE_APP_SLUG, existing=None, readback=None,
                 owner_type="Organization", owner_login="example-org"):
        self.branch = branch
        self.permission = permission
        self.check_status = check_status
        self.check_conclusion = check_conclusion
        self.app_id = app_id
        self.app_slug = app_slug
        self.existing = existing or []
        self.readback = readback
        self.owner_type = owner_type
        self.owner_login = owner_login
        self.source_contents = {}
        self.calls = []
        self.mutation_evidence = []
        self.mutation_succeeded = False

    def get(self, path):
        self.calls.append(("GET", path))
        if path == f"/repos/{REPOSITORY}":
            return {
                "id": REPOSITORY_ID,
                "full_name": REPOSITORY,
                "default_branch": "main",
                "owner": {"login": self.owner_login, "type": self.owner_type},
            }
        if path == "/orgs/example-org":
            return {"plan": {"name": "enterprise"}}
        if path == f"/repos/{REPOSITORY}/collaborators/{ACTOR_LOGIN}/permission":
            return {
                "user": {"id": ACTOR_ID, "login": ACTOR_LOGIN},
                "permission": self.permission,
            }
        if path == f"/repos/{REPOSITORY}/pulls/7":
            return {
                "number": 7,
                "state": "open",
                "merged": False,
                "base": {"ref": "main", "repo": {"id": REPOSITORY_ID, "full_name": REPOSITORY}},
                "head": {
                    "ref": self.branch,
                    "sha": HEAD_SHA,
                    "repo": {"id": REPOSITORY_ID, "full_name": REPOSITORY},
                },
            }
        if path == f"/repos/{REPOSITORY}/commits/{HEAD_SHA}/check-runs?per_page=100":
            return {
                "total_count": 1,
                "check_runs": [{
                    "id": 99,
                    "name": "PR gate",
                    "head_sha": HEAD_SHA,
                    "status": self.check_status,
                    "conclusion": self.check_conclusion,
                    "app": {"id": self.app_id, "slug": self.app_slug},
                }],
            }
        if path.startswith(f"/repos/{REPOSITORY}/contents/"):
            relative = path.split("/contents/", 1)[1].split("?ref=", 1)[0]
            if relative not in self.source_contents:
                raise AssertionError(f"unexpected contents path {relative}")
            return {
                "encoding": "base64",
                "content": base64.b64encode(self.source_contents[relative]).decode("ascii"),
                "sha": "b" * 40,
            }
        if path == f"/repos/{REPOSITORY}/rulesets/55":
            return self.readback if self.readback is not None else expected_ruleset() | {"id": 55}
        raise AssertionError(f"unexpected GET {path}")

    def paginate(self, path):
        self.calls.append(("PAGINATE", path))
        return self.existing

    def request(self, method, path, payload):
        self.calls.append((method, path, payload))
        self.mutation_succeeded = True
        self.mutation_evidence.append({"method": method, "path": path, "outcome": "accepted"})
        return {"id": 55}, {}


class BootstrapRepositoryAdminApplyTests(unittest.TestCase):
    def execute(self, client):
        with patch.object(
            ruleset, "load_pinned_branch_policy",
            return_value={
                "source_repository": ruleset.BOOTSTRAP_RULESET_SOURCE_REPOSITORY,
                "source_commit": ruleset.BOOTSTRAP_RULESET_SOURCE_SHA,
                "ruleset_name": ruleset.BRANCH_RULESET_NAME,
                "branch_name_pattern": ruleset.BRANCH_NAME_PATTERN,
            },
        ):
            return ruleset.execute(
                client=client,
                repository=REPOSITORY,
                repository_id=REPOSITORY_ID,
                actor_id=ACTOR_ID,
                actor_login=ACTOR_LOGIN,
                pr_number=7,
                expected_head_sha=HEAD_SHA,
                source_root="/pinned/bootstrap",
            )

    def test_personal_account_selects_post_create_cleanup_not_ruleset(self):
        class OwnerClient:
            def get(self, path):
                raise AssertionError(f"personal owner must not require organization plan lookup: {path}")
        mode = ruleset.branch_name_metadata_supported(
            OwnerClient(), {"owner": {"login": "mojtaba-arvin", "type": "User"}}
        )
        self.assertEqual(mode["mode"], "POST_CREATE_CLEANUP")
        self.assertEqual(mode["reason"], "PERSONAL_ACCOUNT_RULESET_UNSUPPORTED")

    def test_enterprise_organization_selects_ruleset_mode(self):
        class OwnerClient:
            def get(self, path):
                self_path = path
                if self_path == "/orgs/example-org":
                    return {"plan": {"name": "enterprise"}}
                raise AssertionError(f"unexpected GET {path}")
        mode = ruleset.branch_name_metadata_supported(
            OwnerClient(), {"owner": {"login": "example-org", "type": "Organization"}}
        )
        self.assertEqual(mode["mode"], "RULESET")

    def test_non_enterprise_organization_selects_post_create_cleanup(self):
        class OwnerClient:
            def get(self, path):
                if path == "/orgs/example-org":
                    return {"plan": {"name": "team"}}
                raise AssertionError(f"unexpected GET {path}")
        mode = ruleset.branch_name_metadata_supported(
            OwnerClient(), {"owner": {"login": "example-org", "type": "Organization"}}
        )
        self.assertEqual(mode["mode"], "POST_CREATE_CLEANUP")

    def test_exact_head_gate_creates_all_branch_ruleset_and_reads_it_back(self):
        client = FakeClient()
        result = self.execute(client)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["adoption_status"], "APPLIED_VERIFIED")
        self.assertTrue(result["data"]["ruleset_readback_verified"])
        self.assertTrue(result["data"]["writes_performed"])
        writes = [call for call in client.calls if call[0] == "POST"]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][1], f"/repos/{REPOSITORY}/rulesets")
        self.assertEqual(writes[0][2], expected_ruleset())
        self.assertIn(("GET", f"/repos/{REPOSITORY}/rulesets/55"), client.calls)

    def test_existing_exact_ruleset_is_idempotent(self):
        client = FakeClient(existing=[{"id": 55, "name": ruleset.BRANCH_RULESET_NAME}])
        result = self.execute(client)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["adoption_status"], "ALREADY_CONFIGURED")
        self.assertFalse(any(call[0] == "POST" for call in client.calls))

    def test_conflicting_existing_ruleset_fails_closed(self):
        client = FakeClient(
            existing=[{"id": 55, "name": ruleset.BRANCH_RULESET_NAME}],
            readback=expected_ruleset() | {"id": 55, "enforcement": "disabled"},
        )
        result = self.execute(client)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["adoption_status"], "BLOCKED_RULESET_CONFLICT")
        self.assertFalse(any(call[0] == "POST" for call in client.calls))

    def test_pending_exact_head_gate_does_not_write(self):
        client = FakeClient(check_status="in_progress", check_conclusion=None)
        result = self.execute(client)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["data"]["adoption_status"], "INITIALIZATION_PR_GATE_PENDING")
        self.assertTrue(result["data"]["no_writes"])
        self.assertFalse(any(call[0] == "POST" for call in client.calls))

    def test_untrusted_gate_app_is_rejected(self):
        client = FakeClient(app_id=1, app_slug="other-app")
        result = self.execute(client)
        self.assertEqual(result["status"], "error")
        self.assertFalse(any(call[0] == "POST" for call in client.calls))

    def test_noncanonical_initialization_branch_is_rejected(self):
        client = FakeClient(branch="docs/issue-77-automatic-rollout")
        result = self.execute(client)
        self.assertEqual(result["status"], "error")
        self.assertFalse(any(call[0] == "POST" for call in client.calls))

    def test_initiator_must_be_effective_admin(self):
        client = FakeClient(permission="write")
        result = self.execute(client)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["adoption_status"], "BLOCKED_RULESET_NOT_CONFIGURED")
        self.assertFalse(any(call[0] == "POST" for call in client.calls))

    def test_canonical_pattern_accepts_issue_and_recovery_names_without_slugs(self):
        for name in ("docs/issue-77", "fix/issue-77-recovery-1", "main"):
            with self.subTest(name=name):
                self.assertIsNotNone(__import__("re").fullmatch(ruleset.BRANCH_NAME_PATTERN, name))
        for name in ("docs/issue-77-automatic-rollout", "docs/issue-0", "docs/issue-77-recovery-0"):
            with self.subTest(name=name):
                self.assertIsNone(__import__("re").fullmatch(ruleset.BRANCH_NAME_PATTERN, name))

    def test_personal_account_fallback_verifies_exact_post_create_guard_files_without_writes(self):
        client = FakeClient(owner_type="User", owner_login="alice")
        files = {
            ".github/workflows/branch-name-enforcement.yml": b"name: Branch name enforcement\non: create\n",
            "scripts/enforce_branch_name.py": b"def valid_branch_name(name): return name == 'main'\n",
        }
        client.source_contents = files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for relative, content in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            with patch.object(
                ruleset, "load_pinned_branch_policy",
                return_value={
                    "source_repository": ruleset.BOOTSTRAP_RULESET_SOURCE_REPOSITORY,
                    "source_commit": ruleset.BOOTSTRAP_RULESET_SOURCE_SHA,
                    "ruleset_name": ruleset.BRANCH_RULESET_NAME,
                    "branch_name_pattern": ruleset.BRANCH_NAME_PATTERN,
                },
            ):
                result = ruleset.verify_post_create_guard(
                    client,
                    repository=REPOSITORY,
                    repository_id=REPOSITORY_ID,
                    actor_id=ACTOR_ID,
                    actor_login=ACTOR_LOGIN,
                    pr_number=7,
                    expected_head_sha=HEAD_SHA,
                    source_root=root,
                )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["adoption_status"], "POST_CREATE_CLEANUP_VERIFIED")
        self.assertFalse(result["data"]["pre_create_blocking"])
        self.assertTrue(result["data"]["post_create_cleanup_verified"])
        self.assertTrue(result["data"]["no_writes"])
        self.assertEqual(len(result["data"]["verified_files"]), 2)
        self.assertFalse(any(call[0] == "POST" for call in client.calls))

    def test_pinned_source_checkout_and_policy_constants_are_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "scripts/github-repository-bootstrap/bootstrap.sh"
            script.parent.mkdir(parents=True)
            script.write_text(
                "#!/usr/bin/env bash\n"
                "python3 - \"$@\" <<'PY'\n"
                'BRANCH_RULESET_NAME = "canonical-branch-naming"\n'
                f'BRANCH_NAME_PATTERN = {ruleset.BRANCH_NAME_PATTERN!r}\n'
                "PY\n",
                encoding="utf-8",
            )
            completed = [
                subprocess.CompletedProcess([], 0, ruleset.BOOTSTRAP_RULESET_SOURCE_SHA + "\n", ""),
                subprocess.CompletedProcess([], 0, "https://github.com/mojtaba-arvin/github-repository-bootstrap\n", ""),
            ]
            with patch.object(ruleset.subprocess, "run", side_effect=completed):
                policy = ruleset.load_pinned_branch_policy(root)
        self.assertEqual(policy["source_commit"], ruleset.BOOTSTRAP_RULESET_SOURCE_SHA)
        self.assertEqual(policy["branch_name_pattern"], ruleset.BRANCH_NAME_PATTERN)


if __name__ == "__main__":
    unittest.main()
