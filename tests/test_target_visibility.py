from __future__ import annotations

import io
import json
import unittest
import urllib.error

from gateway.target_visibility import PrivateTargetRejected, check_target_visibility


BODY = """gateway-request:v1
{
  "schema_version": 1,
  "request_id": "visibility-check-0001",
  "operation": "rest.repository.metadata.get",
  "target": {"repository": "octo/public-repo"},
  "params": {}
}
"""


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.payload[:limit]


class TargetVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.policy = {"trusted_actor_ids": [123], "target_visibility_policy": "public-only"}

    def test_public_target_is_allowed(self):
        result = check_target_visibility(BODY, self.policy, 123, opener=lambda *a, **k: Response({"visibility": "public", "private": False}))
        self.assertEqual(result, "public")

    def test_private_target_is_rejected_without_disclosing_name(self):
        def private(*args, **kwargs):
            return Response({"visibility": "private", "private": True})
        with self.assertRaises(PrivateTargetRejected) as caught:
            check_target_visibility(BODY, self.policy, 123, opener=private)
        self.assertNotIn("octo", str(caught.exception))
        self.assertNotIn("public-repo", str(caught.exception))

    def test_missing_or_inaccessible_target_fails_closed(self):
        def missing(*args, **kwargs):
            raise urllib.error.HTTPError("https://api.github.com/", 404, "Not Found", {}, io.BytesIO())
        with self.assertRaises(PrivateTargetRejected):
            check_target_visibility(BODY, self.policy, 123, opener=missing)

    def test_visibility_lookup_failure_fails_closed(self):
        def unavailable(*args, **kwargs):
            raise urllib.error.URLError("unavailable")
        with self.assertRaises(PrivateTargetRejected):
            check_target_visibility(BODY, self.policy, 123, opener=unavailable)

    def test_private_fork_policy_allows_private_targets_without_lookup(self):
        policy = {**self.policy, "target_visibility_policy": "any"}
        result = check_target_visibility(BODY, policy, 123, opener=lambda *a, **k: self.fail("unexpected lookup"))
        self.assertEqual(result, "any")

    def test_untrusted_actor_is_rejected_before_visibility_lookup(self):
        with self.assertRaises(Exception):
            check_target_visibility(BODY, self.policy, 999, opener=lambda *a, **k: self.fail("unexpected lookup"))


if __name__ == "__main__":
    unittest.main()
