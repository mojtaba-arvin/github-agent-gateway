from __future__ import annotations

import unittest

from gateway.owner_standing_authorization import owner_standing_authorization


class OwnerStandingAuthorizationTests(unittest.TestCase):
    def test_exact_owner_and_owned_repository_receive_policy_attestation(self):
        result = owner_standing_authorization(6056661, "mojtaba-arvin", "mojtaba-arvin/example-repo")
        self.assertIsNotNone(result)
        self.assertEqual(result["authorization_type"], "owner_standing_policy")
        self.assertEqual(result["policy_version"], "owner-branch-lifecycle-authorization:v1")
        self.assertEqual(result["owner_id"], 6056661)
        self.assertEqual(result["target_owner_login"], "mojtaba-arvin")
        self.assertTrue(result["non_atomic_sha_preflight_acknowledged"])
        self.assertEqual(len(result["policy_sha256"]), 64)

    def test_non_owner_and_other_owner_targets_fail_closed(self):
        self.assertIsNone(owner_standing_authorization(7, "someone-else", "mojtaba-arvin/example-repo"))
        self.assertIsNone(owner_standing_authorization(6056661, "mojtaba-arvin", "another-owner/example-repo"))
        self.assertIsNone(owner_standing_authorization(6056661, "mojtaba-arvin", "mojtaba-arvin"))


if __name__ == "__main__":
    unittest.main()
