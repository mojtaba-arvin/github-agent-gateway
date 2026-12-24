from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from gateway.api_contract import (
    BOOTSTRAP_SOURCE_COMMIT,
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
    required_permissions_for_request,
    template_update_idempotency_key,
)
from scripts import run_bootstrap_consumer_rollout as rollout


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.payload[:limit]


class BootstrapConsumerRolloutTests(unittest.TestCase):
    def test_preview_request_is_exactly_bound_to_target_and_immutable_source(self):
        request = rollout._request(
            "owner/consumer",
            "bootstrap-rollout-1.0.3-123-preview",
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            "template_update_preview",
        )
        self.assertEqual(request.operation, "bootstrap.adoption")
        self.assertEqual(request.repository, "owner/consumer")
        self.assertEqual(request.params, {
            "contract_version": 1,
            "operation": "template_update_preview",
            "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
        })

    def test_apply_request_contains_only_the_exact_preview_binding(self):
        binding = {
            "destination_base_sha": "a" * 40,
            "plan_digest": "b" * 64,
            "idempotency_key": template_update_idempotency_key(
                "owner/consumer", BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, "a" * 40, "b" * 64, None
            ),
        }
        request = rollout._request(
            "owner/consumer",
            "bootstrap-rollout-1.0.3-123-apply",
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            "template_update_apply",
            binding,
        )
        self.assertEqual(request.params["destination_base_sha"], binding["destination_base_sha"])
        self.assertEqual(request.params["plan_digest"], binding["plan_digest"])
        self.assertEqual(request.params["idempotency_key"], binding["idempotency_key"])
        self.assertEqual(set(request.params), {
            "contract_version", "operation", "source_commit",
            "destination_base_sha", "plan_digest", "idempotency_key",
        })

    def test_token_mint_is_restricted_to_one_repository_and_exact_permissions(self):
        response = {
            "token": "short-lived-token",
            "repositories": [{"id": 123, "full_name": "owner/consumer"}],
            "permissions": {"metadata": "read", "contents": "read"},
        }
        with patch.object(rollout, "_app_jwt", return_value="app-jwt"):
            with patch.object(rollout.urllib.request, "urlopen", return_value=Response(response)) as opener:
                token = rollout.mint_target_token(
                    6081322, "private-key", 456, 123, rollout.CHILD_READ_PERMISSIONS
                )
        self.assertEqual(token, "short-lived-token")
        request = opener.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.full_url, "https://api.github.com/app/installations/456/access_tokens")
        self.assertEqual(json.loads(request.data), {
            "repository_ids": [123],
            "permissions": rollout.CHILD_READ_PERMISSIONS,
        })

    def test_token_mint_rejects_a_broader_or_different_repository_scope(self):
        response = {
            "token": "short-lived-token",
            "repositories": [
                {"id": 123, "full_name": "owner/consumer"},
                {"id": 124, "full_name": "owner/other"},
            ],
            "permissions": rollout.CHILD_READ_PERMISSIONS,
        }
        with patch.object(rollout, "_app_jwt", return_value="app-jwt"):
            with patch.object(rollout.urllib.request, "urlopen", return_value=Response(response)):
                with self.assertRaisesRegex(rollout.RolloutError, "TARGET_TOKEN_SCOPE_UNVERIFIABLE"):
                    rollout.mint_target_token(
                        6081322, "private-key", 456, 123, rollout.CHILD_READ_PERMISSIONS
                    )

    def test_legacy_preview_uses_the_immutable_initial_adoption_source(self):
        request = rollout._legacy_request(
            "owner/legacy-consumer",
            "bootstrap-legacy-123-preview",
            "preview",
        )
        self.assertEqual(request.params, {
            "contract_version": 1,
            "operation": "preview",
            "source_commit": BOOTSTRAP_SOURCE_COMMIT,
            "profile": "standard-agent",
        })

    def test_legacy_apply_binds_the_exact_preview_and_uses_dynamic_write_permissions(self):
        base_sha = "a" * 40
        digest = "b" * 64
        key = rollout._legacy_idempotency_key("owner/legacy-consumer", base_sha, digest)
        request = rollout._legacy_request(
            "owner/legacy-consumer",
            "bootstrap-legacy-123-apply",
            "apply",
            {
                "destination_base_sha": base_sha,
                "plan_digest": digest,
                "idempotency_key": key,
            },
        )
        self.assertTrue(key.startswith("bootstrap-adoption-v1:"))
        self.assertEqual(len(key), len("bootstrap-adoption-v1:") + 64)
        self.assertEqual(rollout._target_permissions(request), {
            "metadata": "read",
            "contents": "write",
            "workflows": "write",
            "issues": "write",
            "pull_requests": "write",
        })

    def test_legacy_apply_result_requires_verified_readback_and_pr_identity(self):
        created = {"status": "ok", "data": {
            "adoption_status": "PULL_REQUEST_CREATED",
            "read_back_verified": True,
            "apply_result": {"pull_request_number": 18},
        }}
        existing = {"status": "ok", "data": {
            "adoption_status": "EXISTING_PR",
            "read_back_verified": True,
            "apply_result": {"pull_request_number": 18},
        }}
        partial = {"status": "partial", "data": {
            "adoption_status": "PARTIAL",
            "read_back_verified": False,
            "apply_result": {"pull_request_number": 18},
        }}
        self.assertEqual(rollout._legacy_apply_result_disposition(created), "updated")
        self.assertEqual(rollout._legacy_apply_result_disposition(existing), "no_change")
        self.assertEqual(rollout._legacy_apply_result_disposition(partial), "failed")

    def test_legacy_idempotency_key_changes_with_preview_binding(self):
        base = "a" * 40
        digest = "b" * 64
        first = rollout._legacy_idempotency_key("owner/legacy-consumer", base, digest)
        self.assertEqual(first, rollout._legacy_idempotency_key("owner/legacy-consumer", base, digest))
        self.assertNotEqual(first, rollout._legacy_idempotency_key("owner/legacy-consumer", "c" * 40, digest))
        self.assertNotEqual(first, rollout._legacy_idempotency_key("owner/legacy-consumer", base, "d" * 64))

    def test_apply_result_disposition_accepts_created_and_idempotently_reused_prs(self):
        created = {"status": "ok", "data": {
            "adoption_status": "PULL_REQUEST_CREATED",
            "pull_request_number": 12,
            "writes_performed": True,
        }}
        existing = {"status": "ok", "data": {
            "adoption_status": "EXISTING_PR",
            "pull_request_number": 12,
            "no_writes": True,
            "writes_performed": False,
        }}
        replay = {"status": "ok", "data": {
            "adoption_status": "EXISTING_PR_ALREADY_UPDATED",
            "pull_request_number": 12,
            "no_writes": True,
            "writes_performed": False,
        }}
        self.assertEqual(rollout._apply_result_disposition(created), "updated")
        self.assertEqual(rollout._apply_result_disposition(existing), "no_change")
        self.assertEqual(rollout._apply_result_disposition(replay), "no_change")

    def test_apply_result_disposition_fails_closed_for_partial_or_unverified_outcomes(self):
        partial = {"status": "partial", "data": {"adoption_status": "PARTIAL"}}
        unverified = {"status": "ok", "data": {
            "adoption_status": "PULL_REQUEST_CREATED",
            "pull_request_number": 12,
            "writes_performed": False,
        }}
        self.assertEqual(rollout._apply_result_disposition(partial), "failed")
        self.assertEqual(rollout._apply_result_disposition(unverified), "failed")

    def test_scheduled_rollout_is_serial_and_keeps_target_identities_out_of_logs(self):
        workflow = (rollout.ROOT / ".github/workflows/bootstrap-consumer-rollout.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("scripts/run_bootstrap_consumer_rollout.py", workflow)
        self.assertIn("steps.source-pin.outputs.ready == 'true'", workflow)
        self.assertIn("bootstrap-legacy-source", workflow)
        self.assertIn("BOOTSTRAP_LEGACY_SOURCE_ROOT", workflow)
        self.assertIn("BOOTSTRAP_TEMPLATE_SOURCE_READY", workflow)
        self.assertIn("continue-on-error: true", workflow)
        self.assertNotIn("Record safe no-op or blocked classification", workflow)
        self.assertIn("permission-contents: read", workflow)
        self.assertNotIn("permission-contents: write", workflow)
        runner = (rollout.ROOT / "scripts/run_bootstrap_consumer_rollout.py").read_text(encoding="utf-8")
        self.assertIn('{"repository_ids": [repository_id], "permissions": permissions}', runner)
        self.assertIn("Never log repository names", runner)

    def test_write_token_permissions_match_registered_template_update_apply_contract(self):
        request = rollout._request(
            "owner/consumer",
            "bootstrap-rollout-1.0.3-123-apply",
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            "template_update_apply",
            {
                "destination_base_sha": "a" * 40,
                "plan_digest": "b" * 64,
                "idempotency_key": template_update_idempotency_key(
                    "owner/consumer", BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, "a" * 40, "b" * 64, None
                ),
            },
        )
        self.assertEqual(
            rollout._target_permissions(request),
            {"metadata": "read", **required_permissions_for_request(request)},
        )


if __name__ == "__main__":
    unittest.main()
