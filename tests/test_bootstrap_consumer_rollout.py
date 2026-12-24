from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from gateway.api_contract import (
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
                    6081322, "private-key", 456, 123, rollout.READ_PERMISSIONS
                )
        self.assertEqual(token, "short-lived-token")
        request = opener.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.full_url, "https://api.github.com/app/installations/456/access_tokens")
        self.assertEqual(json.loads(request.data), {
            "repository_ids": [123],
            "permissions": rollout.READ_PERMISSIONS,
        })

    def test_token_mint_rejects_a_broader_or_different_repository_scope(self):
        response = {
            "token": "short-lived-token",
            "repositories": [
                {"id": 123, "full_name": "owner/consumer"},
                {"id": 124, "full_name": "owner/other"},
            ],
            "permissions": rollout.READ_PERMISSIONS,
        }
        with patch.object(rollout, "_app_jwt", return_value="app-jwt"):
            with patch.object(rollout.urllib.request, "urlopen", return_value=Response(response)):
                with self.assertRaisesRegex(rollout.RolloutError, "TARGET_TOKEN_SCOPE_UNVERIFIABLE"):
                    rollout.mint_target_token(
                        6081322, "private-key", 456, 123, rollout.READ_PERMISSIONS
                    )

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
            {key: value for key, value in rollout.WRITE_PERMISSIONS.items() if key != "metadata"},
            required_permissions_for_request(request),
        )


if __name__ == "__main__":
    unittest.main()
