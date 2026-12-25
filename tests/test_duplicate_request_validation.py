import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.check_duplicate_request import DuplicateValidationError, validate_duplicate_request
from gateway.api_contract import workflow_dispatch_idempotency_key


REQUEST_ID = "request-20261212-0001"
IDEMPOTENCY_KEY = "template-update-v1:" + "a" * 64


def envelope(request_id=REQUEST_ID, *, operation="bootstrap.adoption", apply=False, key=IDEMPOTENCY_KEY, params_operation=None):
    if operation == "workflow.dispatch":
        params = {"workflow": "build.yml", "ref": "main", "inputs": {},
                  "request_id_input": "gateway_request_id"}
    else:
        params = {"operation": params_operation or ("apply" if apply else "template_update_preview")}
    if apply:
        params["idempotency_key"] = key
    return "gateway-request:v1\n" + __import__("json").dumps({
        "schema_version": 1,
        "request_id": request_id,
        "operation": operation,
        "target": {"repository": "owner/repo"},
        "params": params,
    })


def response(request_nodes=None, idempotency_nodes=None, comments=None, *, request_count=None, idempotency_count=None, has_previous=False, retry_issue=None):
    request_nodes = request_nodes or []
    idempotency_nodes = idempotency_nodes or []
    comments = comments or []
    return {
        "data": {
            "rateLimit": {"cost": 42, "remaining": 5000, "resetAt": "2026-12-12T10:00:00Z"},
            "requestMatches": {
                "issueCount": len(request_nodes) if request_count is None else request_count,
                "nodes": request_nodes,
            },
            "idempotencyMatches": {
                "issueCount": len(idempotency_nodes) if idempotency_count is None else idempotency_count,
                "nodes": idempotency_nodes,
            },
            "repository": {
                "issue": {
                    "comments": {
                        "nodes": [{"body": body} for body in comments],
                        "pageInfo": {"hasPreviousPage": has_previous},
                    }
                },
                "retryIssue": retry_issue,
            },
        }
    }


