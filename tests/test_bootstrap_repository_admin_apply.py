from __future__ import annotations

import unittest
from types import SimpleNamespace

from gateway.bootstrap_repository_admin_apply import (
    BRANCH_NAME_PATTERN,
    RULESET_NAME,
    _ruleset_payload,
    execute,
)


REPOSITORY = "mojtaba-arvin/bootstrap-target"
HEAD_SHA = "a" * 40
MERGE_SHA = "b" * 40


class FakeClient:
    def __init__(self, *, permission="admin", gate="success", existing=None):
        self.permission = permission
        self.gate = gate
        self.existing = existing
        self.created = []
        self.readbacks = []
        self.expected = _ruleset_payload()

    def get(self, path):
        if path.endswith("/collaborators/mojtaba-arvin/permission"):
            return {"permission": self.permission, "user": {"login": "mojtaba-arvin", "id": 6056661}}
        if path.endswith("/pulls/42"):
            return {
                "state": "closed", "merged": True, "merge_commit_sha": MERGE_SHA,
                "base": {"ref": "main", "repo": {"full_name": REPOSITORY}},
                "head": {"sha": HEAD_SHA, "repo": {"full_name": REPOSITORY}},
            }
        if path.endswith("/check-runs?per_page=100"):
            return {
                "total_count": 1,
                "check_runs": [{
                    "id": 777, "name": "PR gate", "head_sha": HEAD_SHA,
                    "status": "completed", "conclusion": self.gate,
                }],
            }
        if path.endswith("/rulesets/123"):
            self.readbacks.append(path)
            return self.existing or self.expected
        raise AssertionError(path)

    def paginate(self, path):
        if path.endswith("/rulesets?per_page=100"):
            return [] if self.existing is None else [{"id": 123, "name": RULESET_NAME}]
        raise AssertionError(path)

    def request(self, method, path, payload):
        self.created.append((method, path, payload))
        return {"id": 123}, {}


def request():
    return SimpleNamespace(
        repository=REPOSITORY,
        params={
            "initialization_pr_number": 42,
            "initialization_pr_head_sha": HEAD_SHA,
            "merge_sha": MERGE_SHA,
        },
    )


class BootstrapRepositoryAdminApplyTests(unittest.TestCase):
    def execute(self, client):
        return execute(
            request(), client=client,
            target_info={"full_name": REPOSITORY, "id": 1234, "default_branch": "main"},
            repository_id=1234, actor_id=6056661, actor_login="mojtaba-arvin",
        )

    def test_creates_and_reads_back_exact_all_branches_ruleset(self):
        client = FakeClient()
        result = self.execute(client)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["adoption_status"], "APPLIED_VERIFIED")
        self.assertEqual(len(client.created), 1)
        self.assertEqual(client.created[0][0], "POST")
        payload = client.created[0][2]
        self.assertEqual(payload["conditions"], {"ref_name": {"include": ["~ALL"], "exclude": []}})
        self.assertEqual(payload["bypass_actors"], [])
        self.assertEqual(payload["rules"], _ruleset_payload()["rules"])
        self.assertTrue(result["data"]["readback_verified"])

    def test_existing_exact_ruleset_is_idempotent(self):
        client = FakeClient(existing=_ruleset_payload())
        result = self.execute(client)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["adoption_status"], "ALREADY_CONFIGURED")
        self.assertEqual(client.created, [])

    def test_conflicting_existing_ruleset_fails_closed(self):
        conflicting = _ruleset_payload()
        conflicting["bypass_actors"] = [{"actor_id": 1, "actor_type": "Integration", "bypass_mode": "always"}]
        client = FakeClient(existing=conflicting)
        result = self.execute(client)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["reason"], "EXISTING_RULESET_CONFLICT")
        self.assertEqual(client.created, [])

    def test_requires_exact_head_pr_gate_success(self):
        client = FakeClient(gate="failure")
        result = self.execute(client)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["reason"], "EXACT_HEAD_PR_GATE_NOT_SUCCESSFUL")
        self.assertEqual(client.created, [])

    def test_requires_effective_admin_role(self):
        client = FakeClient(permission="maintain")
        result = self.execute(client)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["reason"], "REQUESTER_IS_NOT_EFFECTIVE_REPOSITORY_ADMIN")
        self.assertEqual(client.created, [])

    def test_pattern_matches_only_canonical_names(self):
        import re
        pattern = re.compile(BRANCH_NAME_PATTERN)
        for valid in ("main", "feat/issue-123", "docs/issue-1005", "fix/issue-7-recovery-1"):
            self.assertRegex(valid, pattern)
        for invalid in ("docs/issue-1005-automatic-rollout", "feat/issue-123-add-login", "work/issue-123-execution"):
            self.assertIsNone(pattern.fullmatch(invalid))


if __name__ == "__main__":
    unittest.main()
