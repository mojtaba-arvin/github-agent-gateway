from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gateway import api_executor


REPOSITORY = "example/project"
REPOSITORY_ID = 101
ACTOR_ID = 202
ACTOR_LOGIN = "alice"


class FakeClient:
    def __init__(self, permission):
        self.permission = permission
        self.expected_repository_id = None
        self.mutation_succeeded = False
        self.mutation_evidence = []
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        if path == f"/repos/{REPOSITORY}":
            return {"id": REPOSITORY_ID, "full_name": REPOSITORY, "default_branch": "main"}
        if path == f"/repos/{REPOSITORY}/collaborators/{ACTOR_LOGIN}/permission":
            return {
                "user": {"id": ACTOR_ID, "login": ACTOR_LOGIN},
                "permission": self.permission,
            }
        raise AssertionError(f"unexpected GET {path}")


class BootstrapAdoptionAdminPreflightTests(unittest.TestCase):
    def request(self):
        return SimpleNamespace(
            operation="bootstrap.adoption",
            repository=REPOSITORY,
            params={"operation": "apply"},
        )

    def test_non_admin_is_rejected_before_bootstrap_adoption_writes(self):
        client = FakeClient("write")
        with patch.object(api_executor.bootstrap_adoption, "execute") as adoption:
            result = api_executor.execute(
                self.request(),
                "target-token",
                client=client,
                actor_id=ACTOR_ID,
                actor_login=ACTOR_LOGIN,
            )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["adoption_status"], "BLOCKED_REQUESTER_NOT_ADMIN")
        self.assertTrue(result["data"]["no_writes"])
        adoption.assert_not_called()

    def test_exact_admin_identity_allows_bootstrap_adoption_to_continue(self):
        client = FakeClient("admin")
        expected = {"status": "ok", "adoption_status": "PULL_REQUEST_CREATED"}
        with patch.object(api_executor.bootstrap_adoption, "execute", return_value=expected) as adoption:
            result = api_executor.execute(
                self.request(),
                "target-token",
                client=client,
                actor_id=ACTOR_ID,
                actor_login=ACTOR_LOGIN,
            )
        self.assertEqual(result, expected)
        adoption.assert_called_once()
        self.assertEqual(client.expected_repository_id, REPOSITORY_ID)


if __name__ == "__main__":
    unittest.main()