class DuplicateRequestValidationTests(unittest.TestCase):
    def test_accepts_unique_request_and_returns_bounded_metrics(self):
        result = validate_duplicate_request(
            response(request_nodes=[{"number": 10, "body": envelope()}]),
            current_issue=10,
            request_id=REQUEST_ID,
        )
        self.assertEqual(result["graphql_searches"], 1)
        self.assertEqual(result["comments"], 0)
        self.assertEqual(result["graphql_cost"], 42)
        self.assertEqual(result["graphql_remaining"], 5000)
        self.assertEqual(result["graphql_reset_at"], "2026-12-12T10:00:00Z")

    def test_both_concurrent_request_id_candidates_are_rejected(self):
        data = response(request_nodes=[
            {"number": 10, "body": envelope()},
            {"number": 11, "body": envelope()},
        ])
        for current_issue in (10, 11):
            with self.subTest(current_issue=current_issue):
                with self.assertRaises(DuplicateValidationError) as caught:
                    validate_duplicate_request(data, current_issue=current_issue, request_id=REQUEST_ID)
                self.assertEqual(caught.exception.code, "DUPLICATE_REQUEST_ID")

    def test_both_concurrent_bootstrap_apply_candidates_with_same_key_are_rejected(self):
        candidates = [
            {"number": 10, "body": envelope("request-a", apply=True)},
            {"number": 11, "body": envelope("request-b", apply=True)},
        ]
        data = response(request_nodes=candidates, idempotency_nodes=candidates)
        for current_issue, request_id in ((10, "request-a"), (11, "request-b")):
            with self.subTest(current_issue=current_issue):
                with self.assertRaises(DuplicateValidationError) as caught:
                    validate_duplicate_request(
                        data, current_issue=current_issue, request_id=request_id,
                        idempotency_key=IDEMPOTENCY_KEY, operation="bootstrap.adoption",
                    )
                self.assertEqual(caught.exception.code, "DUPLICATE_IDEMPOTENCY_KEY")

    def test_rejects_duplicate_request_id_in_another_issue(self):
        data = response(request_nodes=[
            {"number": 10, "body": envelope()},
            {"number": 9, "body": envelope()},
        ])
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(data, current_issue=10, request_id=REQUEST_ID)
        self.assertEqual(caught.exception.code, "DUPLICATE_REQUEST_ID")

    def test_dispatch_idempotency_key_is_scoped_to_the_same_target_repository(self):
        other_payload = json.loads(envelope("another-request", operation="workflow.dispatch", apply=True).split("\n", 1)[1])
        other_payload["target"]["repository"] = "owner/other"
        other = {"number": 9, "body": "gateway-request:v1\n" + json.dumps(other_payload)}
        data = response(
            request_nodes=[{"number": 10, "body": envelope("current", operation="workflow.dispatch")}],
            idempotency_nodes=[other],
        )
        result = validate_duplicate_request(
            data, current_issue=10, request_id="current",
            idempotency_key=workflow_dispatch_idempotency_key(json.loads(envelope("current", operation="workflow.dispatch", apply=True).split("\n", 1)[1])), operation="workflow.dispatch",
            target_repository="owner/repo",
        )
        self.assertEqual(result["idempotency_matches"], 1)

    def test_dispatch_without_explicit_key_matches_the_same_derived_atomic_claim(self):
        params = {"workflow": "initialize-template.yml", "ref": "main", "inputs": {"preview_only": "false"}}
        payload = {
            "schema_version": 1, "request_id": "previous-dispatch",
            "operation": "workflow.dispatch", "target": {"repository": "owner/repo"},
            "params": params,
        }
        derived_key = workflow_dispatch_idempotency_key(payload)
        previous = {"number": 9, "body": "gateway-request:v1\n" + json.dumps(payload)}
        current = {"number": 10, "body": "gateway-request:v1\n" + json.dumps({
            **payload, "request_id": "current-dispatch"
        })}
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(
                response(request_nodes=[current], idempotency_nodes=[previous]),
                current_issue=10, request_id="current-dispatch",
                idempotency_key=derived_key, operation="workflow.dispatch",
                target_repository="owner/repo",
            )
        self.assertEqual(caught.exception.code, "DUPLICATE_IDEMPOTENCY_KEY")

    def test_dispatch_derived_key_is_target_scoped_and_payload_sensitive(self):
        payload = {
            "operation": "workflow.dispatch", "target": {"repository": "owner/repo"},
            "params": {"workflow": "initialize-template.yml", "ref": "main", "inputs": {"preview_only": "false"}},
        }
        baseline = workflow_dispatch_idempotency_key(payload)
        other_target = json.loads(json.dumps(payload))
        other_target["target"]["repository"] = "owner/other"
        other_input = json.loads(json.dumps(payload))
        other_input["params"]["inputs"]["preview_only"] = "true"
        self.assertNotEqual(baseline, workflow_dispatch_idempotency_key(other_target))
        self.assertNotEqual(baseline, workflow_dispatch_idempotency_key(other_input))

    def test_dispatch_idempotency_key_rejects_same_target_replay(self):
        other = {"number": 9, "body": envelope("another-request", operation="workflow.dispatch", apply=True)}
        data = response(
            request_nodes=[{"number": 10, "body": envelope("current", operation="workflow.dispatch")}],
            idempotency_nodes=[other],
        )
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(
                data, current_issue=10, request_id="current",
                idempotency_key=workflow_dispatch_idempotency_key(json.loads(envelope("another-request", operation="workflow.dispatch", apply=True).split("\n", 1)[1])), operation="workflow.dispatch",
                target_repository="owner/repo",
            )
        self.assertEqual(caught.exception.code, "DUPLICATE_IDEMPOTENCY_KEY")

    def test_rejects_duplicate_apply_idempotency_key(self):
        other = {"number": 9, "body": envelope("another-request", apply=True)}
        data = response(request_nodes=[{"number": 10, "body": envelope()}], idempotency_nodes=[other])
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(
                data, current_issue=10, request_id=REQUEST_ID,
                idempotency_key=IDEMPOTENCY_KEY, operation="bootstrap.adoption",
            )
        self.assertEqual(caught.exception.code, "DUPLICATE_IDEMPOTENCY_KEY")

    def test_rejects_template_update_apply_idempotency_replay(self):
        other = {"number": 9, "body": envelope("another-request", apply=True, params_operation="template_update_apply")}
        data = response(request_nodes=[{"number": 10, "body": envelope()}], idempotency_nodes=[other])
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(
                data, current_issue=10, request_id=REQUEST_ID,
                idempotency_key=IDEMPOTENCY_KEY, operation="bootstrap.adoption",
            )
        self.assertEqual(caught.exception.code, "DUPLICATE_IDEMPOTENCY_KEY")

    def test_bootstrap_preview_without_key_skips_idempotency_search(self):
        preview = {"number": 9, "body": envelope("another-request", apply=False)}
        result = validate_duplicate_request(
            response(request_nodes=[{"number": 10, "body": envelope()}], idempotency_nodes=[preview]),
            current_issue=10, request_id=REQUEST_ID,
            idempotency_key="", operation="bootstrap.adoption",
        )
        self.assertEqual(result["graphql_searches"], 1)
        self.assertEqual(result["idempotency_searches"], 0)

    def test_ignores_preview_with_same_key_and_nonmatching_operation(self):
        preview = {"number": 9, "body": envelope("another-request", apply=False)}
        result = validate_duplicate_request(
            response(request_nodes=[{"number": 10, "body": envelope()}], idempotency_nodes=[preview]),
            current_issue=10, request_id=REQUEST_ID,
            idempotency_key=IDEMPOTENCY_KEY, operation="bootstrap.adoption",
        )
        self.assertEqual(result["idempotency_matches"], 1)
        self.assertEqual(result["graphql_searches"], 2)
        self.assertEqual(result["idempotency_searches"], 1)

    def test_allows_exact_failed_release_request_replay_for_same_issue(self):
        digest = "d" * 64
        body = "\n".join([
            "gateway-result:v1", "",
            "Request: " + REQUEST_ID,
            "Request digest: " + digest,
            "Status: failed",
            "Error category: EXECUTOR_REJECTED",
        ])
        result = validate_duplicate_request(
            response(comments=[body]), current_issue=10, request_id=REQUEST_ID,
            operation="rest.releases.publish_from_workflow", request_digest=digest,
        )
        self.assertEqual(result["comments"], 1)

    def test_failed_release_replay_requires_exact_digest_and_safe_failure_category(self):
        digest = "d" * 64
        body = "\n".join([
            "gateway-result:v1", "",
            "Request: " + REQUEST_ID,
            "Request digest: " + digest,
            "Status: failed",
            "Error category: EXECUTOR_REJECTED",
        ])
        for kwargs in (
            {"request_digest": "e" * 64},
            {"request_digest": digest, "operation": "workflow.dispatch"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(DuplicateValidationError) as caught:
                    validate_duplicate_request(
                        response(comments=[body]), current_issue=10, request_id=REQUEST_ID,
                        operation=kwargs.get("operation", "rest.releases.publish_from_workflow"),
                        request_digest=kwargs.get("request_digest", ""),
                    )
                self.assertEqual(caught.exception.code, "DUPLICATE_REQUEST_ID")

    def test_rejects_terminal_result_replay(self):
        data = response(
            request_nodes=[{"number": 10, "body": envelope()}],
            comments=["gateway-result:v1\n\nRequest: " + REQUEST_ID + "\nStatus: ok"],
        )
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(data, current_issue=10, request_id=REQUEST_ID)
        self.assertEqual(caught.exception.code, "DUPLICATE_REQUEST_ID")

    def test_fails_closed_when_search_result_exceeds_limit(self):
        data = response(request_nodes=[], request_count=51)
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(data, current_issue=10, request_id=REQUEST_ID)
        self.assertEqual(caught.exception.code, "DUPLICATE_VALIDATION_LIMIT_EXCEEDED")

    def test_accepts_exactly_50_comments_when_the_connection_is_complete(self):
        comments = ["human note " + str(index) for index in range(50)]
        result = validate_duplicate_request(
            response(comments=comments), current_issue=10, request_id=REQUEST_ID,
        )
        self.assertEqual(result["comments"], 50)

    def test_fails_closed_when_comment_inventory_is_incomplete(self):
        data = response(has_previous=True)
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(data, current_issue=10, request_id=REQUEST_ID)
        self.assertEqual(caught.exception.code, "DUPLICATE_VALIDATION_LIMIT_EXCEEDED")


    def test_non_bootstrap_validation_does_not_require_idempotency_search(self):
        data = response()
        del data["data"]["idempotencyMatches"]
        result = validate_duplicate_request(
            data,
            current_issue=10,
            request_id=REQUEST_ID,
            operation="workflow.dispatch",
        )
        self.assertEqual(result["idempotency_matches"], 0)
        self.assertEqual(result["graphql_requests"], 1)
        self.assertEqual(result["graphql_searches"], 1)
        self.assertEqual(result["idempotency_searches"], 0)

    def test_bootstrap_apply_fails_closed_when_idempotency_search_is_missing(self):
        data = response()
        del data["data"]["idempotencyMatches"]
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(
                data,
                current_issue=10,
                request_id=REQUEST_ID,
                idempotency_key=IDEMPOTENCY_KEY,
                operation="bootstrap.adoption",
            )
        self.assertEqual(caught.exception.code, "DUPLICATE_VALIDATION_INCOMPLETE")


    def test_bootstrap_operation_executes_second_search_only_when_key_is_present(self):
        result = validate_duplicate_request(
            response(request_nodes=[{"number": 10, "body": envelope()}]),
            current_issue=10,
            request_id=REQUEST_ID,
            idempotency_key=IDEMPOTENCY_KEY,
            operation="bootstrap.adoption",
        )
        self.assertEqual(result["graphql_requests"], 1)
        self.assertEqual(result["graphql_searches"], 2)
        self.assertEqual(result["idempotency_searches"], 1)

    def test_release_bundle_idempotency_is_scoped_to_target_and_rejects_replay(self):
        key = "release-bundle-v1:" + "a" * 64
        def body_for(issue_request_id, target):
            return "gateway-request:v1\n" + json.dumps({
                "schema_version": 1,
                "request_id": issue_request_id,
                "operation": "rest.releases.publish_bundle",
                "target": {"repository": target},
                "params": {"idempotency_key": key},
            })
        same_target = {"number": 9, "body": body_for("other-request", "owner/repo")}
        data = response(
            request_nodes=[{"number": 10, "body": body_for("current-request", "owner/repo")}],
            idempotency_nodes=[same_target],
        )
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(
                data, current_issue=10, request_id="current-request",
                idempotency_key=key, operation="rest.releases.publish_bundle",
                target_repository="owner/repo",
            )
        self.assertEqual(caught.exception.code, "DUPLICATE_IDEMPOTENCY_KEY")

    def test_release_bundle_idempotency_does_not_cross_target_repositories(self):
        key = "release-bundle-v1:" + "b" * 64
        def body_for(issue_request_id, target):
            return "gateway-request:v1\n" + json.dumps({
                "schema_version": 1,
                "request_id": issue_request_id,
                "operation": "rest.releases.publish_bundle",
                "target": {"repository": target},
                "params": {"idempotency_key": key},
            })
        other_target = {"number": 9, "body": body_for("other-request", "owner/other")}
        data = response(
            request_nodes=[{"number": 10, "body": body_for("current-request", "owner/repo")}],
            idempotency_nodes=[other_target],
        )
        result = validate_duplicate_request(
            data, current_issue=10, request_id="current-request",
            idempotency_key=key, operation="rest.releases.publish_bundle",
            target_repository="owner/repo",
        )
        self.assertEqual(result["idempotency_matches"], 1)

    def test_allows_one_explicit_retry_of_closed_exact_no_mutation_release_failure(self):
        from gateway.api_contract import request_digest, release_workflow_idempotency_key
        old_params = {
            "tag_name": "app-debug-v0.1.0-beta.4-code.6",
            "target_sha": "9" * 40,
            "tag_message": "Standalone Android Debug/Test v0.1.0-beta.4 (versionCode 6)",
            "body": "## [0.1.0-beta.4] - 2026-12-23",
            "workflow_path": ".github/workflows/standalone-debug-release.yml",
            "artifact_name": "standalone-debug-candidate-app-debug-v0.1.0-beta.4-code.6",
            "tag_input": "release_tag",
        }
        key = release_workflow_idempotency_key("mojtaba-arvin/android-sim-call-recorder", old_params)
        old_body = "gateway-request:v1\n" + json.dumps({
            "schema_version": 1, "request_id": "failed-release-request",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": "mojtaba-arvin/android-sim-call-recorder"},
            "params": old_params,
        })
        old_digest = request_digest(old_body)
        old_result = "\n".join([
            "gateway-result:v1", "",
            "Request: failed-release-request",
            "Request digest: " + old_digest,
            "Target repository: mojtaba-arvin/android-sim-call-recorder",
            "Status: failed",
            "Error category: EXECUTOR_REJECTED",
            "Mutation evidence: []",
        ])
        retry_issue = {
            "number": 14368,
            "state": "CLOSED",
            "body": old_body,
            "comments": {
                "nodes": [{
                    "body": old_result,
                    "author": {"login": "mojtaba-repository-automation[bot]"},
                }],
                "pageInfo": {"hasPreviousPage": False, "hasNextPage": False},
            },
        }
        new_body = "gateway-request:v1\n" + json.dumps({
            "schema_version": 1, "request_id": "release-retry-request",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": "mojtaba-arvin/android-sim-call-recorder"},
            "params": {**old_params, "retry_of_issue_number": 14368},
        })
        data = response(
            request_nodes=[{"number": 14377, "body": new_body}],
            idempotency_nodes=[{"number": 14368, "body": old_body}],
            retry_issue=retry_issue,
        )
        result = validate_duplicate_request(
            data, current_issue=14377, request_id="release-retry-request",
            idempotency_key=key, operation="rest.releases.publish_from_workflow",
            target_repository="mojtaba-arvin/android-sim-call-recorder",
            request_digest=request_digest(new_body), retry_of_issue_number=14368,
        )
        self.assertEqual(result["idempotency_matches"], 1)

    def test_allows_exact_release_retry_with_safe_reconciliation_receipt(self):
        from gateway.api_contract import request_digest, release_workflow_idempotency_key

        params = {
            "tag_name": "v1.0.9",
            "target_sha": "4f3b7fad6e5a3d1ce0d53601d7e7d2ce0ef3b059",
            "tag_message": "Bootstrap v1.0.9 release",
            "body": "## [1.0.9] - 2026-12-25",
            "workflow_path": ".github/workflows/release-distribution.yml",
            "artifact_name": "bootstrap-1.0.9-distribution",
            "tag_input": "source_tag",
            "version_file": "VERSION",
            "changelog_file": "CHANGELOG.md",
            "tag_prefix": "v",
            "poll_timeout_seconds": 900,
        }
        repository = "mojtaba-arvin/github-repository-bootstrap"
        key = release_workflow_idempotency_key(repository, params)
        old_body = "gateway-request:v1\n" + json.dumps({
            "schema_version": 1, "request_id": "bootstrap-release-original",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": repository}, "params": params,
        })
        digest = request_digest(old_body)
        receipt = {
            "schema_version": 1,
            "issue_number": 15167,
            "request_id": "bootstrap-release-original",
            "request_digest": digest,
            "repository": repository,
            "operation": "rest.releases.publish_from_workflow",
            "diagnosis_status": "resolved",
            "reason_code": "RELEASE_WORKFLOW_SAFE_TO_RETRY",
            "resolution": "safe_to_retry",
            "retry_authorized": True,
            "close_reason": "not_planned",
            "evidence_complete": True,
            "missing_evidence": [],
            "reconciliation_key": "safe-release-retry",
            "evidence": {
                "idempotency_key": key,
                "tag_name": "v1.0.9",
                "target_sha": params["target_sha"],
                "workflow_path": params["workflow_path"],
                "artifact_name": params["artifact_name"],
                "artifact_inventory_complete": True,
                "usable_artifact_count": 0,
                "expired_artifact_count": 0,
                "tag_message_matches": True,
                "tag_target_sha": params["target_sha"],
                "tag_ref_sha": "96df3df032eddec077d467b4d20da6fdbce95c67",
                "workflow_matches": True,
                "workflow_id": 455985559,
                "run_count": 1,
                "failed_run_id": 51736176345,
                "failed_run_event": "push",
                "failed_run_status": "completed",
                "failed_run_conclusion": "failure",
                "failed_run_ref": "refs/tags/v1.0.9",
                "failed_run_head_sha": params["target_sha"],
                "artifact_count": 0,
                "release_count": 0,
                "draft_count": 0,
            },
        }
        retry_issue = {
            "number": 15167,
            "state": "CLOSED",
            "body": old_body,
            "comments": {
                "nodes": [{
                    "body": "gateway-reconciliation:v1\n" + json.dumps(receipt),
                    "author": {"login": "github-actions[bot]"},
                    "createdAt": "2026-12-25T06:10:00Z",
                }],
                "pageInfo": {"hasPreviousPage": False, "hasNextPage": False},
            },
        }
        new_body = "gateway-request:v1\n" + json.dumps({
            "schema_version": 1, "request_id": "bootstrap-release-retry",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": repository},
            "params": {**params, "retry_of_issue_number": 15167},
        })
        data = response(
            request_nodes=[{"number": 15190, "body": new_body}],
            idempotency_nodes=[{"number": 15167, "body": old_body}],
            retry_issue=retry_issue,
        )
        result = validate_duplicate_request(
            data, current_issue=15190, request_id="bootstrap-release-retry",
            idempotency_key=key, operation="rest.releases.publish_from_workflow",
            target_repository=repository, request_digest=request_digest(new_body),
            retry_of_issue_number=15167,
        )
        self.assertEqual(result["idempotency_matches"], 1)

    def test_release_retry_rejects_mutated_or_untrusted_predecessor(self):
        from gateway.api_contract import request_digest, release_workflow_idempotency_key
        params = {
            "tag_name": "v1.2.3", "target_sha": "a" * 40,
            "tag_message": "Release v1.2.3", "body": "## [1.2.3]",
            "workflow_path": ".github/workflows/release.yml", "artifact_name": "release",
            "tag_input": "release_tag",
        }
        key = release_workflow_idempotency_key("owner/repo", params)
        params["idempotency_key"] = key
        old_body = "gateway-request:v1\n" + json.dumps({
            "schema_version": 1, "request_id": "old-release",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": "owner/repo"}, "params": params,
        })
        old_digest = request_digest(old_body)
        bad_result = "\n".join([
            "gateway-result:v1", "", "Request: old-release",
            "Request digest: " + old_digest, "Status: failed",
            "Error category: EXECUTOR_REJECTED",
            'Mutation evidence: [{"method":"POST","accepted":true}]',
        ])
        retry_issue = {
            "number": 9, "state": "CLOSED", "body": old_body,
            "comments": {"nodes": [{
                "body": bad_result, "author": {"login": "mojtaba-repository-automation[bot]"},
            }], "pageInfo": {"hasPreviousPage": False}},
        }
        new_body = "gateway-request:v1\n" + json.dumps({
            "schema_version": 1, "request_id": "new-release",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": "owner/repo"},
            "params": {**params, "retry_of_issue_number": 9},
        })
        data = response(
            request_nodes=[{"number": 10, "body": new_body}],
            idempotency_nodes=[{"number": 9, "body": old_body}],
            retry_issue=retry_issue,
        )
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(
                data, current_issue=10, request_id="new-release",
                idempotency_key=key, operation="rest.releases.publish_from_workflow",
                target_repository="owner/repo", request_digest=request_digest(new_body),
                retry_of_issue_number=9,
            )
        self.assertEqual(caught.exception.code, "UNSAFE_RELEASE_RETRY_REFERENCE")

    def test_release_workflow_derived_idempotency_is_detected_from_queue_comment(self):
        from gateway.api_contract import release_workflow_idempotency_key
        params = {
            "tag_name": "v1.2.3", "target_sha": "a" * 40,
            "tag_message": "Release v1.2.3",
            "body": "## [1.2.3] - 2026-12-19\n",
            "workflow_path": ".github/workflows/release-distribution.yml",
            "artifact_name": "release-distribution",
        }
        key = release_workflow_idempotency_key("owner/repo", params)
        def body_for(issue_request_id):
            return "gateway-request:v1\n" + json.dumps({
                "schema_version": 1, "request_id": issue_request_id,
                "operation": "rest.releases.publish_from_workflow",
                "target": {"repository": "owner/repo"}, "params": params,
            })
        other = {"number": 9, "body": body_for("other-request")}
        data = response(
            request_nodes=[{"number": 10, "body": body_for("current-request")}],
            idempotency_nodes=[other],
        )
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(
                data, current_issue=10, request_id="current-request",
                idempotency_key=key, operation="rest.releases.publish_from_workflow",
                target_repository="owner/repo",
            )
        self.assertEqual(caught.exception.code, "DUPLICATE_IDEMPOTENCY_KEY")

    def test_duplicate_request_id_in_closed_issue_is_rejected(self):
        other = {"number": 9, "state": "closed", "body": envelope("closed-request")}
        data = response(request_nodes=[{"number": 10, "body": envelope()}, other])
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(data, current_issue=10, request_id="closed-request")
        self.assertEqual(caught.exception.code, "DUPLICATE_REQUEST_ID")

    def test_duplicate_bootstrap_key_in_closed_issue_is_rejected(self):
        other = {"number": 9, "state": "closed", "body": envelope("closed-apply", apply=True)}
        data = response(
            request_nodes=[{"number": 10, "body": envelope()}],
            idempotency_nodes=[other],
        )
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(
                data,
                current_issue=10,
                request_id=REQUEST_ID,
                idempotency_key=IDEMPOTENCY_KEY,
                operation="bootstrap.adoption",
            )
        self.assertEqual(caught.exception.code, "DUPLICATE_IDEMPOTENCY_KEY")

    def test_conflicting_terminal_results_still_block_replay(self):
        newline = chr(10)
        data = response(comments=[
            newline.join(["gateway-result:v1", "", "Request: " + REQUEST_ID, "Status: ok"]),
            newline.join(["gateway-result:v1", "", "Request: " + REQUEST_ID, "Status: failed"]),
        ])
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(data, current_issue=10, request_id=REQUEST_ID)
        self.assertEqual(caught.exception.code, "DUPLICATE_REQUEST_ID")

    def test_graphql_errors_fail_closed_with_sanitized_error_categories(self):
        data = response()
        data["errors"] = [
            {"type": "RATE_LIMITED", "message": "sensitive request detail must not be echoed"},
            {"extensions": {"type": "INTERNAL"}, "message": "internal detail"},
        ]
        with self.assertRaises(DuplicateValidationError) as caught:
            validate_duplicate_request(data, current_issue=10, request_id=REQUEST_ID)
        self.assertEqual(caught.exception.code, "DUPLICATE_VALIDATION_INCOMPLETE")
        self.assertIn("INTERNAL", str(caught.exception))
        self.assertIn("RATE_LIMITED", str(caught.exception))
        self.assertNotIn("sensitive request detail", str(caught.exception))
class DuplicateValidationCliOutputTests(unittest.TestCase):
    def run_cli(self, payload):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            response_path = root / "response.json"
            output_path = root / "github-output.txt"
            summary_path = root / "step-summary.md"
            response_path.write_text(json.dumps(payload), encoding="utf-8")
            env = os.environ.copy()
            env["GITHUB_OUTPUT"] = str(output_path)
            env["GITHUB_STEP_SUMMARY"] = str(summary_path)
            script = Path(__file__).resolve().parents[1] / "scripts" / "check_duplicate_request.py"
            result = subprocess.run(
                [sys.executable, str(script), "--response-file", str(response_path),
                 "--current-issue", "10", "--request-id", REQUEST_ID],
                capture_output=True, text=True, env=env, check=False,
            )
            output = output_path.read_text(encoding="utf-8") if output_path.exists() else ""
            summary = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
            return result, output, summary

    def test_success_writes_parseable_actions_outputs_and_markdown_summary(self):
        result, output, summary = self.run_cli(
            response(request_nodes=[{"number": 10, "body": envelope()}])
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("graphql_requests=1\n", output)
        self.assertTrue(output.endswith("\n"))
        self.assertTrue(all("=" in line for line in output.splitlines()))
        self.assertIn("### Duplicate validation metrics\n", summary)
        self.assertIn("| graphql_requests | 1 |\n", summary)

    def test_rejection_writes_structured_error_outputs(self):
        result, output, _ = self.run_cli(
            response(request_nodes=[{"number": 10, "body": envelope()},
                                    {"number": 9, "body": envelope()}])
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("error_stage=request_validation\n", output)
        self.assertIn("error_code=DUPLICATE_REQUEST_ID\n", output)
        self.assertTrue(output.endswith("\n"))
        self.assertTrue(all("=" in line for line in output.splitlines()))


if __name__ == "__main__":
    unittest.main()
