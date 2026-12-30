from __future__ import annotations

import base64
import json
import unittest
from unittest.mock import patch

from gateway.api_contract import (
    BOOTSTRAP_SOURCE_COMMIT,
    BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS,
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
    def test_bootstrap_repository_is_routed_to_gh021_self_adoption(self):
        self.assertTrue(rollout._is_self_adoption_target("mojtaba-arvin/github-repository-bootstrap"))
        self.assertFalse(rollout._is_self_adoption_target("mojtaba-arvin/example-consumer"))
        runner = (rollout.ROOT / "scripts/run_bootstrap_consumer_rollout.py").read_text(encoding="utf-8")
        self.assertIn("if _is_self_adoption_target(repository):", runner)
        self.assertIn("SELF_ADOPTION_REQUIRES_GH021", runner)
        self.assertIn("_self_adoption_provenance_is_current", runner)
        self.assertIn("self_adoption_deferred", runner)

    def test_merged_self_adoption_provenance_is_verified_read_only(self):
        source_commit = "a" * 40
        candidate_commit = "b" * 40
        manifest = {
            "default_branch": "main",
            "template_provenance": {
                "used": True,
                "status": "SELF_ADOPTED",
                "source_repository": rollout.BOOTSTRAP_SOURCE_REPOSITORY,
                "source_commit": source_commit,
                "source_release_tag": "v1.1.5",
                "candidate_commit": candidate_commit,
                "destination_base_sha": candidate_commit,
            },
        }
        encoded = base64.b64encode(json.dumps(manifest).encode("utf-8")).decode("ascii")
        responses = [
            {"default_branch": "main"},
            {"encoding": "base64", "content": encoded},
            {"status": "ahead", "ahead_by": 1, "behind_by": 0},
            {"status": "ahead", "ahead_by": 2, "behind_by": 0},
        ]
        with patch.object(rollout, "_api_request", side_effect=responses) as api:
            verified = rollout._self_adoption_provenance_is_current(
                rollout.BOOTSTRAP_SOURCE_REPOSITORY, "read-token", source_commit, "v1.1.5"
            )
        self.assertTrue(verified)
        self.assertEqual(api.call_count, 4)
        self.assertTrue(all(call.args[1] == "GET" for call in api.call_args_list))

    def test_merged_self_adoption_provenance_accepts_unprefixed_release_version(self):
        source_commit = "a" * 40
        candidate_commit = "b" * 40
        manifest = {
            "default_branch": "main",
            "template_provenance": {
                "used": True,
                "status": "SELF_ADOPTED",
                "source_repository": rollout.BOOTSTRAP_SOURCE_REPOSITORY,
                "source_commit": source_commit,
                "source_release_tag": "v1.2.3",
                "candidate_commit": candidate_commit,
                "destination_base_sha": candidate_commit,
            },
        }
        encoded = base64.b64encode(json.dumps(manifest).encode("utf-8")).decode("ascii")
        responses = [
            {"default_branch": "main"},
            {"encoding": "base64", "content": encoded},
            {"status": "ahead", "ahead_by": 1, "behind_by": 0},
            {"status": "ahead", "ahead_by": 2, "behind_by": 0},
        ]
        with patch.object(rollout, "_api_request", side_effect=responses) as api:
            verified = rollout._self_adoption_provenance_is_current(
                rollout.BOOTSTRAP_SOURCE_REPOSITORY, "read-token", source_commit, "1.2.3"
            )
        self.assertTrue(verified)
        self.assertEqual(api.call_count, 4)
        self.assertTrue(all(call.args[1] == "GET" for call in api.call_args_list))

    def test_self_adoption_provenance_rejects_malformed_release_version_before_api_reads(self):
        with patch.object(rollout, "_api_request") as api:
            verified = rollout._self_adoption_provenance_is_current(
                rollout.BOOTSTRAP_SOURCE_REPOSITORY, "read-token", "a" * 40, "1.2"
            )
        self.assertFalse(verified)
        api.assert_not_called()

    def test_self_adoption_provenance_fails_closed_for_missing_or_mismatched_evidence(self):
        source_commit = "a" * 40
        candidate_commit = "b" * 40

        def response_for(provenance):
            manifest = {"default_branch": "main"}
            if provenance is not None:
                manifest["template_provenance"] = provenance
            encoded = base64.b64encode(json.dumps(manifest).encode("utf-8")).decode("ascii")
            return [
                {"default_branch": "main"},
                {"encoding": "base64", "content": encoded},
                {"status": "ahead", "ahead_by": 1, "behind_by": 0},
                {"status": "ahead", "ahead_by": 1, "behind_by": 0},
            ]

        valid = {
            "used": True,
            "status": "SELF_ADOPTED",
            "source_repository": rollout.BOOTSTRAP_SOURCE_REPOSITORY,
            "source_commit": source_commit,
            "source_release_tag": "v1.1.5",
            "candidate_commit": candidate_commit,
            "destination_base_sha": candidate_commit,
        }
        cases = [
            None,
            {**valid, "source_commit": "c" * 40},
            {**valid, "source_release_tag": "v1.1.4"},
            {**valid, "status": "PREVIEW_READY"},
            {**valid, "destination_base_sha": "d" * 40},
        ]
        for provenance in cases:
            with self.subTest(provenance=provenance), patch.object(
                rollout, "_api_request", side_effect=response_for(provenance)
            ):
                self.assertFalse(
                    rollout._self_adoption_provenance_is_current(
                        rollout.BOOTSTRAP_SOURCE_REPOSITORY, "read-token", source_commit, "v1.1.5"
                    )
                )

    def test_self_adoption_provenance_requires_candidate_in_default_branch_history(self):
        source_commit = "a" * 40
        candidate_commit = "b" * 40
        manifest = {
            "default_branch": "main",
            "template_provenance": {
                "used": True,
                "status": "SELF_ADOPTED",
                "source_repository": rollout.BOOTSTRAP_SOURCE_REPOSITORY,
                "source_commit": source_commit,
                "source_release_tag": "v1.1.5",
                "candidate_commit": candidate_commit,
                "destination_base_sha": candidate_commit,
            },
        }
        encoded = base64.b64encode(json.dumps(manifest).encode("utf-8")).decode("ascii")
        responses = [
            {"default_branch": "main"},
            {"encoding": "base64", "content": encoded},
            {"status": "ahead", "ahead_by": 1, "behind_by": 0},
            {"status": "diverged", "ahead_by": 2, "behind_by": 1},
        ]
        with patch.object(rollout, "_api_request", side_effect=responses):
            self.assertFalse(
                rollout._self_adoption_provenance_is_current(
                    rollout.BOOTSTRAP_SOURCE_REPOSITORY, "read-token", source_commit, "v1.1.5"
                )
            )

    def test_self_adoption_provenance_api_failure_is_a_defer(self):
        with patch.object(rollout, "_api_request", side_effect=rollout.RolloutError("HTTP 403")):
            self.assertFalse(
                rollout._self_adoption_provenance_is_current(
                    rollout.BOOTSTRAP_SOURCE_REPOSITORY, "read-token", "a" * 40, "v1.1.5"
                )
            )

    def test_initial_rollout_counts_initialize_every_outcome_bucket(self):
        counts = rollout._initial_rollout_counts(3, 2)
        expected_zero_buckets = {
            "policy_opt_out", "policy_restricted", "preview_ready", "updated",
            "no_change", "merged", "auto_merge_enabled", "deferred", "failed",
            "self_adoption_deferred", "branch_cleanup_requested",
            "legacy_updated", "legacy_no_change", "legacy_deferred", "legacy_failed",
            "legacy_preview_ready", "legacy_merged", "legacy_auto_merge_enabled",
            "legacy_pr_ready", "legacy_branch_cleanup_requested", "preview_only",
        }
        self.assertEqual(counts["eligible"], 3)
        self.assertEqual(counts["legacy"], 2)
        self.assertEqual(set(counts) - {"eligible", "legacy"}, expected_zero_buckets)
        self.assertTrue(all(counts[key] == 0 for key in expected_zero_buckets))

    def test_rollout_exception_diagnostics_redact_consumer_urls_and_credentials(self):
        repository = "owner/private-consumer"
        token = "ghs_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        error = RuntimeError(f"HTTP 403 https://api.github.com/repos/{repository}/issues Bearer {token}")
        diagnostic = rollout._rollout_exception_diagnostic(error, repository, "apply")
        self.assertIn("apply:RuntimeError", diagnostic)
        self.assertIn("HTTP 403", diagnostic)
        self.assertNotIn(repository, diagnostic)
        self.assertNotIn(token, diagnostic)
        self.assertNotIn("api.github.com", diagnostic)
        self.assertLessEqual(len(diagnostic), 220)

    def test_apply_result_diagnostics_preserve_error_codes_and_redact_target_details(self):
        repository = "owner/private-consumer"
        result = {
            "status": "error",
            "data": {
                "error_code": "TARGET_TOKEN_PERMISSION_MISMATCH",
                "summary": f"write grant failed for {repository}: https://api.github.com/repos/{repository}",
            },
        }
        diagnostic = rollout._rollout_result_diagnostic(result, repository, "apply_result")
        self.assertIn("apply_result:RuntimeError:TARGET_TOKEN_PERMISSION_MISMATCH", diagnostic)
        self.assertNotIn(repository, diagnostic)
        self.assertNotIn("api.github.com", diagnostic)

    def test_gateway_actor_context_requires_exact_request_issue_and_trusted_author(self):
        request_id = "bootstrap-rollout-apply-test-01"
        payload = {
            "schema_version": 1,
            "request_id": request_id,
            "operation": "workflow.dispatch",
            "target": {"repository": "mojtaba-arvin/github-agent-gateway"},
            "params": {
                "workflow": "bootstrap-consumer-rollout.yml",
                "ref": "main",
                "inputs": {
                    "scope_expanded": True,
                    "mode": "apply",
                    "apply_scope_confirmed": True,
                },
                "source_issue_number_input": "source_issue_number",
                "actor_id_input": "actor_id",
                "actor_login_input": "actor_login",
            },
        }
        issue = {
            "number": 123,
            "user": {"id": 6056661, "login": "mojtaba-arvin"},
            "body": "gateway-request:v1\n" + json.dumps(payload),
        }
        with patch.object(rollout, "_api_request", return_value=issue) as api:
            with patch.object(
                rollout.bootstrap_adoption,
                "_actor_commit_identity",
                return_value={"name": "Mojtaba Arvin", "email": "m.arvin@live.com", "login": "mojtaba-arvin"},
            ):
                actor = rollout._verified_gateway_actor_context(
                    "gateway-token", "123", request_id, "6056661", "mojtaba-arvin"
                )
        self.assertEqual(actor, ("6056661", "mojtaba-arvin"))
        api.assert_called_once_with(
            "gateway-token", "GET",
            "/repos/mojtaba-arvin/github-agent-gateway/issues/123",
        )

    def test_gateway_actor_context_accepts_canonical_workflow_path(self):
        request_id = "bootstrap-rollout-apply-test-canonical-path"
        payload = {
            "schema_version": 1,
            "request_id": request_id,
            "operation": "workflow.dispatch",
            "target": {"repository": "mojtaba-arvin/github-agent-gateway"},
            "params": {
                "workflow": ".github/workflows/bootstrap-consumer-rollout.yml",
                "ref": "main",
                "inputs": {
                    "scope_expanded": True,
                    "mode": "apply",
                    "apply_scope_confirmed": True,
                },
                "source_issue_number_input": "source_issue_number",
                "actor_id_input": "actor_id",
                "actor_login_input": "actor_login",
            },
        }
        issue = {
            "number": 124,
            "user": {"id": 6056661, "login": "mojtaba-arvin"},
            "body": "gateway-request:v1\n" + json.dumps(payload),
        }
        with patch.object(rollout, "_api_request", return_value=issue):
            with patch.object(
                rollout.bootstrap_adoption,
                "_actor_commit_identity",
                return_value={"name": "Mojtaba Arvin", "email": "m.arvin@live.com", "login": "mojtaba-arvin"},
            ):
                actor = rollout._verified_gateway_actor_context(
                    "gateway-token", "124", request_id, "6056661", "mojtaba-arvin"
                )
        self.assertEqual(actor, ("6056661", "mojtaba-arvin"))

    def test_gateway_actor_context_rejects_string_scope_confirmation(self):
        request_id = "bootstrap-rollout-apply-test-string-bool"
        payload = {
            "schema_version": 1,
            "request_id": request_id,
            "operation": "workflow.dispatch",
            "target": {"repository": "mojtaba-arvin/github-agent-gateway"},
            "params": {
                "workflow": ".github/workflows/bootstrap-consumer-rollout.yml",
                "ref": "main",
                "inputs": {
                    "scope_expanded": "true",
                    "mode": "apply",
                    "apply_scope_confirmed": "true",
                },
                "source_issue_number_input": "source_issue_number",
                "actor_id_input": "actor_id",
                "actor_login_input": "actor_login",
            },
        }
        issue = {
            "number": 125,
            "user": {"id": 6056661, "login": "mojtaba-arvin"},
            "body": "gateway-request:v1\n" + json.dumps(payload),
        }
        with patch.object(rollout, "_api_request", return_value=issue):
            with self.assertRaisesRegex(
                rollout.RolloutError, "GATEWAY_APPLY_REQUEST_BINDING_MISMATCH"
            ):
                rollout._verified_gateway_actor_context(
                    "gateway-token", "125", request_id, "6056661", "mojtaba-arvin"
                )

    def test_gateway_actor_context_rejects_noncanonical_workflow_path(self):
        request_id = "bootstrap-rollout-apply-test-wrong-workflow"
        payload = {
            "schema_version": 1,
            "request_id": request_id,
            "operation": "workflow.dispatch",
            "target": {"repository": "mojtaba-arvin/github-agent-gateway"},
            "params": {
                "workflow": ".github/workflows/other.yml",
                "ref": "main",
                "inputs": {
                    "scope_expanded": True,
                    "mode": "apply",
                    "apply_scope_confirmed": True,
                },
                "source_issue_number_input": "source_issue_number",
                "actor_id_input": "actor_id",
                "actor_login_input": "actor_login",
            },
        }
        issue = {
            "number": 126,
            "user": {"id": 6056661, "login": "mojtaba-arvin"},
            "body": "gateway-request:v1\n" + json.dumps(payload),
        }
        with patch.object(rollout, "_api_request", return_value=issue):
            with self.assertRaisesRegex(
                rollout.RolloutError, "GATEWAY_APPLY_REQUEST_BINDING_MISMATCH"
            ):
                rollout._verified_gateway_actor_context(
                    "gateway-token", "126", request_id, "6056661", "mojtaba-arvin"
                )

    def test_gateway_actor_context_rejects_mismatched_issue_author_and_manual_inputs(self):
        request_id = "bootstrap-rollout-apply-test-02"
        payload = {
            "request_id": request_id,
            "operation": "workflow.dispatch",
            "target": {"repository": "mojtaba-arvin/github-agent-gateway"},
            "params": {
                "workflow": "bootstrap-consumer-rollout.yml",
                "ref": "main",
                "inputs": {"scope_expanded": True, "mode": "apply", "apply_scope_confirmed": True},
                "source_issue_number_input": "source_issue_number",
                "actor_id_input": "actor_id",
                "actor_login_input": "actor_login",
            },
        }
        issue = {
            "number": 123,
            "user": {"id": 1234, "login": "untrusted-user"},
            "body": "gateway-request:v1\n" + json.dumps(payload),
        }
        with patch.object(rollout, "_api_request", return_value=issue):
            with self.assertRaisesRegex(rollout.RolloutError, "GATEWAY_REQUESTER_AUTHOR_MISMATCH"):
                rollout._verified_gateway_actor_context(
                    "gateway-token", "123", request_id, "6056661", "mojtaba-arvin"
                )

    def test_blocked_preview_diagnostic_extracts_nested_reason_codes_without_paths(self):
        repository = "owner/private-consumer"
        result = {
            "status": "error",
            "data": {
                "adoption_status": "BLOCKED",
                "plan": {
                    "status": "BLOCKED",
                    "conflicts": [
                        {"path": "private/path/one", "reason": "SOURCE_OWNERSHIP_RETIRED"},
                        {"path": "private/path/two", "reason": "SOURCE_OWNERSHIP_RETIRED"},
                    ],
                    "gateway_child_validation": {
                        "errors": ["GATEWAY_CHILD_MANIFEST_MISMATCH"],
                    },
                },
            },
        }
        diagnostic = rollout._rollout_result_diagnostic(result, repository, "preview")
        self.assertIn("BLOCKED", diagnostic)
        self.assertIn("SOURCE_OWNERSHIP_RETIRED=2", diagnostic)
        self.assertIn("GATEWAY_CHILD_MANIFEST_MISMATCH=1", diagnostic)
        self.assertNotIn(repository, diagnostic)
        self.assertNotIn("private/path", diagnostic)


    def test_blocked_preview_diagnostic_preserves_sanitized_context(self):
        repository = "owner/private-consumer"
        result = {
            "status": "error",
            "data": {
                "adoption_status": "BLOCKED",
                "error_category": "COMPATIBILITY",
                "stage": "preview",
                "summary": "owner/private-consumer private/path token=secret",
            },
        }
        diagnostic = rollout._rollout_result_diagnostic(result, repository, "preview")
        self.assertIn("category=COMPATIBILITY", diagnostic)
        self.assertIn("reported_stage=preview", diagnostic)
        self.assertNotIn(repository, diagnostic)
        self.assertNotIn("private/path", diagnostic)
        self.assertNotIn("token=secret", diagnostic)


    def test_record_preview_diagnostic_counts_nested_plan_reasons(self):
        repository = "owner/private-consumer"
        result = {
            "status": "error",
            "data": {
                "adoption_status": "BLOCKED",
                "plan": {
                    "conflicts": [
                        {"path": "private/path/one", "reason": "SOURCE_OWNERSHIP_RETIRED"},
                        {"path": "private/path/two", "reason": "SOURCE_OWNERSHIP_RETIRED"},
                    ],
                    "gateway_child_validation": {
                        "errors": ["GATEWAY_CHILD_MANIFEST_MISMATCH"],
                    },
                },
            },
        }
        diagnostics = {}
        diagnostic = rollout._record_rollout_diagnostic(
            diagnostics, result, repository, "preview"
        )
        self.assertEqual(diagnostics, {diagnostic: 1})
        self.assertIn("SOURCE_OWNERSHIP_RETIRED=2", diagnostic)
        self.assertIn("GATEWAY_CHILD_MANIFEST_MISMATCH=1", diagnostic)
        self.assertNotIn(repository, diagnostic)
        self.assertNotIn("private/path", diagnostic)


    def test_template_source_pin_accepts_exact_primary_commit(self):
        status = rollout._template_source_pin_status(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)
        self.assertEqual(status, {
            "ready": True,
            "source_sha_present": True,
            "primary_match": True,
            "allowlist_match": True,
            "preview_override": False,
        })

    def test_template_source_pin_normalizes_safe_surrounding_whitespace(self):
        status = rollout._template_source_pin_status(
            " \n" + BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT + "\t "
        )
        self.assertTrue(status["ready"])
        self.assertTrue(status["primary_match"])
        self.assertTrue(status["allowlist_match"])

    def test_template_source_pin_rejects_non_primary_or_unapproved_commit(self):
        status = rollout._template_source_pin_status("a" * 40)
        self.assertEqual(status, {
            "ready": False,
            "source_sha_present": True,
            "primary_match": False,
            "allowlist_match": False,
            "preview_override": False,
        })

    def test_template_source_pin_accepts_exact_preview_commit_only_in_preview_mode(self):
        preview_commit = next(iter(BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS))
        preview = rollout._template_source_pin_status(
            preview_commit, mode="preview", preview_source_commit=preview_commit
        )
        self.assertEqual(preview, {
            "ready": True,
            "source_sha_present": True,
            "primary_match": False,
            "allowlist_match": True,
            "preview_override": True,
        })
        apply = rollout._template_source_pin_status(
            preview_commit, mode="apply", preview_source_commit=preview_commit
        )
        self.assertFalse(apply["ready"])
        self.assertFalse(apply["preview_override"])
        mismatched = rollout._template_source_pin_status(
            preview_commit, mode="preview", preview_source_commit="f" * 40
        )
        self.assertFalse(mismatched["ready"])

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

    def test_legacy_preview_uses_the_immutable_initial_adoption_source_and_read_scope(self):
        request = rollout._legacy_request(
            "owner/legacy-consumer", "bootstrap-legacy-123-preview", "preview"
        )
        self.assertEqual(request.params, {
            "contract_version": 1,
            "operation": "preview",
            "source_commit": BOOTSTRAP_SOURCE_COMMIT,
            "profile": "standard-agent",
        })
        self.assertEqual(rollout._target_permissions(request), {
            "metadata": "read", "contents": "read", "issues": "read", "pull_requests": "read",
        })

    def test_legacy_apply_binds_exact_preview_and_uses_registered_write_scopes(self):
        base_sha = "a" * 40
        digest = "b" * 64
        key = rollout._legacy_idempotency_key("owner/legacy-consumer", base_sha, digest)
        request = rollout._legacy_request(
            "owner/legacy-consumer", "bootstrap-legacy-123-apply", "apply",
            {
                "destination_base_sha": base_sha,
                "plan_digest": digest,
                "idempotency_key": key,
            },
        )
        self.assertTrue(key.startswith("bootstrap-adoption-v1:"))
        self.assertEqual(len(key), len("bootstrap-adoption-v1:") + 64)
        self.assertEqual(rollout._target_permissions(request), {
            "metadata": "read", "contents": "write", "workflows": "write",
            "issues": "write", "pull_requests": "write", "checks": "read",
        })

    def test_legacy_apply_result_normalizes_verified_pr_head_and_tracking_issue(self):
        applied = {"status": "ok", "data": {
            "adoption_status": "PULL_REQUEST_CREATED",
            "read_back_verified": True,
            "apply_result": {
                "issue_number": 31,
                "pull_request_number": 32,
                "head_sha": "a" * 40,
            },
        }}
        self.assertEqual(rollout._legacy_lifecycle_payload(applied), {
            "status": "ok",
            "data": {
                "pull_request_number": 32,
                "head_sha": "a" * 40,
                "apply_result": {"issue_number": 31},
            },
        })

    def test_legacy_lifecycle_payload_rejects_partial_or_missing_bindings(self):
        cases = [
            {"status": "partial", "data": {"read_back_verified": False, "apply_result": {}}},
            {"status": "ok", "data": {"read_back_verified": False, "apply_result": {}}},
            {"status": "ok", "data": {
                "read_back_verified": True,
                "apply_result": {"pull_request_number": 32, "head_sha": "a" * 40},
            }},
            {"status": "ok", "data": {
                "read_back_verified": True,
                "apply_result": {"issue_number": 31, "pull_request_number": 32, "head_sha": "bad"},
            }},
        ]
        for applied in cases:
            with self.subTest(applied=applied):
                self.assertIsNone(rollout._legacy_lifecycle_payload(applied))

    def test_reconciler_accepts_exact_legacy_adoption_tracking_marker(self):
        source = "b" * 40
        pull = {
            "number": 12, "state": "open", "merged": False, "draft": False,
            "node_id": "PR_node", "mergeable": True, "mergeable_state": "clean",
            "body": "Closes #31",
            "head": {"sha": "a" * 40, "ref": "chore/issue-31", "repo": {"full_name": "owner/legacy"}},
            "base": {"ref": "main", "repo": {"full_name": "owner/legacy"}},
        }
        issue = {
            "number": 31, "state": "open",
            "body": f"Machine correlation marker: bootstrap-adoption-source:{source}:destination:{'c' * 40}:profile:standard-agent",
        }
        with patch.object(rollout, "_api_request", side_effect=[pull, issue]) as api:
            result = rollout._reconcile_applied_pull_request(
                "owner/legacy",
                {"status": "ok", "data": {
                    "pull_request_number": 12,
                    "head_sha": "a" * 40,
                    "apply_result": {"issue_number": 31},
                }},
                target_token="token",
                source_commit=source,
                update_policy={"enabled": True, "auto_merge": "never"},
            )
        self.assertEqual(result["outcome"], "pull_request_ready")
        self.assertEqual(api.call_count, 2)

    def test_legacy_apply_counts_only_verified_pull_request_readback(self):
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

    def test_legacy_idempotency_key_is_deterministic_and_bound_to_preview(self):
        base_sha, digest = "a" * 40, "b" * 64
        first = rollout._legacy_idempotency_key("owner/legacy-consumer", base_sha, digest)
        self.assertEqual(first, rollout._legacy_idempotency_key("OWNER/LEGACY-CONSUMER", base_sha, digest))
        self.assertNotEqual(first, rollout._legacy_idempotency_key("owner/legacy-consumer", "c" * 40, digest))
        self.assertNotEqual(first, rollout._legacy_idempotency_key("owner/legacy-consumer", base_sha, "d" * 64))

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

    def test_consumer_rollout_restores_scheduled_reconciliation(self):
        workflow = (rollout.ROOT / ".github/workflows/bootstrap-consumer-rollout.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("if: github.event_name == 'schedule' || inputs.scope_expanded == true", workflow)
        self.assertIn("BOOTSTRAP_ROLLOUT_MODE:", workflow)
        self.assertIn("github.event_name == 'schedule' && 'preview'", workflow)
        self.assertIn("BOOTSTRAP_ROLLOUT_APPLY_SCOPE_CONFIRMED", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("scripts/run_bootstrap_consumer_rollout.py", workflow)
        self.assertIn("preview_source_commit:", workflow)
        self.assertIn("BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMIT", workflow)
        self.assertIn("steps.source-pin.outputs.source_commit", workflow)
        self.assertIn("preview_override", workflow)
        runner = (rollout.ROOT / "scripts/run_bootstrap_consumer_rollout.py").read_text(encoding="utf-8")
        self.assertIn('{"repository_ids": [repository_id], "permissions": permissions}', runner)
        self.assertIn("CONSUMER_ROLLOUT_SCOPE_NOT_EXPANDED", runner)
        self.assertIn('if rollout_mode == "preview":', runner)
        self.assertIn('update_policy=consumer.get("update_policy") or LEGACY_DEFAULT_UPDATE_POLICY', runner)
        self.assertIn("Never log repository names", runner)

    def test_preview_only_source_is_allowed_only_for_exact_preview_override(self):
        preview_sha = "7176bfa1abe557fa8dedac64aa273c56201ea761"
        stable_sha = rollout.BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT
        self.assertTrue(
            rollout._template_source_candidate_allowed(
                preview_sha, mode="preview", preview_source_commit=preview_sha
            )
        )
        self.assertFalse(
            rollout._template_source_candidate_allowed(
                preview_sha, mode="preview", preview_source_commit=""
            )
        )
        self.assertFalse(
            rollout._template_source_candidate_allowed(
                preview_sha, mode="apply", preview_source_commit=preview_sha
            )
        )
        self.assertTrue(
            rollout._template_source_candidate_allowed(
                stable_sha, mode="apply", preview_source_commit=""
            )
        )

    def test_preview_source_pin_is_forwarded_to_rollout_runner(self):
        workflow = (rollout.ROOT / ".github/workflows/bootstrap-consumer-rollout.yml").read_text(encoding="utf-8")
        runner_step = workflow.split("id: rollout", 1)[1].split(
            "\n      - name: Upload privacy-safe per-consumer rollout report", 1
        )[0]
        self.assertIn(
            "BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMIT: ${{ inputs.preview_source_commit || '' }}",
            runner_step,
        )
        self.assertIn(
            "BOOTSTRAP_SOURCE_COMMIT: ${{ steps.source-pin.outputs.source_commit || steps.classify.outputs.source_commit }}",
            runner_step,
        )

    def test_report_artifact_readback_uses_exact_artifact_id_with_bounded_retry(self):
        workflow = (rollout.ROOT / ".github/workflows/bootstrap-consumer-rollout.yml").read_text(encoding="utf-8")
        self.assertIn("actions: read", workflow)
        self.assertIn("ARTIFACT_ID: ${{ steps.upload-report.outputs.artifact-id }}", workflow)
        self.assertIn("EXPECTED_REPORT_SHA256", workflow)
        self.assertIn("actions/artifacts/${ARTIFACT_ID}/zip", workflow)
        self.assertIn("for attempt in 1 2 3 4 5 6; do", workflow)
        self.assertIn("sha256sum", workflow)
        self.assertNotIn("actions/download-artifact@", workflow)

    def test_scheduled_rollout_is_preview_and_manual_apply_remains_confirmed(self):
        self.assertEqual(rollout._rollout_execution_mode({
            "GITHUB_EVENT_NAME": "schedule",
        }), "preview")
        with self.assertRaisesRegex(rollout.RolloutError, "CONSUMER_ROLLOUT_SCOPE_NOT_EXPANDED"):
            rollout._rollout_execution_mode({
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "BOOTSTRAP_ROLLOUT_SCOPE_EXPANDED": "false",
            })
        self.assertEqual(rollout._rollout_execution_mode({
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "BOOTSTRAP_ROLLOUT_SCOPE_EXPANDED": "true",
        }), "preview")
        with self.assertRaisesRegex(rollout.RolloutError, "CONSUMER_APPLY_SCOPE_NOT_CONFIRMED"):
            rollout._rollout_execution_mode({
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "BOOTSTRAP_ROLLOUT_SCOPE_EXPANDED": "true",
                "BOOTSTRAP_ROLLOUT_MODE": "apply",
            })
        self.assertEqual(rollout._rollout_execution_mode({
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "BOOTSTRAP_ROLLOUT_SCOPE_EXPANDED": "true",
            "BOOTSTRAP_ROLLOUT_MODE": "apply",
            "BOOTSTRAP_ROLLOUT_APPLY_SCOPE_CONFIRMED": "true",
        }), "apply")
        with self.assertRaisesRegex(rollout.RolloutError, "CONSUMER_ROLLOUT_EVENT_NOT_ALLOWED"):
            rollout._rollout_execution_mode({"GITHUB_EVENT_NAME": "push"})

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


    def test_reconciler_enables_native_auto_merge_only_when_repository_policy_allows_it(self):
        pull = {
            "number": 12, "state": "open", "merged": False, "draft": False,
            "node_id": "PR_node", "mergeable": True, "mergeable_state": "clean",
            "body": "Closes #7",
            "head": {"sha": "a" * 40, "ref": "chore/issue-7", "repo": {"full_name": "owner/consumer"}},
            "base": {"ref": "main", "repo": {"full_name": "owner/consumer"}},
            "labels": [],
        }
        issue = {"number": 7, "state": "open", "body": "Machine correlation marker: x\ntemplate-update-source:" + "b" * 40}
        calls = []
        def api(token, method, path, payload=None):
            calls.append((method, path, payload))
            if path.endswith("/pulls/12"):
                return pull
            if path.endswith("/issues/7") and method == "GET":
                return issue
            if path == "/repos/owner/consumer":
                return {"allow_auto_merge": True, "allow_squash_merge": True}
            if path == "/graphql" and "query(" in payload["query"]:
                return {"data": {"node": {"autoMergeRequest": None}}}
            if path == "/graphql" and "mutation(" in payload["query"]:
                return {"data": {"enablePullRequestAutoMerge": {"pullRequest": {
                    "autoMergeRequest": {"enabledAt": "2026-12-24T00:00:00Z", "mergeMethod": "SQUASH"}
                }}}}
            raise AssertionError((method, path))
        applied = {"status": "ok", "data": {
            "pull_request_number": 12, "head_sha": "a" * 40,
            "apply_result": {"issue_number": 7},
        }}
        with patch.object(rollout, "_api_request", side_effect=api):
            result = rollout._reconcile_applied_pull_request(
                "owner/consumer", applied, target_token="token", source_commit="b" * 40
            )
        self.assertEqual(result["outcome"], "auto_merge_enabled")
        self.assertTrue(any(method == "POST" and path == "/graphql" for method, path, _ in calls))

    def test_reconciler_respects_explicit_auto_merge_opt_out(self):
        pull = {
            "number": 12, "state": "open", "merged": False, "draft": False,
            "node_id": "PR_node", "mergeable": True, "mergeable_state": "clean",
            "body": "Closes #7\nBootstrap-Auto-Merge: disabled",
            "head": {"sha": "a" * 40, "ref": "chore/issue-7", "repo": {"full_name": "owner/consumer"}},
            "base": {"ref": "main", "repo": {"full_name": "owner/consumer"}},
            "labels": [],
        }
        issue = {"number": 7, "state": "open", "body": "Machine correlation marker: x\ntemplate-update-source:" + "b" * 40}
        def api(token, method, path, payload=None):
            if path.endswith("/pulls/12"):
                return pull
            if path.endswith("/issues/7"):
                return issue
            raise AssertionError("policy opt-out must stop before repository policy or GraphQL writes")
        applied = {"status": "ok", "data": {
            "pull_request_number": 12, "head_sha": "a" * 40,
            "apply_result": {"issue_number": 7},
        }}
        with patch.object(rollout, "_api_request", side_effect=api):
            result = rollout._reconcile_applied_pull_request(
                "owner/consumer", applied, target_token="token", source_commit="b" * 40
            )
        self.assertEqual(result["reason"], "AUTO_MERGE_EXPLICITLY_DISABLED")

    def test_reconciler_closes_tracking_issue_only_after_merged_pr_readback(self):
        pull = {
            "number": 12, "state": "closed", "merged": True, "merged_at": "2026-12-24T00:00:00Z",
            "body": "Closes #7",
            "head": {"sha": "a" * 40, "ref": "chore/issue-7", "repo": {"full_name": "owner/consumer"}},
            "base": {"ref": "main", "repo": {"full_name": "owner/consumer"}},
        }
        issue = {"number": 7, "state": "open", "body": "Machine correlation marker: x\ntemplate-update-source:" + "b" * 40}
        calls = []
        def api(token, method, path, payload=None):
            calls.append((method, path, payload))
            if path.endswith("/pulls/12"):
                return pull
            if path.endswith("/issues/7") and method == "GET":
                return {**issue, "state": "closed" if any(x[0] == "PATCH" for x in calls) else "open"}
            if path.endswith("/issues/7") and method == "PATCH":
                self.assertEqual(payload, {"state": "closed", "state_reason": "completed"})
                return {**issue, "state": "closed"}
            raise AssertionError((method, path))
        applied = {"status": "ok", "data": {
            "pull_request_number": 12, "head_sha": "a" * 40,
            "apply_result": {"issue_number": 7},
        }}
        with patch.object(rollout, "_api_request", side_effect=api):
            result = rollout._reconcile_applied_pull_request(
                "owner/consumer", applied, target_token="token", source_commit="b" * 40
            )
        self.assertEqual(result["outcome"], "merged")
        self.assertTrue(result["tracking_issue_closed"])
        self.assertTrue(any(x[0] == "PATCH" for x in calls))



    def test_gateway_branch_cleanup_is_requested_only_after_verified_public_merge(self):
        calls = []
        def api(token, method, path, payload=None):
            calls.append((token, method, path, payload))
            if path.endswith("/git/ref/heads/chore%2Fissue-7"):
                return {"object": {"sha": "a" * 40}}
            if path.endswith("/git/ref/heads/main"):
                return {"object": {"sha": "c" * 40}}
            if path.startswith("/search/issues?"):
                return {"items": []}
            if path.endswith("/repos/mojtaba-arvin/github-agent-gateway/issues") and method == "POST":
                return {"number": 14750}
            raise AssertionError((method, path))
        consumer = {"visibility": "public", "repository": "owner/consumer", "repository_id": 123}
        lifecycle = {
            "outcome": "merged", "tracking_issue_closed": True, "pull_request_number": 12,
            "head_branch": "chore/issue-7", "head_sha": "a" * 40,
            "base_branch": "main", "merge_commit_sha": "b" * 40,
        }
        with patch.object(rollout, "_api_request", side_effect=api):
            result = rollout._request_gateway_branch_cleanup(
                consumer, lifecycle, target_token="target", gateway_token="gateway"
            )
        self.assertEqual(result, "gateway_request_created")
        created = next(call for call in calls if call[1] == "POST")
        request_body = json.loads(created[3]["body"].split("\n", 1)[1])
        self.assertEqual(request_body["operation"], "rest.refs.delete")
        self.assertEqual(request_body["params"]["expected_sha"], "a" * 40)
        self.assertEqual(request_body["params"]["expected_default_branch_sha"], "c" * 40)

    def test_gateway_branch_cleanup_does_not_disclose_private_consumer_identity(self):
        with patch.object(rollout, "_api_request") as api:
            result = rollout._request_gateway_branch_cleanup(
                {"visibility": "private", "repository": "owner/private", "repository_id": 456},
                {"outcome": "merged"},
                target_token="target", gateway_token="gateway",
            )
        self.assertEqual(result, "private_target_cleanup_not_disclosed")
        api.assert_not_called()



if __name__ == "__main__":
    unittest.main()
