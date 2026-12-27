from __future__ import annotations

import io
import json
import unittest
import urllib.error

from gateway.target_visibility import (
    BatchTargetNotInstalled,
    PrivateTargetRejected,
    check_batch_target_visibility,
    check_target_visibility,
)
from gateway.task import TaskError
from gateway.batch_request import build_batch_body


BODY = """gateway-request:v1
{
  "schema_version": 1,
  "request_id": "visibility-check-0001",
  "operation": "rest.repository.metadata.get",
  "target": {"repository": "octo/public-repo"},
  "params": {}
}
"""




BATCH_ID = "gateway-batch-20261227-abcd1234"
BATCH_BODY = build_batch_body({
    "schema_version": 1,
    "batch_id": BATCH_ID,
    "created_at": "2026-12-27T06:00:00Z",
    "subrequests": [{
        "request": {
            "schema_version": 1,
            "request_id": BATCH_ID + "-001",
            "operation": "rest.repository.metadata.get",
            "target": {"repository": "octo/public-repo"},
            "params": {},
        },
        "idempotency_key": BATCH_ID + ":001",
    }],
})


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
        self.policy = {"trusted_actor_ids": [123], "target_visibility_policy": "auto"}

    def sequence(self, *payloads):
        values = iter(payloads)
        return lambda *a, **k: Response(next(values))

    def test_public_gateway_accepts_public_target(self):
        result = check_target_visibility(
            BODY, self.policy, 123, "octo/public-gateway", "token",
            opener=self.sequence({"visibility": "public"}, {"visibility": "public", "private": False}),
        )
        self.assertEqual(result, "public")


    def test_public_gateway_accepts_private_false_without_visibility_enum(self):
        result = check_target_visibility(
            BODY, self.policy, 123, "octo/public-gateway", "token",
            opener=self.sequence({"visibility": "public"}, {"private": False}),
        )
        self.assertEqual(result, "public")

    def test_private_flag_fallback_rejects_private_target(self):
        with self.assertRaises(PrivateTargetRejected):
            check_target_visibility(
                BODY, self.policy, 123, "octo/public-gateway", "token",
                opener=self.sequence({"visibility": "public"}, {"private": True}),
            )

    def test_conflicting_visibility_fields_fail_closed(self):
        with self.assertRaises(PrivateTargetRejected):
            check_target_visibility(
                BODY, self.policy, 123, "octo/public-gateway", "token",
                opener=self.sequence(
                    {"visibility": "public"},
                    {"visibility": "public", "private": True},
                    {"visibility": "public", "private": True},
                ),
            )

    def test_public_target_visibility_is_independent_of_bootstrap_source_pin(self):
        stale_bootstrap_body = """gateway-request:v1
{
  "schema_version": 1,
  "request_id": "stale-bootstrap-source-0001",
  "operation": "bootstrap.adoption",
  "target": {"repository": "octo/public-repo"},
  "params": {
    "contract_version": 1,
    "operation": "preview",
    "source_commit": "eba8a63d30a1f83df760faa2d6304cdc1b6d0102",
    "profile": "standard-agent"
  }
}
"""
        result = check_target_visibility(
            stale_bootstrap_body, self.policy, 123, "octo/public-gateway", "token",
            opener=self.sequence({"visibility": "public"}, {"visibility": "public", "private": False}),
        )
        self.assertEqual(result, "public")

    def test_malformed_request_envelope_is_not_misclassified_as_private_target(self):
        with self.assertRaises(TaskError) as caught:
            check_target_visibility(
                "gateway-request:v1\\n{invalid json", self.policy, 123,
                "octo/public-gateway", "token",
            )
        self.assertNotIsInstance(caught.exception, PrivateTargetRejected)

    def test_invalid_target_locator_is_request_error_not_private_target(self):
        invalid = BODY.replace('"octo/public-repo"', '"octo/public/repo"')
        with self.assertRaises(TaskError) as caught:
            check_target_visibility(invalid, self.policy, 123, "octo/public-gateway", "token")
        self.assertNotIsInstance(caught.exception, PrivateTargetRejected)

    def test_public_gateway_uses_gateway_token_for_target_visibility(self):
        requests = []
        def lookup(request, timeout):
            requests.append(request)
            return Response({"visibility": "public", "private": False})

        result = check_target_visibility(
            BODY, self.policy, 123, "octo/public-gateway", "token", opener=lookup,
        )
        self.assertEqual(result, "public")
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0].get_header("Authorization"), "Bearer token")
        self.assertEqual(requests[1].get_header("Authorization"), "Bearer token")

    def test_public_gateway_retries_anonymous_when_scoped_token_cannot_read_public_target(self):
        requests = []
        def lookup(request, timeout):
            requests.append(request)
            if len(requests) == 1:
                return Response({"visibility": "public"})
            if len(requests) == 2:
                raise urllib.error.HTTPError("https://api.github.com/", 404, "Not Found", {}, io.BytesIO())
            return Response({"visibility": "public", "private": False})

        result = check_target_visibility(
            BODY, self.policy, 123, "octo/public-gateway", "token", opener=lookup,
        )
        self.assertEqual(result, "public")
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[1].get_header("Authorization"), "Bearer token")
        self.assertIsNone(requests[2].get_header("Authorization"))

    def test_public_gateway_falls_back_to_anonymous_visibility_proof_when_token_cannot_read_gateway(self):
        requests = []
        def lookup(request, timeout):
            requests.append(request)
            if len(requests) == 1:
                raise urllib.error.HTTPError("https://api.github.com/", 404, "Not Found", {}, io.BytesIO())
            return Response({"visibility": "public", "private": False})
        result = check_target_visibility(
            BODY, self.policy, 123, "octo/public-gateway", "token", opener=lookup,
        )
        self.assertEqual(result, "public")
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[0].get_header("Authorization"), "Bearer token")
        self.assertIsNone(requests[1].get_header("Authorization"))
        self.assertEqual(requests[2].get_header("Authorization"), "Bearer token")

    def test_public_gateway_can_be_verified_anonymously_when_workflow_token_is_absent(self):
        requests = []
        def lookup(request, timeout):
            requests.append(request)
            return Response({"visibility": "public", "private": False})
        result = check_target_visibility(
            BODY, self.policy, 123, "octo/public-gateway", "", opener=lookup,
        )
        self.assertEqual(result, "public")
        self.assertEqual(len(requests), 2)
        self.assertIsNone(requests[0].get_header("Authorization"))
        self.assertIsNone(requests[1].get_header("Authorization"))

    def test_public_gateway_rejects_private_target(self):
        with self.assertRaises(PrivateTargetRejected):
            check_target_visibility(
                BODY, self.policy, 123, "octo/public-gateway", "token",
                opener=self.sequence({"visibility": "public"}, {"visibility": "private", "private": True}),
            )

    def test_private_gateway_fork_auto_allows_private_target_without_target_lookup(self):
        result = check_target_visibility(
            BODY, self.policy, 123, "octo/private-gateway-fork", "token",
            opener=self.sequence({"visibility": "private"}),
        )
        self.assertEqual(result, "any")

    def test_public_gateway_cannot_override_policy_to_any(self):
        policy = {**self.policy, "target_visibility_policy": "any"}
        with self.assertRaises(TaskError):
            check_target_visibility(
                BODY, policy, 123, "octo/public-gateway", "token",
                opener=self.sequence({"visibility": "public"}),
            )

    def test_private_gateway_can_be_configured_public_only(self):
        policy = {**self.policy, "target_visibility_policy": "public-only"}
        with self.assertRaises(PrivateTargetRejected):
            check_target_visibility(
                BODY, policy, 123, "octo/private-gateway-fork", "token",
                opener=self.sequence({"visibility": "private"}, {"visibility": "private"}),
            )

    def test_missing_or_inaccessible_gateway_or_target_fails_closed(self):
        def missing(*args, **kwargs):
            raise urllib.error.HTTPError("https://api.github.com/", 404, "Not Found", {}, io.BytesIO())
        with self.assertRaises(PrivateTargetRejected):
            check_target_visibility(BODY, self.policy, 123, "octo/public-gateway", "token", opener=missing)


    def test_public_gateway_rejects_target_that_is_private_or_inaccessible(self):
        def target_missing(*args, **kwargs):
            raise urllib.error.HTTPError("https://api.github.com/", 404, "Not Found", {}, io.BytesIO())
        calls = {"count": 0}
        def lookup(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                return Response({"visibility": "public"})
            return target_missing()
        with self.assertRaises(PrivateTargetRejected):
            check_target_visibility(BODY, self.policy, 123, "octo/public-gateway", "token", opener=lookup)

    def test_public_gateway_accepts_public_installed_batch(self):
        result = check_batch_target_visibility(
            BATCH_BODY, self.policy, 123, "octo/public-gateway", "token",
            ["octo/public-repo"],
            opener=self.sequence({"visibility": "public"}, {"visibility": "public", "private": False}),
        )
        self.assertEqual(result.batch_id, BATCH_ID)
        self.assertEqual(len(result.subrequests), 1)

    def test_private_batch_target_is_rejected_before_actor_authorization(self):
        with self.assertRaises(PrivateTargetRejected):
            check_batch_target_visibility(
                BATCH_BODY, self.policy, 999, "octo/public-gateway", "token",
                ["octo/public-repo"],
                opener=self.sequence({"visibility": "public"}, {"visibility": "private", "private": True}),
            )

    def test_public_batch_target_must_be_in_verified_installation(self):
        with self.assertRaises(BatchTargetNotInstalled):
            check_batch_target_visibility(
                BATCH_BODY, self.policy, 123, "octo/public-gateway", "token",
                [],
                opener=self.sequence({"visibility": "public"}, {"visibility": "public", "private": False}),
            )

    def test_batch_v1_rejects_any_visibility_policy(self):
        policy = {**self.policy, "target_visibility_policy": "any"}
        with self.assertRaises(TaskError):
            check_batch_target_visibility(
                BATCH_BODY, policy, 123, "octo/public-gateway", "token",
                ["octo/public-repo"],
                opener=self.sequence({"visibility": "public"}),
            )

    def test_batch_visibility_checks_repeated_target_once(self):
        requests = []
        def lookup(request, timeout):
            requests.append(request)
            return Response({"visibility": "public", "private": False})
        repeated = build_batch_body({
            "schema_version": 1,
            "batch_id": BATCH_ID,
            "created_at": "2026-12-27T06:00:00Z",
            "subrequests": [
                {"request": {
                    "schema_version": 1,
                    "request_id": BATCH_ID + "-001",
                    "operation": "rest.repository.metadata.get",
                    "target": {"repository": "octo/public-repo"},
                    "params": {},
                }, "idempotency_key": BATCH_ID + ":001"},
                {"request": {
                    "schema_version": 1,
                    "request_id": BATCH_ID + "-002",
                    "operation": "rest.repository.metadata.get",
                    "target": {"repository": "octo/public-repo"},
                    "params": {},
                }, "idempotency_key": BATCH_ID + ":002"},
            ],
        })
        result = check_batch_target_visibility(
            repeated, self.policy, 123, "octo/public-gateway", "token",
            ["octo/public-repo"], opener=lookup,
        )
        self.assertEqual(len(result.subrequests), 2)
        self.assertEqual(len(requests), 2)  # Gateway visibility + one unique target lookup.

    def test_untrusted_actor_is_rejected_after_private_target_screening(self):
        with self.assertRaises(TaskError):
            check_target_visibility(
                BODY, self.policy, 999, "octo/public-gateway", "token",
                opener=self.sequence({"visibility": "public"}, {"visibility": "public", "private": False}),
            )


if __name__ == "__main__":
    unittest.main()
