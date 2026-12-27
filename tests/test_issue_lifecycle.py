from __future__ import annotations

import unittest
from pathlib import Path

from gateway.issue_lifecycle import close_reason_for_failure, close_reason_for_result


class IssueLifecyclePolicyTests(unittest.TestCase):
    def test_unconfirmed_mutation_failure_is_published_for_queue_finalization_without_open_task(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn('result_status = "RESULT_UNCONFIRMED" if result_unconfirmed else "failed"', workflow)
        self.assertNotIn('gateway-reconciliation-required', workflow)
        self.assertIn('"retry_authorized":False', workflow)
        self.assertIn('gateway-failure-unconfirmed.flag', workflow)
        self.assertIn('has_unconfirmed_mutation_evidence', workflow)
        self.assertIn('steps.publish-failure.outcome == \'success\'', workflow)

    def test_failed_execution_with_accepted_or_ambiguous_mutation_is_unconfirmed(self):
        from gateway.issue_lifecycle import has_unconfirmed_mutation_evidence
        for outcome in ("in_flight", "accepted", "accepted_unreadable",
                        "unconfirmed_graphql_errors", "unconfirmed_transport_error",
                        "unconfirmed_upstream_error"):
            with self.subTest(outcome=outcome):
                self.assertTrue(has_unconfirmed_mutation_evidence([{"outcome": outcome}]))
        self.assertTrue(has_unconfirmed_mutation_evidence([{"accepted": True, "outcome": "accepted"}]))

    def test_rejected_mutation_and_empty_evidence_are_not_unconfirmed(self):
        from gateway.issue_lifecycle import has_unconfirmed_mutation_evidence
        self.assertFalse(has_unconfirmed_mutation_evidence([]))
        self.assertFalse(has_unconfirmed_mutation_evidence([{"outcome": "rejected", "accepted": False}]))
        self.assertFalse(has_unconfirmed_mutation_evidence(None))

    def test_published_request_validation_rejection_closes_as_not_planned(self):
        from gateway.issue_lifecycle import close_reason_for_validation_rejection
        self.assertEqual(
            close_reason_for_validation_rejection("request_validation", "INVALID_REQUEST_CONTRACT"),
            "not_planned",
        )

    def test_unstructured_or_non_validation_rejections_do_not_close(self):
        from gateway.issue_lifecycle import close_reason_for_validation_rejection
        self.assertIsNone(close_reason_for_validation_rejection("request_validation", ""))
        self.assertIsNone(close_reason_for_validation_rejection("executor", "VALIDATION_FAILED"))
        self.assertIsNone(close_reason_for_validation_rejection("request_validation", None))

    def test_validation_rejection_finalizer_is_bound_to_successful_publication(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("id: publish-rejection", workflow)
        self.assertIn("steps.publish-rejection.outcome == 'success'", workflow)
        self.assertIn("close_reason_for_validation_rejection", workflow)

    def test_result_unconfirmed_is_not_closed_before_queue_result_reconciliation(self):
        # The Apply workflow publishes the result; the durable queue processor
        # closes the receipt after matching and recording that exact result.
        self.assertIsNone(close_reason_for_result("result_unconfirmed"))

    def test_published_result_unconfirmed_is_quarantined_for_read_only_reconciliation(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn('status not in {"error", "result_unconfirmed"}', workflow)
        self.assertIn('"status":"RESULT_UNCONFIRMED"', workflow)
        self.assertIn('"retry_authorized":False', workflow)
        self.assertIn('gateway-inbox:v1', workflow)
        self.assertNotIn('gateway-reconciliation-required', workflow)
        self.assertNotIn('assignees[]', workflow)
        self.assertIn('gateway-request', workflow)

    def test_exact_already_dispatched_workflow_result_closes_as_completed(self):
        # The executor emits this only after uniquely matching the prior target run.
        self.assertEqual(close_reason_for_result("already_dispatched"), "completed")

    def test_unmatched_workflow_dispatch_does_not_close(self):
        self.assertIsNone(close_reason_for_result("dispatched_unmatched"))

    def test_only_success_closes_as_completed(self):
        self.assertEqual(close_reason_for_result("ok"), "completed")
        self.assertEqual(close_reason_for_result("success"), "completed")

    def test_template_update_pr_creation_completes_gateway_request_without_waiting_for_consumer_merge(self):
        result = {
            "operation": "bootstrap.adoption",
            "data": {
                "template_update_mode": "apply",
                "adoption_status": "PULL_REQUEST_CREATED",
                "pull_request_number": 42,
            },
        }
        self.assertEqual(close_reason_for_result("ok", result), "completed")
        self.assertEqual(close_reason_for_result("ok"), "completed")
        noop = {"operation": "bootstrap.adoption", "data": {
            "template_update_mode": "apply", "adoption_status": "NOOP"
        }}
        self.assertEqual(close_reason_for_result("ok", noop), "completed")


    def test_unimplemented_rest_and_workflow_verifier_proofs_cannot_close(self):
        proof = {
            "verified": True,
            "no_reachable_change": True,
            "automatic_replay_allowed": False,
            "reachable_mutations": 0,
            "readback_count": 1,
            "target_state_sha256": "a" * 40,
            "evidence_sha256": "b" * 64,
        }
        for capability_id, operation, verifier_id in (
            ("GH-004", "rest.request", "rest-git-objects-unreachable-v1"),
            ("GH-004", "workflow.dispatch", "gateway-pre-dispatch-claim-v1"),
        ):
            with self.subTest(operation=operation):
                result = {
                    "capability_id": capability_id,
                    "operation": operation,
                    "data": {"reconciliation": {**proof, "verifier_id": verifier_id}},
                }
                self.assertIsNone(close_reason_for_result("error", result))

    def test_registered_no_reachable_verifier_is_capability_scoped(self):
        from gateway.reconciliation import is_verified_no_reachable_change

        data = {"reconciliation": {
            "verifier_id": "gh021-blob-only-v1",
            "verified": True,
            "no_reachable_change": True,
            "automatic_replay_allowed": False,
            "reachable_mutations": 0,
            "readback_count": 1,
            "target_state_sha256": "a" * 40,
            "evidence_sha256": "b" * 64,
        }}
        self.assertTrue(is_verified_no_reachable_change("GH-021", "bootstrap.adoption", data))
        self.assertFalse(is_verified_no_reachable_change("GH-004", "bootstrap.adoption", data))
        self.assertFalse(is_verified_no_reachable_change("GH-021", "rest.request", data))

    def test_verified_blob_only_bootstrap_failure_closes_without_reconciliation(self):
        result = {
            "capability_id": "GH-021",
            "operation": "bootstrap.adoption",
            "data": {
                "adoption_status": "FAILED_NO_REACHABLE_CHANGE",
                "reconciliation_required": False,
                "writes_performed": True,
                "reachable_writes_performed": False,
                "reconciliation": {
                    "verified": True,
                    "no_reachable_change": True,
                    "automatic_replay_allowed": False,
                },
            },
        }
        self.assertEqual(close_reason_for_result("error", result), "not_planned")

    def test_unverified_or_replayable_blob_only_failure_remains_open(self):
        result = {
            "operation": "bootstrap.adoption",
            "data": {
                "adoption_status": "FAILED_NO_REACHABLE_CHANGE",
                "reconciliation_required": False,
                "writes_performed": True,
                "reachable_writes_performed": False,
                "reconciliation": {
                    "verified": False,
                    "no_reachable_change": True,
                    "automatic_replay_allowed": False,
                },
            },
        }
        self.assertIsNone(close_reason_for_result("error", result))
        result["data"]["reconciliation"]["verified"] = True
        result["data"]["reconciliation"]["automatic_replay_allowed"] = True
        self.assertIsNone(close_reason_for_result("error", result))


    def test_stale_head_is_terminal_no_write_attempt_not_planned(self):
        result = {"status": "error", "operation": "rest.pull_requests.update_branch",
                  "data": {"expected_head_sha": "a" * 40, "actual_head_sha": "b" * 40,
                           "errors": [{"code": "STALE_HEAD", "message": "refresh preflight"}]}}
        self.assertEqual(close_reason_for_result("error", result), "not_planned")

    def test_all_stale_precondition_codes_are_terminal_no_write_attempts(self):
        for code in ("STALE_HEAD", "STALE_BRANCH_SHA", "STALE_DEFAULT_BRANCH_SHA"):
            with self.subTest(code=code):
                result = {"data": {"errors": [{"code": code}]}}
                self.assertEqual(close_reason_for_result("error", result), "not_planned")

    def test_gh029_graphql_rejection_with_exact_no_change_readback_is_terminal(self):
        result = {
            "capability_id": "GH-029",
            "operation": "rest.pull_requests.auto_merge.enable",
            "repository": "example-org/example-repo",
            "data": {
                "pull_number": 7,
                "expected_head_sha": "a" * 40,
                "merge_method": "squash",
                "verified_no_change": True,
                "readback": {
                    "repository": "example-org/example-repo",
                    "pull_number": 7,
                    "state": "open",
                    "merged": False,
                    "draft": False,
                    "head_sha": "a" * 40,
                    "auto_merge": None,
                },
                "errors": [{
                    "code": "GRAPHQL_MUTATION_REJECTED",
                    "details": {
                        "graphql_errors": [{
                            "message": "Pull request is in unstable status",
                            "path": ["enablePullRequestAutoMerge"],
                        }],
                    },
                }],
            },
        }
        self.assertEqual(close_reason_for_result("error", result), "not_planned")

        unsafe_variants = [
            {"readback": {**result["data"]["readback"], "auto_merge": {"merge_method": "squash"}}},
            {"readback": {**result["data"]["readback"], "head_sha": "b" * 40}},
            {"readback": {**result["data"]["readback"], "repository": "other/repo"}},
            {"readback": {**result["data"]["readback"], "state": "closed"}},
            {"readback": {**result["data"]["readback"], "draft": True}},
            {"errors": [{
                "code": "GRAPHQL_MUTATION_REJECTED",
                "details": {"graphql_errors": [{"message": "other", "path": ["otherMutation"]}]},
            }]},
        ]
        for override in unsafe_variants:
            candidate = {**result, "data": {**result["data"], **override}}
            with self.subTest(override=override):
                self.assertIsNone(close_reason_for_result("error", candidate))

        without_attestation = {**result, "data": {**result["data"], "verified_no_change": False}}
        self.assertIsNone(close_reason_for_result("error", without_attestation))

    def test_unknown_error_remains_open(self):
        result = {"data": {"errors": [{"code": "UPSTREAM_ERROR"}]}}
        self.assertIsNone(close_reason_for_result("error", result))

    def test_verified_unconfirmed_duplicate_wrapper_is_terminal_not_planned(self):
        result = {'operation': 'workflow.dispatch',
                  'error_category': 'DUPLICATE_IDEMPOTENCY_KEY',
                  'executor_outcome': 'skipped', 'stage': 'atomic_claim',
                  'retryable': False}
        self.assertEqual(close_reason_for_result('RESULT_UNCONFIRMED', result), 'not_planned')

    def test_generic_unconfirmed_wrapper_remains_open(self):
        result = {'operation': 'workflow.dispatch', 'error_category': 'RESULT_UNCONFIRMED',
                  'executor_outcome': 'skipped', 'stage': 'atomic_claim', 'retryable': False}
        self.assertIsNone(close_reason_for_result('RESULT_UNCONFIRMED', result))

    def test_unconfirmed_duplicate_with_target_run_remains_open(self):
        result = {'operation': 'workflow.dispatch', 'error_category': 'DUPLICATE_IDEMPOTENCY_KEY',
                  'executor_outcome': 'skipped', 'stage': 'atomic_claim', 'retryable': False,
                  'target_workflow_run': 'https://github.com/o/r/actions/runs/99'}
        self.assertIsNone(close_reason_for_result('RESULT_UNCONFIRMED', result))
    def test_duplicate_workflow_dispatch_idempotency_is_terminal_before_dispatch(self):
        result = {
            'operation': 'workflow.dispatch',
            'data': {'errors': [{'code': 'DUPLICATE_IDEMPOTENCY_KEY'}]},
        }
        self.assertEqual(close_reason_for_result('error', result), 'not_planned')

    def test_duplicate_idempotency_for_other_operations_remains_open(self):
        result = {'operation': 'rest.releases.publish_from_workflow',
                  'data': {'errors': [{'code': 'DUPLICATE_IDEMPOTENCY_KEY'}]}}
        self.assertIsNone(close_reason_for_result('error', result))

    def test_duplicate_dispatch_with_accepted_target_run_remains_open(self):
        result = {'operation': 'workflow.dispatch', 'workflow_run_id': '123',
                  'data': {'errors': [{'code': 'DUPLICATE_IDEMPOTENCY_KEY'}]}}
        self.assertIsNone(close_reason_for_result('error', result))
    def test_commit_identity_policy_rejections_are_terminal_no_write_outcomes(self):
        for code in ("COMMIT_IDENTITY_POLICY_REJECTED", "BOOTSTRAP_REQUIRES_TRUSTED_BASE_SUPPORT"):
            with self.subTest(code=code):
                result = {
                    "status": "error",
                    "operation": "rest.pull_requests.update_branch",
                    "data": {"errors": [{"code": code, "message": "policy rejected before mutation"}]},
                }
                self.assertEqual(close_reason_for_result("error", result), "not_planned")

    def test_mixed_policy_and_unknown_errors_remain_terminal_only_for_known_no_write_code(self):
        result = {"data": {"errors": [
            {"code": "COMMIT_IDENTITY_POLICY_REJECTED"},
            {"code": "UPSTREAM_ERROR"},
        ]}}
        self.assertEqual(close_reason_for_result("error", result), "not_planned")

    def test_explicit_cancellation_is_not_planned(self):
        self.assertEqual(close_reason_for_result("cancelled"), "not_planned")

    def test_deterministic_rejection_and_duplicate_are_not_planned(self):
        for status in ("rejected", "duplicate"):
            with self.subTest(status=status):
                self.assertEqual(close_reason_for_result(status), "not_planned")

    def test_deterministic_non_retryable_failures_close_as_not_planned(self):
        for category in ("EXECUTOR_REJECTED", "VALIDATION_FAILED", "NOT_FOUND",
                         "FORBIDDEN", "UNAUTHENTICATED", "CONFLICT"):
            with self.subTest(category=category):
                self.assertEqual(close_reason_for_failure(category, "false"), "not_planned")

    def test_stale_default_branch_executor_rejection_is_not_successful_completion(self):
        self.assertEqual(close_reason_for_failure("EXECUTOR_REJECTED", False), "not_planned")

    def test_duplicate_atomic_claim_failures_close_as_not_planned(self):
        for category in ("DUPLICATE_IDEMPOTENCY_KEY", "DUPLICATE_REQUEST_ID"):
            with self.subTest(category=category):
                self.assertEqual(close_reason_for_failure(category, "false"), "not_planned")

    def test_retryable_ambiguous_and_unclassified_failures_remain_open(self):
        for category in ("RATE_LIMITED", "EXECUTOR_OUTCOME_AMBIGUOUS",
                         "POST_EXECUTION_FAILURE", "EXECUTOR_FAILURE_UNCLASSIFIED",
                         "UPSTREAM_ERROR", "CLAIM_ADMISSION_FAILURE", None):
            with self.subTest(category=category):
                self.assertIsNone(close_reason_for_failure(category, "false"))
        self.assertIsNone(close_reason_for_failure("EXECUTOR_REJECTED", "true"))

    def test_terminal_gh021_blocked_preview_closes_only_the_request_tracker(self):
        result = {
            "capability_id": "GH-021",
            "operation": "bootstrap.adoption",
            "status": "error",
            "data": {
                "template_update_mode": "preview",
                "adoption_status": "BLOCKED",
                "no_writes": True,
                "writes_performed": False,
            },
        }
        self.assertEqual(close_reason_for_result("error", result), "completed")

    def test_terminal_self_adoption_preview_blocked_with_no_writes_closes_only_preview_request(self):
        result = {
            "capability_id": "GH-021",
            "operation": "bootstrap.self_adoption",
            "status": "error",
            "data": {
                "result": {
                    "status": "BLOCKED",
                    "no_writes": True,
                    "writes_performed": False,
                    "operations": [],
                    "changed_paths": [],
                },
            },
            "mutation_evidence": [],
        }
        self.assertEqual(close_reason_for_result("error", result), "completed")

        unsafe_variants = (
            {"data": {**result["data"], "result": {**result["data"]["result"], "no_writes": False}}},
            {"data": {**result["data"], "result": {**result["data"]["result"], "writes_performed": True}}},
            {"data": {**result["data"], "result": {**result["data"]["result"], "operations": [{"kind": "write"}]}}},
            {"data": {**result["data"], "result": {**result["data"]["result"], "changed_paths": ["README.md"]}}},
            {"mutation_evidence": [{"accepted": True}]},
            {"data": {**result["data"], "result": {**result["data"]["result"], "status": "PREVIEW_FAILED", "retryable": True}}},
            {"operation": "bootstrap.adoption"},
            {"capability_id": "GH-020"},
        )
        for mutation in unsafe_variants:
            with self.subTest(mutation=mutation):
                self.assertIsNone(close_reason_for_result("error", {**result, **mutation}))

    def test_stale_destination_apply_with_verified_no_write_is_terminal_not_planned(self):
        result = {
            "capability_id": "GH-021",
            "operation": "bootstrap.adoption",
            "status": "error",
            "data": {"adoption_status": "STALE_DESTINATION", "no_writes": True, "writes_performed": False},
        }
        self.assertEqual(close_reason_for_result("error", result), "not_planned")
        unsafe = {**result, "data": {**result["data"], "writes_performed": True}}
        self.assertIsNone(close_reason_for_result("error", unsafe))

    def test_non_retryable_gh021_preview_exception_with_no_writes_is_terminal(self):
        result = {
            "capability_id": "GH-021",
            "operation": "bootstrap.adoption",
            "status": "error",
            "data": {
                "template_update_mode": "preview",
                "adoption_status": "TEMPLATE_UPDATE_PREVIEW_FAILED",
                "retryable": False,
                "no_writes": True,
                "writes_performed": False,
            },
        }
        self.assertEqual(close_reason_for_result("error", result), "completed")
        self.assertIsNone(close_reason_for_result("failed", result))
        contradictory = {**result, "data": {**result["data"], "no_writes": False}}
        self.assertIsNone(close_reason_for_result("error", contradictory))
        unrelated = {**result, "operation": "rest.refs.delete"}
        self.assertIsNone(close_reason_for_result("error", unrelated))
        contradictory_write = {**result, "data": {**result["data"], "writes_performed": True}}
        self.assertIsNone(close_reason_for_result("error", contradictory_write))
        self.assertIsNone(close_reason_for_result("error", None))

    def test_non_retryable_initial_adoption_preview_exception_with_no_writes_is_terminal(self):
        result = {
            "capability_id": "GH-021",
            "operation": "bootstrap.adoption",
            "status": "error",
            "data": {
                "adoption_status": "PREVIEW_FAILED",
                "stage": "bootstrap_preview",
                "retryable": False,
                "no_writes": True,
                "writes_performed": False,
            },
        }
        self.assertEqual(close_reason_for_result("error", result), "completed")
        for mutation in (
            {"data": {**result["data"], "retryable": True}},
            {"data": {**result["data"], "no_writes": False}},
            {"data": {**result["data"], "writes_performed": True}},
            {"data": {**result["data"], "stage": "bootstrap_apply"}},
            {"operation": "rest.refs.delete"},
        ):
            with self.subTest(mutation=mutation):
                self.assertIsNone(close_reason_for_result("error", {**result, **mutation}))

    def test_gh021_preview_errors_without_proven_no_write_remain_open(self):
        base = {
            "capability_id": "GH-021",
            "operation": "bootstrap.adoption",
            "status": "error",
            "data": {
                "template_update_mode": "preview",
                "adoption_status": "BLOCKED",
                "no_writes": True,
                "writes_performed": False,
            },
        }
        mutations = [
            {"data": {**base["data"], "no_writes": False}},
            {"data": {**base["data"], "writes_performed": True}},
            {"data": {**base["data"], "template_update_mode": "apply"}},
            {"data": {**base["data"], "adoption_status": "APPLIED"}},
            {"capability_id": "GH-020", "operation": "bootstrap.adoption", "data": base["data"]},
            {"capability_id": "GH-021", "operation": "rest.refs.delete", "data": base["data"]},
        ]
        for mutation in mutations:
            candidate = {**base, **mutation}
            with self.subTest(candidate=candidate):
                self.assertIsNone(close_reason_for_result("error", candidate))

    def test_retryable_preview_exception_remains_open(self):
        result = {
            "capability_id": "GH-021",
            "operation": "bootstrap.adoption",
            "status": "error",
            "data": {
                "template_update_mode": "preview",
                "adoption_status": "TEMPLATE_UPDATE_PREVIEW_FAILED",
                "retryable": True,
                "no_writes": True,
                "writes_performed": False,
            },
        }
        self.assertIsNone(close_reason_for_result("error", result))

    def test_confirmed_dispatch_closes_gateway_request_without_claiming_target_success(self):
        self.assertEqual(close_reason_for_result("dispatched"), "completed")

    def test_execution_failures_and_unmatched_dispatches_remain_open(self):
        for status in ("error", "failed", "partial",
                       "dispatched_unmatched", "queued", "running", None, 7, {}):
            with self.subTest(status=status):
                self.assertIsNone(close_reason_for_result(status))

    def test_non_retryable_pre_execution_failure_closes_as_not_planned(self):
        self.assertEqual(close_reason_for_failure("PRE_EXECUTION_FAILURE", "false"), "not_planned")
        self.assertIsNone(close_reason_for_failure("PRE_EXECUTION_FAILURE", "true"))

    def test_workflow_delegates_failure_closure_to_shared_policy_after_publication(self):
        workflow = Path(".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        failure_step = workflow.split(
            "      - name: Close the source Issue after a deterministic terminal failure", 1
        )[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertIn("steps.publish-failure.outcome == 'success'", failure_step)
        self.assertIn("steps.execute.outcome == 'failure'", failure_step)
        self.assertIn("steps.atomic-claim.outcome == 'failure'", failure_step)
        self.assertIn("steps.execute.outcome == 'skipped'", failure_step)
        self.assertIn("close_reason_for_failure(", failure_step)
        self.assertIn("gateway-request", failure_step)
        self.assertIn("ERROR_CATEGORY:", failure_step)

    def test_workflow_loads_failure_policy_from_current_protected_main(self):
        workflow = Path(".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        checkout = workflow.split(
            "      - name: Check out the current protected lifecycle policy", 1
        )[1].split(
            "      - name: Close the source Issue after a deterministic terminal failure", 1
        )[0]
        failure_step = workflow.split(
            "      - name: Close the source Issue after a deterministic terminal failure", 1
        )[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertIn("ref: main", checkout)
        self.assertIn("path: .gateway-lifecycle-policy", checkout)
        self.assertIn("steps.lifecycle-policy.outcome == 'success'", failure_step)
        self.assertIn("sys.path.insert(0, '.gateway-lifecycle-policy')", failure_step)

    def test_ordinary_bug_issues_are_not_gateway_execution_trackers(self):
        adr = Path("docs/architecture/ADR-0001-issue-lifecycle.md").read_text(encoding="utf-8")
        self.assertIn("Ordinary engineering Bug Issues", adr)
        self.assertIn("does not define the lifecycle of ordinary engineering Issues", adr)
        self.assertIn("must never implicitly close a linked engineering Bug", adr)
        self.assertIn("canonical [Bug Issue Lifecycle]", adr)

    def test_executor_success_with_primary_result_publication_failure_recovers_exact_result_and_applies_normal_lifecycle(self):
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/gateway-inbox-apply.yml').read_text(encoding='utf-8')
        self.assertIn('id: recover-result-publication', workflow)
        self.assertIn("steps.execute.outcome == 'success'", workflow)
        self.assertIn("steps.publish-result.outcome == 'failure'", workflow)
        self.assertIn("steps.publish-failure.outcome == 'success'", workflow)
        self.assertIn('gateway-result-publication-recovery:', workflow)
        self.assertIn('close_reason_for_result(status,result)', workflow)
        self.assertIn('the target executor was not rerun', workflow)
        self.assertEqual(close_reason_for_result('ok', {'operation': 'rest.tags.list'}), 'completed')

    def test_recovered_result_uses_normal_policy_and_keeps_ambiguous_results_open(self):
        self.assertIsNone(close_reason_for_result('result_unconfirmed', {'operation': 'rest.tags.list'}))
        self.assertIsNone(close_reason_for_result('partial', {'operation': 'rest.tags.list'}))

if __name__ == "__main__":
    unittest.main()
