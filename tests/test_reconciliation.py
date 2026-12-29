import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gateway.reconciliation import (
    ReasonCode,
    build_reconciliation_notice,
    classify_reconciliation_reason,
    diagnose_read_only,
    find_existing_reconciliation_notice,
    merge_reconciliation_context,
    reconciliation_key,
    render_reconciliation_notice,
)


class TypedReconciliationClassificationTests(unittest.TestCase):
    def test_issue_13692_is_a_pre_dispatch_identity_mismatch(self):
        record = {
            "request_id": "gateway-20261223-d2d-cleanup-03",
            "request_digest": "d" * 64,
            "repository": "mojtaba-arvin/data-to-decision-copilot",
            "reason": "request ID, digest, or target repository differs from the immutable admission record",
        }
        self.assertEqual(
            classify_reconciliation_reason(record, None, ["request_digest"]),
            ReasonCode.REQUEST_IDENTITY_MISMATCH.value,
        )

    def test_issue_13697_is_semantic_readback_unverified_not_unknown_write(self):
        record = {
            "request_id": "openielts-enable-immutable-releases-20261223-001",
            "request_digest": "6" * 64,
            "repository": "mojtaba-arvin/open-ielts-strategy",
            "operation": "rest.request",
            "terminal_status": "RESULT_UNCONFIRMED",
        }
        result = {
            "status": "RESULT_UNCONFIRMED",
            "payload": {
                "mutation_evidence": [{
                    "accepted": True, "outcome": "accepted", "method": "PUT",
                    "path": "repos/mojtaba-arvin/open-ielts-strategy/immutable-releases",
                    "readbacks": [{"method": "GET", "http_status": 200,
                        "observation": "read", "path": "repos/mojtaba-arvin/open-ielts-strategy/immutable-releases"}],
                }],
            },
        }
        self.assertEqual(
            classify_reconciliation_reason(record, result),
            ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value,
        )

    def test_issue_13553_blob_only_partial_is_a_candidate_until_default_branch_readback(self):
        record = {
            "request_id": "bootstrap-025-apply-video-service-20261223-01",
            "request_digest": "0" * 64,
            "repository": "mojtaba-arvin/video-service",
            "operation": "bootstrap.adoption",
            "terminal_status": "partial",
        }
        evidence = [{
            "accepted": True, "method": "POST",
            "path": "repos/mojtaba-arvin/video-service/git/blobs",
            "outcome": "accepted", "readbacks": [],
        } for _ in range(9)]
        result = {"status": "partial", "payload": {
            "data": {"adoption_status": "PARTIAL", "destination_base_sha": "a" * 40},
            "mutation_evidence": evidence,
        }}
        self.assertEqual(
            classify_reconciliation_reason(record, result),
            ReasonCode.BLOB_ONLY_NO_REACHABLE_CANDIDATE.value,
        )

    def test_reachable_partial_write_is_not_misclassified_as_blob_only(self):
        record = {"operation": "bootstrap.adoption", "terminal_status": "partial"}
        result = {"status": "partial", "payload": {
            "data": {"adoption_status": "PARTIAL"},
            "mutation_evidence": [{
                "accepted": True, "method": "POST",
                "path": "repos/owner/repo/git/refs", "outcome": "accepted",
            }],
        }}
        self.assertEqual(
            classify_reconciliation_reason(record, result),
            ReasonCode.REACHABLE_PARTIAL_WRITE.value,
        )

    def test_unconfirmed_write_without_readback_is_readback_unavailable(self):
        record = {"operation": "rest.request", "terminal_status": "RESULT_UNCONFIRMED"}
        result = {"status": "RESULT_UNCONFIRMED", "payload": {
            "mutation_evidence": [{"accepted": True, "method": "PUT", "path": "/repos/owner/repo/settings", "readbacks": []}],
        }}
        self.assertEqual(
            classify_reconciliation_reason(record, result),
            ReasonCode.READBACK_UNAVAILABLE.value,
        )


class ReadOnlyReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.repository = "mojtaba-arvin/open-ielts-strategy"

    def test_issue_13692_resolves_only_with_attempt_zero_and_no_dispatch_evidence(self):
        request = SimpleNamespace(repository="mojtaba-arvin/data-to-decision-copilot", operation="rest.refs.delete", params={})
        record = {
            "request_id": "gateway-20261223-d2d-cleanup-03",
            "request_digest": "d" * 64,
            "repository": request.repository,
            "reason": "request identity mismatch",
            "attempt": 0,
            "dispatch_authorized": True,
        }
        def unexpected_read(*_args):
            raise AssertionError("pre-dispatch identity mismatch must not probe target state")
        decision = diagnose_read_only(request, record, None, unexpected_read, ["request_digest"])
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertEqual(decision["close_reason"], "not_planned")
        self.assertIs(decision["retry_authorized"], False)

    def test_issue_13697_immutable_release_postcondition_is_verified_by_exact_get(self):
        request = SimpleNamespace(repository=self.repository, operation="rest.request",
            params={"method": "PUT", "path": "/immutable-releases", "body": None})
        record = {"request_id": "r-13697", "request_digest": "6" * 64,
            "repository": self.repository, "operation": "rest.request"}
        result = {"status": "RESULT_UNCONFIRMED", "payload": {"mutation_evidence": [{
            "accepted": True, "method": "PUT", "path": "repos/mojtaba-arvin/open-ielts-strategy/immutable-releases",
            "readbacks": [{"method": "GET", "http_status": 200}],
        }]}}
        calls = []
        def read_public(repository, path):
            calls.append((repository, path))
            if path == f"/repos/{self.repository}":
                return 200, {"private": False, "default_branch": "main"}
            if path == f"/repos/{self.repository}/immutable-releases":
                return 200, {"enabled": True}
            raise AssertionError(path)
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value)
        self.assertEqual(decision["close_reason"], "completed")
        self.assertEqual(len(calls), 2)
        self.assertIs(decision["retry_authorized"], False)

    def test_immutable_release_false_readback_proves_no_reachable_change(self):
        request = SimpleNamespace(repository=self.repository, operation="rest.request",
            params={"method": "PUT", "path": "/immutable-releases", "body": None})
        record = {"request_id": "r", "request_digest": "a" * 64, "repository": self.repository}
        def read_public(repository, path):
            return (200, {"private": False}) if path == f"/repos/{self.repository}" else (200, {"enabled": False})
        decision = diagnose_read_only(request, record, None, read_public)
        self.assertEqual(decision["resolution"], "no_reachable_change")
        self.assertEqual(decision["close_reason"], "not_planned")
        self.assertIs(decision["retry_authorized"], False)

    def test_issue_13553_blob_only_partial_resolves_only_when_default_branch_is_unchanged(self):
        request = SimpleNamespace(repository="mojtaba-arvin/video-service", operation="bootstrap.adoption", params={})
        record = {"request_id": "r-13553", "request_digest": "0" * 64,
            "repository": request.repository, "operation": "bootstrap.adoption"}
        result = {"status": "partial", "payload": {
            "data": {"adoption_status": "PARTIAL", "destination_base_sha": "a" * 40},
            "mutation_evidence": [{
                "accepted": True, "method": "POST",
                "path": "repos/mojtaba-arvin/video-service/git/blobs", "outcome": "accepted",
            } for _ in range(9)],
        }}
        def read_public(repository, path):
            if path == "/repos/mojtaba-arvin/video-service":
                return 200, {"private": False, "default_branch": "main"}
            if path == "/repos/mojtaba-arvin/video-service/git/ref/heads/main":
                return 200, {"object": {"sha": "a" * 40}}
            raise AssertionError(path)
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.NO_REACHABLE_CHANGE.value)
        self.assertEqual(decision["close_reason"], "not_planned")
        self.assertEqual(decision["evidence"]["reachable_write_count"], 0)

    def test_blob_only_partial_stays_unresolved_when_default_branch_moved(self):
        request = SimpleNamespace(repository="mojtaba-arvin/video-service", operation="bootstrap.adoption", params={})
        record = {"request_id": "r-13553", "request_digest": "0" * 64,
            "repository": request.repository, "operation": "bootstrap.adoption"}
        result = {"status": "partial", "payload": {
            "data": {"adoption_status": "PARTIAL", "destination_base_sha": "a" * 40},
            "mutation_evidence": [{
                "accepted": True, "method": "POST",
                "path": "repos/mojtaba-arvin/video-service/git/blobs", "outcome": "accepted",
            }],
        }}
        def read_public(repository, path):
            if path == "/repos/mojtaba-arvin/video-service":
                return 200, {"private": False, "default_branch": "main"}
            return 200, {"object": {"sha": "b" * 40}}
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "unresolved")
        self.assertEqual(decision["reason_code"], ReasonCode.REACHABLE_PARTIAL_WRITE.value)

    def test_ref_delete_requires_pinned_default_sha_and_exact_ref_readback(self):
        request = SimpleNamespace(repository=self.repository, operation="rest.refs.delete",
            params={"ref": "heads/old-branch", "expected_sha": "b" * 40, "expected_default_branch_sha": "a" * 40})
        record = {"request_id": "r", "request_digest": "a" * 64, "repository": self.repository}
        def read_public(repository, path):
            if path == f"/repos/{self.repository}":
                return 200, {"private": False, "default_branch": "main"}
            if path.endswith("/git/ref/heads/main"):
                return 200, {"object": {"sha": "a" * 40}}
            if path.endswith("/git/ref/heads/old-branch"):
                return 404, {}
            raise AssertionError(path)
        decision = diagnose_read_only(request, record, None, read_public)
        self.assertEqual(decision["resolution"], "semantic_postcondition_verified")
        self.assertEqual(decision["close_reason"], "completed")
        self.assertIs(decision["retry_authorized"], False)

    def _issue_update_fixture(self, readback, *, status=200, body=None):
        body = body or {
            "state": "closed",
            "state_reason": "not_planned",
            "labels": ["gateway-result-unconfirmed"],
        }
        request = SimpleNamespace(
            repository=self.repository,
            operation="rest.request",
            params={"method": "PATCH", "path": "/issues/18646", "body": body},
        )
        record = {"request_id": "r-issue-update", "request_digest": "e" * 64, "repository": self.repository}
        result = {"status": "RESULT_UNCONFIRMED", "payload": {"mutation_evidence": [{
            "accepted": True,
            "method": "PATCH",
            "path": f"repos/{self.repository}/issues/18646",
            "outcome": "accepted",
        }]}}
        calls = []

        def read_public(repository, path):
            calls.append((repository, path))
            if path == f"/repos/{self.repository}":
                return 200, {"private": False, "default_branch": "main"}
            if path == f"/repos/{self.repository}/issues/18646":
                return status, readback
            raise AssertionError(path)

        return request, record, result, read_public, calls

    def test_issue_update_postcondition_is_verified_by_exact_get(self):
        issue = {
            "state": "closed",
            "state_reason": "not_planned",
            "labels": [{"name": "gateway-result-unconfirmed"}],
        }
        request, record, result, read_public, calls = self._issue_update_fixture(issue)
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value)
        self.assertEqual(decision["close_reason"], "completed")
        self.assertEqual(decision["evidence"]["verified_fields"], ["state", "state_reason", "labels"])
        self.assertEqual(len(calls), 2)
        self.assertIs(decision["retry_authorized"], False)

    def test_issue_update_state_mismatch_stays_unresolved(self):
        issue = {
            "state": "open",
            "state_reason": None,
            "labels": [{"name": "gateway-result-unconfirmed"}],
        }
        request, record, result, read_public, _calls = self._issue_update_fixture(issue)
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "unresolved")
        self.assertIs(decision["retry_authorized"], False)

    def test_issue_update_label_mismatch_stays_unresolved(self):
        issue = {"state": "closed", "state_reason": "not_planned", "labels": []}
        request, record, result, read_public, _calls = self._issue_update_fixture(issue)
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "unresolved")
        self.assertIs(decision["retry_authorized"], False)

    def test_issue_update_unavailable_readback_stays_unresolved(self):
        request, record, result, read_public, _calls = self._issue_update_fixture({}, status=404)
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "unresolved")
        self.assertIs(decision["retry_authorized"], False)

    def test_issue_update_missing_label_readback_stays_unresolved(self):
        issue = {"state": "closed", "state_reason": "not_planned"}
        request, record, result, read_public, _calls = self._issue_update_fixture(issue)
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "unresolved")
        self.assertIs(decision["retry_authorized"], False)

    def test_issue_update_unsupported_fields_are_rejected_before_readback(self):
        body = {
            "state": "closed",
            "state_reason": "not_planned",
            "labels": ["gateway-result-unconfirmed"],
            "title": "not allowed by this verifier",
        }
        request, record, result, read_public, calls = self._issue_update_fixture({}, body=body)
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "unresolved")
        self.assertEqual(len(calls), 0)
        self.assertIs(decision["retry_authorized"], False)

    def _update_branch_fixture(
        self, *, old_head, head, observed_base, current_base=None,
        ahead_by=12, behind_by=0, parents=None, labels=None, author="mojtaba-repository-automation[bot]",
    ):
        repository = "mojtaba-arvin/ai-service-marketplace"
        pull_number = 1055
        current_base = current_base or observed_base
        head_ref = "fix/issue-15040"
        compare_path = f"/repos/{repository}/compare/{observed_base}...{head}"
        request = SimpleNamespace(
            repository=repository,
            operation="rest.pull_requests.update_branch",
            params={"pull_number": pull_number, "expected_head_sha": old_head},
        )
        record = {
            "request_id": "r-update-branch-15040",
            "request_digest": "b" * 64,
            "repository": repository,
            "operation": "rest.pull_requests.update_branch",
        }
        result = {
            "status": "RESULT_UNCONFIRMED",
            "payload": {"mutation_evidence": [{
                "accepted": True,
                "method": "PUT",
                "http_status": 202,
                "path": f"/repos/{repository}/pulls/{pull_number}/update-branch",
                "outcome": "accepted",
                "retry_safe": False,
                "readbacks": [
                    {"method": "GET", "http_status": 200, "path": f"/repos/{repository}/pulls/{pull_number}"},
                    {"method": "GET", "http_status": 200, "path": f"/repos/{repository}/git/ref/heads/main"},
                    {"method": "GET", "http_status": 200, "path": compare_path},
                ],
            }]},
        }
        responses = {
            f"/repos/{repository}": (200, {"private": False, "default_branch": "main"}),
            f"/repos/{repository}/pulls/{pull_number}": (200, {
                "state": "open",
                "head": {"ref": head_ref, "sha": head, "repo": {"full_name": repository}},
                "base": {"ref": "main", "sha": current_base, "repo": {"full_name": repository}},
                "labels": [{"name": name} for name in (labels if labels is not None else ["allow-automation-commits"])],
            }),
            f"/repos/{repository}/git/ref/heads/{head_ref}": (200, {"object": {"sha": head}}),
            f"/repos/{repository}/git/ref/heads/main": (200, {"object": {"sha": current_base}}),
            compare_path: (200, {
                "ahead_by": ahead_by,
                "behind_by": behind_by,
                "merge_base_commit": {"sha": observed_base},
            }),
            f"/repos/{repository}/commits/{head}": (200, {
                "parents": [{"sha": value} for value in (parents if parents is not None else [old_head, observed_base])],
                "author": {"login": author},
            }),
        }
        calls = []
        def read_public(repo_name, path):
            calls.append(path)
            return responses.get(path, (404, {}))
        return diagnose_read_only(request, record, result, read_public), calls

    def test_accepted_update_branch_resolves_from_exact_two_parent_commit_and_live_refs(self):
        old_head, base, head = "a" * 40, "b" * 40, "c" * 40
        decision, calls = self._update_branch_fixture(old_head=old_head, head=head, observed_base=base)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value)
        self.assertEqual(decision["close_reason"], "completed")
        self.assertEqual(decision["evidence"]["commit_parents"], [old_head, base])
        self.assertEqual(decision["evidence"]["commit_author_login"], "mojtaba-repository-automation[bot]")
        self.assertTrue(decision["evidence"]["automation_authorization_label"])
        self.assertIn(f"/repos/mojtaba-arvin/ai-service-marketplace/commits/{head}", calls)
        self.assertIs(decision["retry_authorized"], False)

    def test_update_branch_reconciles_operation_even_if_base_moves_after_update(self):
        old_head, observed_base, current_base, head = "a" * 40, "b" * 40, "d" * 40, "c" * 40
        decision, _ = self._update_branch_fixture(
            old_head=old_head, head=head, observed_base=observed_base, current_base=current_base,
        )
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value)
        self.assertTrue(decision["evidence"]["base_moved_since_update"])
        self.assertEqual(decision["evidence"]["observed_base_sha"], observed_base)
        self.assertEqual(decision["evidence"]["current_base_sha"], current_base)

    def test_update_branch_does_not_resolve_without_automation_authorization_label(self):
        old_head, base, head = "a" * 40, "b" * 40, "c" * 40
        decision, _ = self._update_branch_fixture(old_head=old_head, head=head, observed_base=base, labels=[])
        self.assertEqual(decision["status"], "unresolved")
        self.assertIs(decision["retry_authorized"], False)

    def test_update_branch_does_not_resolve_wrong_commit_ancestry(self):
        old_head, base, head = "a" * 40, "b" * 40, "c" * 40
        decision, _ = self._update_branch_fixture(old_head=old_head, head=head, observed_base=base, parents=[old_head, "d" * 40])
        self.assertEqual(decision["status"], "unresolved")

    def test_update_branch_does_not_resolve_behind_compare(self):
        old_head, base, head = "a" * 40, "b" * 40, "c" * 40
        decision, _ = self._update_branch_fixture(old_head=old_head, head=head, observed_base=base, behind_by=1)
        self.assertEqual(decision["status"], "unresolved")

    def test_update_branch_noop_is_semantically_verified_when_already_up_to_date(self):
        old_head, base = "a" * 40, "b" * 40
        decision, _ = self._update_branch_fixture(old_head=old_head, head=old_head, observed_base=base, ahead_by=0)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value)
        self.assertTrue(decision["evidence"]["no_update_needed"])

    def test_update_branch_unchanged_behind_head_proves_no_reachable_change(self):
        old_head, base = "a" * 40, "b" * 40
        decision, _ = self._update_branch_fixture(old_head=old_head, head=old_head, observed_base=base, ahead_by=1, behind_by=2)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.NO_REACHABLE_CHANGE.value)
        self.assertEqual(decision["close_reason"], "not_planned")
        self.assertIs(decision["retry_authorized"], False)

    def test_private_or_unavailable_target_is_never_probed_beyond_metadata(self):
        request = SimpleNamespace(repository=self.repository, operation="rest.request",
            params={"method": "PUT", "path": "/immutable-releases", "body": None})
        record = {"request_id": "r", "request_digest": "a" * 64, "repository": self.repository}
        calls = []
        def read_public(repository, path):
            calls.append(path)
            return 404, {}
        decision = diagnose_read_only(request, record, None, read_public)
        self.assertEqual(decision["status"], "unresolved")
        self.assertEqual(calls, [f"/repos/{self.repository}"])


class BootstrapPreviewNoWriteDiagnosisTests(unittest.TestCase):
    def _case(self, data_overrides=None, mutation_count=0):
        request_id = "bootstrap-preview-no-write-01"
        repository = "mojtaba-arvin/fashionresaleforge"
        request = SimpleNamespace(
            repository=repository,
            operation="bootstrap.adoption",
            params={
                "contract_version": 1,
                "operation": "template_update_preview",
                "source_commit": "052716a23467266e4e081dc3482a72f58100dde3",
            },
        )
        record = {
            "request_id": request_id,
            "request_digest": "a" * 64,
            "repository": repository,
            "operation": "bootstrap.adoption",
            "mutation_count": mutation_count,
            "terminal_result_comment_id": "8067254050",
            "terminal_result_run": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51790903005",
        }
        data = {
            "adoption_status": "TEMPLATE_UPDATE_PREVIEW_FAILED",
            "stage": "template_update_preview",
            "no_writes": True,
            "writes_performed": False,
            "retryable": False,
        }
        data.update(data_overrides or {})
        result = {
            "status": "error",
            "payload": {
                "capability_id": "GH-021",
                "operation": "bootstrap.adoption",
                "repository": repository,
                "request_id": request_id,
                "status": "error",
                "data": data,
            },
        }
        return diagnose_read_only(request, record, result, lambda *_args: (_ for _ in ()).throw(AssertionError("Preview diagnosis must not need target reads")))

    def test_explicit_no_write_preview_failure_resolves_without_replay(self):
        decision = self._case()
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.NO_REACHABLE_CHANGE.value)
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertFalse(decision["retry_authorized"])
        self.assertIn("no_writes=true", decision["evidence"]["read_only_observation"])

    def test_preview_failure_without_explicit_no_write_proof_stays_unresolved(self):
        decision = self._case({"writes_performed": None})
        self.assertEqual(decision["status"], "unresolved")
        self.assertFalse(decision["retry_authorized"])

    def test_preview_failure_with_nonzero_mutations_stays_unresolved(self):
        decision = self._case(mutation_count=1)
        self.assertEqual(decision["status"], "unresolved")
        self.assertFalse(decision["retry_authorized"])


class BootstrapInitialAdoptionPreviewDiagnosisTests(unittest.TestCase):
    repository = "mojtaba-arvin/video-service"
    source_commit = "876d8c1164c120be2a3c0fba8c6c67045ab32bc2"

    def _case(self, *, status="ok", adoption_status="READY", data_overrides=None, mutation_count=0):
        request_id = "bootstrap-initial-preview-01"
        request = SimpleNamespace(
            repository=self.repository,
            operation="bootstrap.adoption",
            params={
                "contract_version": 1,
                "operation": "preview",
                "source_commit": self.source_commit,
                "profile": "standard-agent",
            },
        )
        record = {
            "request_id": request_id,
            "request_digest": "a" * 64,
            "repository": self.repository,
            "operation": "bootstrap.adoption",
            "mutation_count": mutation_count,
            "mutation_evidence_sha256": "",
        }
        data = {
            "adoption_status": adoption_status,
            "stage": "bootstrap_preview",
            "source_commit": self.source_commit,
            "writes_performed": False,
            "destination_base_sha": "b" * 40,
            "plan_digest": "c" * 64,
            "plan_summary": {
                "status": "READY",
                "operation_count": 27,
                "changed_paths_count": 27,
            },
        }
        if status == "error":
            data.update({
                "no_writes": True,
                "retryable": False,
                "error_code": "DESTINATION_PATH_COLLISION",
                "error_category": "DESTINATION_CONFLICT",
                "preview": {
                    "operation_count": 0,
                    "changed_paths": [],
                    "conflicts": [{"path": "scripts/check_branch_name.py"}],
                },
            })
        data.update(data_overrides or {})
        result = {
            "status": status,
            "payload": {
                "status": status,
                "capability_id": "GH-021",
                "operation": "bootstrap.adoption",
                "repository": self.repository,
                "request_id": request_id,
                "data": data,
            },
        }
        return diagnose_read_only(
            request,
            record,
            result,
            lambda *_args: (_ for _ in ()).throw(AssertionError("Initial-adoption Preview diagnosis must not need target reads")),
        )

    def test_ready_initial_adoption_preview_resolves_as_completed_read_only(self):
        decision = self._case()
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.NO_REACHABLE_CHANGE.value)
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertEqual(decision["close_reason"], "completed")
        self.assertEqual(decision["evidence"]["source_commit"], self.source_commit)
        self.assertEqual(decision["evidence"]["plan_digest"], "c" * 64)
        self.assertFalse(decision["retry_authorized"])
        self.assertIn("adoption_status=READY", decision["evidence"]["read_only_observation"])

    def test_blocked_initial_adoption_preview_with_explicit_no_write_proof_resolves_not_planned(self):
        decision = self._case(status="error", adoption_status="BLOCKED")
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.NO_REACHABLE_CHANGE.value)
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertEqual(decision["close_reason"], "not_planned")
        self.assertEqual(decision["evidence"]["error_code"], "DESTINATION_PATH_COLLISION")
        self.assertTrue(decision["evidence"]["no_writes"])
        self.assertFalse(decision["retry_authorized"])

    def test_invalid_manifest_preview_with_explicit_no_write_proof_resolves_not_planned(self):
        decision = self._case(
            status="error",
            adoption_status="BLOCKED_INVALID_MANIFEST",
            data_overrides={"error_code": "DESTINATION_MANIFEST_INVALID"},
        )
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["close_reason"], "not_planned")
        self.assertFalse(decision["retry_authorized"])

    def test_blocked_preview_without_explicit_no_write_proof_stays_unresolved(self):
        decision = self._case(
            status="error",
            adoption_status="BLOCKED",
            data_overrides={"no_writes": False},
        )
        self.assertEqual(decision["status"], "unresolved")
        self.assertFalse(decision["retry_authorized"])

    def test_blocked_preview_with_nonzero_mutations_stays_unresolved(self):
        decision = self._case(status="error", adoption_status="BLOCKED", mutation_count=1)
        self.assertEqual(decision["status"], "unresolved")
        self.assertFalse(decision["retry_authorized"])

    def test_preview_source_mismatch_stays_unresolved(self):
        decision = self._case(data_overrides={"source_commit": "d" * 40})
        self.assertEqual(decision["status"], "unresolved")
        self.assertFalse(decision["retry_authorized"])


class BootstrapLegacyApplyNoTargetMutationDiagnosisTests(unittest.TestCase):
    def _case(self, observed_sha=None):
        request_id = "bootstrap-v1-0-13-legacy-apply-01"
        repository = "mojtaba-arvin/creatorsignalmesh"
        base = "b" * 40
        request = SimpleNamespace(
            repository=repository,
            operation="bootstrap.adoption",
            params={
                "contract_version": 1,
                "operation": "template_update_apply",
                "source_commit": "876d8c1164c120be2a3c0fba8c6c67045ab32bc2",
                "destination_base_sha": base,
                "plan_digest": "c" * 64,
                "idempotency_key": "template-update-v1:" + "d" * 64,
            },
        )
        result = {
            "status": "partial",
            "capability_id": "GH-021",
            "operation": "bootstrap.adoption",
            "repository": repository,
            "request_id": request_id,
            "request_digest": "a" * 64,
            "data": {
                "adoption_status": "PARTIAL",
                "error_category": "INTERNAL_ERROR",
                "error_code": "BOOTSTRAP_UNEXPECTED_EXCEPTION",
                "stage": "template_update_apply",
                "summary": "Bootstrap Preview failed unexpectedly (ValueError: not enough values to unpack (expected 3, got 2)). Inspect the correlated workflow run.",
                "repository": repository,
                "source_commit": request.params["source_commit"],
                "destination_base_sha": base,
                "plan_digest": request.params["plan_digest"],
                "idempotency_key": request.params["idempotency_key"],
                "reconciliation_required": True,
                "writes_may_have_occurred": True,
            },
        }
        record = {
            "request_id": request_id,
            "request_digest": "a" * 64,
            "repository": repository,
            "operation": "bootstrap.adoption",
            "terminal_result_comment_id": "8074295311",
            "terminal_result_run": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51834439055",
        }
        current_sha = observed_sha or base
        def read_public(_repository, path):
            if path == f"/repos/{repository}":
                return 200, {"default_branch": "main"}
            if path == f"/repos/{repository}/git/ref/heads/main":
                return 200, {"object": {"sha": current_sha}}
            raise AssertionError(f"unexpected read path: {path}")
        return diagnose_read_only(request, record, result, read_public)

    def test_exact_v1_0_13_prewrite_failure_with_unchanged_base_authorizes_one_retry(self):
        decision = self._case()
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.NO_REACHABLE_CHANGE.value)
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertTrue(decision["retry_authorized"])
        proof = decision["evidence"]["reconciliation_proof"]
        self.assertEqual(proof["verifier_id"], "gh021-v1013-apply-prewrite-v1")
        self.assertEqual(proof["reachable_mutations"], 0)

    def test_legacy_prewrite_failure_with_moved_default_branch_stays_unresolved(self):
        decision = self._case("f" * 40)
        self.assertEqual(decision["status"], "unresolved")
        self.assertFalse(decision["retry_authorized"])


class BootstrapApplyNoTargetMutationDiagnosisTests(unittest.TestCase):
    def _case(self, proof_overrides=None):
        request_id = "bootstrap-apply-no-target-mutation-01"
        repository = "mojtaba-arvin/creatorsignalmesh"
        request = SimpleNamespace(
            repository=repository,
            operation="bootstrap.adoption",
            params={
                "contract_version": 1,
                "operation": "template_update_apply",
                "source_commit": "876d8c1164c120be2a3c0fba8c6c67045ab32bc2",
                "destination_base_sha": "b" * 40,
                "plan_digest": "c" * 64,
                "idempotency_key": "template-update-v1:" + "d" * 64,
            },
        )
        proof = {
            "verified": True,
            "verifier_id": "gh021-no-target-mutation-v1",
            "no_reachable_change": True,
            "automatic_replay_allowed": False,
            "retry_authorized": True,
            "reachable_mutations": 0,
            "readback_count": 1,
            "evidence_sha256": "e" * 64,
            "target_state_sha256": "f" * 64,
            "observed_default_branch_sha": "b" * 40,
        }
        proof.update(proof_overrides or {})
        result = {
            "status": "error",
            "capability_id": "GH-021",
            "operation": "bootstrap.adoption",
            "repository": repository,
            "request_id": request_id,
            "request_digest": "a" * 64,
            "data": {
                "adoption_status": "FAILED_NO_TARGET_MUTATION",
                "source_commit": request.params["source_commit"],
                "destination_base_sha": request.params["destination_base_sha"],
                "plan_digest": request.params["plan_digest"],
                "idempotency_key": request.params["idempotency_key"],
                "no_writes": True,
                "writes_performed": False,
                "retry_authorized": True,
                "reconciliation": proof,
            },
        }
        record = {
            "request_id": request_id,
            "request_digest": "a" * 64,
            "repository": repository,
            "operation": "bootstrap.adoption",
            "terminal_result_comment_id": "8074295311",
            "terminal_result_run": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51834439055",
        }
        return diagnose_read_only(
            request, record, result,
            lambda *_args: (_ for _ in ()).throw(AssertionError("No-target-mutation proof is self-contained")),
        )

    def test_exact_empty_mutation_proof_authorizes_one_predecessor_bound_retry(self):
        decision = self._case()
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.NO_REACHABLE_CHANGE.value)
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertTrue(decision["retry_authorized"])
        self.assertEqual(decision["evidence"]["target_mutation_count"], 0)

    def test_incomplete_or_nonzero_mutation_proof_does_not_authorize_retry(self):
        decision = self._case({"reachable_mutations": 1})
        self.assertEqual(decision["status"], "unresolved")
        self.assertFalse(decision["retry_authorized"])


class UnsupportedMutationReconciliationTests(unittest.TestCase):
    def test_registered_mutation_families_without_verifiers_never_authorize_retry(self):
        unsupported = [
            "rest.labels.create", "rest.labels.update", "rest.labels.delete",
            "rest.tags.create", "rest.tags.delete",
            "rest.releases.update", "rest.releases.publish", "rest.releases.delete",
            "rest.releases.asset_upload", "rest.releases.asset_upload_from_artifact",
            "rest.releases.publish_bundle",
            "rest.deployments.create", "rest.deployment_statuses.create",
            "rest.deployments.delete", "rest.deployments.cleanup",
            "rest.environments.create", "rest.environments.delete",
            "rest.repository.metadata.update", "rest.repository.auto_merge.update",
            "rest.repository.merge_settings.update", "rest.repository.default_branch.update",
            "repository.process_pause.set",
        ]
        for operation in unsupported:
            with self.subTest(operation=operation):
                request = SimpleNamespace(repository="owner/repo", operation=operation, params={})
                record = {
                    "request_id": "unverified-operation",
                    "request_digest": "d" * 64,
                    "repository": "owner/repo",
                    "operation": operation,
                    "terminal_status": "RESULT_UNCONFIRMED",
                    "mutation_count": 1,
                }
                result = {"status": "RESULT_UNCONFIRMED", "payload": {
                    "mutation_evidence": [{
                        "method": "POST", "path": "/mutation", "accepted": True,
                        "outcome": "accepted", "readbacks": [],
                    }],
                }}
                calls = []
                def read_public(repository, path):
                    calls.append(path)
                    return 200, {"private": False}
                diagnosis = diagnose_read_only(request, record, result, read_public)
                self.assertEqual(diagnosis["status"], "unresolved")
                self.assertFalse(diagnosis["retry_authorized"])
                self.assertEqual(calls, [])


class ReleaseCreateReadbackDiagnosisTests(unittest.TestCase):
    repository = "owner/repo"
    tag_name = "v1.2.3"
    target_sha = "a" * 40
    tag_object_sha = "b" * 40

    def request_and_record(self):
        params = {
            "tag_name": self.tag_name,
            "name": self.tag_name,
            "body": "## v1.2.3\nRelease notes",
            "prerelease": False,
            "draft": True,
        }
        request = SimpleNamespace(repository=self.repository, operation="rest.releases.create", params=params)
        record = {
            "request_id": "release-create-request",
            "request_digest": "c" * 64,
            "repository": self.repository,
            "operation": "rest.releases.create",
            "terminal_status": "RESULT_UNCONFIRMED",
            "mutation_count": 1,
        }
        result = {
            "status": "RESULT_UNCONFIRMED",
            "payload": {"data": {"target_sha": self.target_sha, "id": 77}},
        }
        return request, record, result

    def readback(self, overrides=None):
        values = {
            "/repos/owner/repo": (200, {"private": False}),
            "/repos/owner/repo/releases/tags/v1.2.3": (200, {
                "id": 77, "tag_name": self.tag_name, "name": self.tag_name,
                "body": "## v1.2.3\nRelease notes", "draft": True, "prerelease": False,
            }),
            "/repos/owner/repo/git/ref/tags/v1.2.3": (200, {
                "object": {"type": "tag", "sha": self.tag_object_sha},
            }),
            f"/repos/owner/repo/git/tags/{self.tag_object_sha}": (200, {
                "tag": self.tag_name, "object": {"type": "commit", "sha": self.target_sha},
            }),
        }
        values.update(overrides or {})
        calls = []
        def read_public(repository, path):
            calls.append(path)
            return values.get(path, (404, {}))
        return read_public, calls

    def test_exact_release_metadata_and_tag_target_resolve_creation(self):
        request, record, result = self.request_and_record()
        read_public, calls = self.readback()
        diagnosis = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(diagnosis["status"], "resolved")
        self.assertEqual(diagnosis["reason_code"], ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value)
        self.assertEqual(diagnosis["resolution"], "release_created")
        self.assertFalse(diagnosis["retry_authorized"])
        self.assertIn("/repos/owner/repo/releases/tags/v1.2.3", calls)
        self.assertIn(f"/repos/owner/repo/git/tags/{self.tag_object_sha}", calls)
        self.assertEqual(diagnosis["evidence"]["target_sha"], self.target_sha)

    def test_release_metadata_mismatch_stays_unresolved(self):
        request, record, result = self.request_and_record()
        read_public, _ = self.readback({
            "/repos/owner/repo/releases/tags/v1.2.3": (200, {
                "id": 77, "tag_name": self.tag_name, "name": self.tag_name,
                "body": "different notes", "draft": True, "prerelease": False,
            }),
        })
        diagnosis = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(diagnosis["status"], "unresolved")
        self.assertFalse(diagnosis["retry_authorized"])
        self.assertIn("body", diagnosis["evidence"]["mismatched_fields"])

    def test_missing_release_or_mismatched_tag_target_never_authorizes_replay(self):
        request, record, result = self.request_and_record()
        read_public, _ = self.readback({
            "/repos/owner/repo/releases/tags/v1.2.3": (404, {}),
        })
        missing = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(missing["reason_code"], ReasonCode.READBACK_UNAVAILABLE.value)
        self.assertFalse(missing["retry_authorized"])

        read_public, _ = self.readback({
            f"/repos/owner/repo/git/tags/{self.tag_object_sha}": (200, {
                "tag": self.tag_name, "object": {"type": "commit", "sha": "d" * 40},
            }),
        })
        mismatch = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(mismatch["status"], "unresolved")
        self.assertFalse(mismatch["retry_authorized"])


class ReleaseWorkflowSafeRetryDiagnosisTests(unittest.TestCase):
    def setUp(self):
        import json
        from gateway.api_contract import parse_request, request_digest, release_workflow_idempotency_key

        self.repository = "mojtaba-arvin/github-repository-bootstrap"
        self.tag_name = "v1.0.9"
        self.target_sha = "4f3b7fad6e5a3d1ce0d53601d7e7d2ce0ef3b059"
        self.tag_ref_sha = "96df3df032eddec077d467b4d20da6fdbce95c67"
        params = {
            "tag_name": self.tag_name,
            "target_sha": self.target_sha,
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
        self.params = params
        payload = {
            "schema_version": 1,
            "request_id": "bootstrap-release-original",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": self.repository},
            "params": params,
        }
        self.body = "gateway-request:v1\n" + json.dumps(payload)
        self.request = parse_request(self.body)
        self.request_digest = request_digest(self.body)
        self.idempotency_key = release_workflow_idempotency_key(self.repository, params)
        self.record = {
            "request_id": self.request.request_id,
            "request_digest": self.request_digest,
            "repository": self.repository,
            "operation": self.request.operation,
            "idempotency_key": self.idempotency_key,
            "terminal_status": "RESULT_UNCONFIRMED",
            "mutation_evidence": [
                {"method": "POST", "path": f"/repos/{self.repository}/git/tags",
                 "accepted": True, "outcome": "accepted", "http_status": 201},
                {"method": "POST", "path": f"/repos/{self.repository}/git/refs",
                 "accepted": True, "outcome": "accepted", "http_status": 201},
            ],
        }
        self.run = {
            "id": 51736176345,
            "workflow_id": 455985559,
            "path": ".github/workflows/release-distribution.yml",
            "event": "push",
            "status": "completed",
            "conclusion": "failure",
            "head_branch": "v1.0.9",
            "head_sha": self.target_sha,
            "run_attempt": 1,
            "html_url": "https://github.com/mojtaba-arvin/github-repository-bootstrap/actions/runs/51736176345",
        }
        self.responses = {
            f"/repos/{self.repository}/git/ref/tags/{self.tag_name}": {
                "ref": f"refs/tags/{self.tag_name}",
                "object": {"type": "tag", "sha": self.tag_ref_sha},
            },
            f"/repos/{self.repository}/git/tags/{self.tag_ref_sha}": {
                "tag": self.tag_name,
                "message": "Bootstrap v1.0.9 release",
                "object": {"type": "commit", "sha": self.target_sha},
            },
            f"/repos/{self.repository}/commits/{self.target_sha}": {"sha": self.target_sha},
            f"/repos/{self.repository}/actions/workflows?per_page=100": {
                "total_count": 1,
                "workflows": [{"id": 455985559, "path": ".github/workflows/release-distribution.yml", "state": "active"}],
            },
            f"/repos/{self.repository}/actions/workflows/455985559/runs?branch=v1.0.9&per_page=100": {
                "total_count": 1,
                "workflow_runs": [{"id": 51736176345}],
            },
            f"/repos/{self.repository}/actions/runs/51736176345": self.run,
            f"/repos/{self.repository}/actions/runs/51736176345/artifacts?per_page=100": {
                "total_count": 0, "artifacts": [],
            },
            f"/repos/{self.repository}/releases?per_page=100": [],
        }

    def diagnose(self, overrides=None):
        responses = dict(self.responses)
        if overrides:
            responses.update(overrides)
        def read_public(repository, path):
            self.assertEqual(repository, self.repository)
            return (200, responses[path]) if path in responses else (404, {})
        return diagnose_read_only(self.request, self.record, None, read_public)

    def _workflow_dispatch_publication_fixture(self, *, dispatch_run_id=51736176345, release=True):
        import json
        from gateway.api_contract import parse_request, request_digest, release_workflow_idempotency_key

        params = dict(self.params)
        params["body"] = (
            "# Bootstrap release\n\n"
            "See the release policy.\n\n"
            "## [1.0.9] - 2026-12-25\n\n"
            "### Fixed\n- Publish the exact workflow-dispatch result.\n"
        )
        self.params = params
        payload = {
            "schema_version": 1,
            "request_id": "bootstrap-release-original",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": self.repository},
            "params": params,
        }
        self.body = "gateway-request:v1\n" + json.dumps(payload)
        self.request = parse_request(self.body)
        self.request_digest = request_digest(self.body)
        self.idempotency_key = release_workflow_idempotency_key(self.repository, params)
        self.record.update(request_digest=self.request_digest, idempotency_key=self.idempotency_key)
        self.record["mutation_evidence"] = [
            {
                "method": "POST", "path": f"/repos/{self.repository}/git/tags",
                "accepted": True, "outcome": "accepted", "http_status": 201, "readbacks": [],
            },
            {
                "method": "POST", "path": f"/repos/{self.repository}/git/refs",
                "accepted": True, "outcome": "accepted", "http_status": 201, "readbacks": [],
            },
            {
                "method": "POST",
                "path": f"/repos/{self.repository}/actions/workflows/455985559/dispatches",
                "accepted": True, "outcome": "accepted", "http_status": 200, "retry_safe": False,
                "readbacks": [{
                    "method": "GET", "http_status": 200, "observation": "read",
                    "path": f"/repos/{self.repository}/actions/runs/{dispatch_run_id}",
                }],
            },
        ]
        run_path = f"/repos/{self.repository}/actions/runs/51736176345"
        artifact_path = f"/repos/{self.repository}/actions/runs/51736176345/artifacts?per_page=100"
        release_path = f"/repos/{self.repository}/releases?per_page=100"
        release_body = (
            "## [1.0.9] - 2026-12-25\n\n"
            "# Bootstrap release\n\n"
            "See the release policy.\n\n"
            "### Fixed\n- Publish the exact workflow-dispatch result."
        )
        overrides = {
            run_path: {
                **self.run,
                "event": "workflow_dispatch",
                "conclusion": "success",
                "name": "Gateway Product Release / bootstrap-release-original",
                "display_title": "Gateway Product Release / bootstrap-release-original",
            },
            artifact_path: {
                "total_count": 1,
                "artifacts": [{
                    "id": 900,
                    "name": params["artifact_name"],
                    "expired": False,
                    "size_in_bytes": 2048,
                    "workflow_run": {
                        "id": 51736176345,
                        "head_branch": self.tag_name,
                        "head_sha": self.target_sha,
                    },
                }],
            },
        }
        if release:
            overrides[release_path] = [{
                "id": 990,
                "tag_name": self.tag_name,
                "name": self.tag_name,
                "body": release_body,
                "draft": False,
                "prerelease": False,
                "html_url": f"https://github.com/{self.repository}/releases/tag/{self.tag_name}",
                "assets": [{
                    "id": 991, "name": "gateway-release-manifest.json",
                    "state": "uploaded", "size": 1006, "digest": "sha256:" + "d" * 64,
                }],
            }]
        else:
            overrides[release_path] = []
        return overrides

    def test_exact_failed_tag_push_without_artifact_or_release_authorizes_one_explicit_retry(self):
        diagnosis = self.diagnose()
        self.assertEqual(diagnosis["status"], "resolved")
        self.assertEqual(diagnosis["reason_code"], ReasonCode.RELEASE_WORKFLOW_SAFE_TO_RETRY.value)
        self.assertEqual(diagnosis["resolution"], "safe_to_retry")
        self.assertTrue(diagnosis["retry_authorized"])
        self.assertEqual(diagnosis["evidence"]["failed_run_id"], 51736176345)
        notice = build_reconciliation_notice(
            15167, self.record, "mojtaba-arvin", "2026-12-25T10:00:00Z", diagnosis=diagnosis
        )
        self.assertTrue(notice["retry_authorized"])
        self.assertTrue(notice["evidence_complete"])
        self.assertEqual(notice["missing_evidence"], [])

    def test_successful_tag_push_artifact_is_reusable_after_predecessor_made_no_mutations(self):
        self.record["mutation_evidence"] = []
        self.record["terminal_status"] = "failed"
        self.record["terminal_result_payload"] = {
            "mutation_evidence": [],
            "error_category": "EXECUTOR_REJECTED",
            "executor_outcome": "failure",
            "stage": "execution",
            "retryable": False,
        }
        self.run["conclusion"] = "success"
        artifact_path = f"/repos/{self.repository}/actions/runs/51736176345/artifacts?per_page=100"
        diagnosis = self.diagnose({
            artifact_path: {
                "total_count": 1,
                "artifacts": [{
                    "id": 900,
                    "name": "bootstrap-1.0.9-distribution",
                    "expired": False,
                    "size_in_bytes": 2048,
                }],
            },
        })
        self.assertEqual(diagnosis["status"], "resolved")
        self.assertEqual(diagnosis["reason_code"], ReasonCode.RELEASE_WORKFLOW_SAFE_TO_RETRY.value)
        self.assertEqual(diagnosis["resolution"], "safe_to_retry")
        self.assertTrue(diagnosis["retry_authorized"])
        evidence = diagnosis["evidence"]
        self.assertEqual(evidence["retry_mode"], "reuse_successful_artifact")
        self.assertEqual(evidence["mutation_mode"], "no_target_mutations")
        self.assertEqual(evidence["mutation_count"], 0)
        self.assertEqual(evidence["artifact_id"], 900)
        self.assertEqual(evidence["usable_artifact_count"], 1)
        self.assertEqual(evidence["failed_run_head_branch"], "v1.0.9")
        self.assertEqual(evidence["predecessor_terminal_status"], "failed")
        self.assertEqual(evidence["predecessor_error_category"], "EXECUTOR_REJECTED")
        self.assertIs(evidence["predecessor_retryable"], False)

    def test_extra_run_or_artifact_blocks_safe_retry(self):
        runs_path = f"/repos/{self.repository}/actions/workflows/455985559/runs?branch=v1.0.9&per_page=100"
        artifact_path = f"/repos/{self.repository}/actions/runs/51736176345/artifacts?per_page=100"
        for override in (
            {runs_path: {"total_count": 2, "workflow_runs": [{"id": 51736176345}, {"id": 51736176346}]}},
            {artifact_path: {"total_count": 1, "artifacts": [{"id": 900, "name": "partial"}]}},
            {f"/repos/{self.repository}/releases?per_page=100": [{"tag_name": "v1.0.9", "draft": True}]},
        ):
            diagnosis = self.diagnose(override)
            self.assertEqual(diagnosis["status"], "unresolved")
            self.assertFalse(diagnosis["retry_authorized"])


    def test_expired_exact_artifact_does_not_block_safe_retry(self):
        artifact_path = f"/repos/{self.repository}/actions/runs/51736176345/artifacts?per_page=100"
        diagnosis = self.diagnose({
            artifact_path: {
                "total_count": 1,
                "artifacts": [{
                    "id": 900, "name": "bootstrap-1.0.9-distribution",
                    "expired": True, "size_in_bytes": 2048,
                }],
            },
        })
        self.assertEqual(diagnosis["reason_code"], ReasonCode.RELEASE_WORKFLOW_SAFE_TO_RETRY.value)
        self.assertTrue(diagnosis["retry_authorized"])
        self.assertEqual(diagnosis["evidence"]["expired_artifact_count"], 1)
        self.assertEqual(diagnosis["evidence"]["usable_artifact_count"], 0)

    def test_exact_published_release_is_classified_as_completed_not_retryable(self):
        release_path = f"/repos/{self.repository}/releases?per_page=100"
        release = {
            "id": 990,
            "tag_name": self.tag_name,
            "name": self.tag_name,
            "body": "## [1.0.9] - 2026-12-25",
            "draft": False,
            "prerelease": False,
            "html_url": "https://github.com/mojtaba-arvin/github-repository-bootstrap/releases/tag/v1.0.9",
            "assets": [{
                "id": 991, "name": "bootstrap-1.0.9-distribution.zip",
                "state": "uploaded", "size": 2048, "digest": "sha256:" + "d" * 64,
            }],
        }
        artifact_path = f"/repos/{self.repository}/actions/runs/51736176345/artifacts?per_page=100"
        diagnosis = self.diagnose({
            release_path: [release],
            artifact_path: {"total_count": 1, "artifacts": [{
                "id": 900, "name": "bootstrap-1.0.9-distribution",
                "expired": False, "size_in_bytes": 2048,
            }]},
        })
        self.assertEqual(diagnosis["status"], "resolved")
        self.assertEqual(diagnosis["reason_code"], ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value)
        self.assertEqual(diagnosis["resolution"], "published")
        self.assertEqual(diagnosis["close_reason"], "completed")
        self.assertFalse(diagnosis["retry_authorized"])
        notice = build_reconciliation_notice(
            15167, self.record, "mojtaba-arvin", "2026-12-25T10:00:00Z", diagnosis=diagnosis
        )
        self.assertTrue(notice["evidence_complete"])
        self.assertFalse(notice["retry_authorized"])

    def test_exact_three_write_workflow_dispatch_reconciles_published_release_without_retry(self):
        diagnosis = self.diagnose(self._workflow_dispatch_publication_fixture())
        self.assertEqual(diagnosis["status"], "resolved")
        self.assertEqual(diagnosis["reason_code"], ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value)
        self.assertEqual(diagnosis["resolution"], "published")
        self.assertEqual(diagnosis["close_reason"], "completed")
        self.assertIs(diagnosis["retry_authorized"], False)
        self.assertEqual(diagnosis["evidence"]["mutation_mode"], "tag_ref_and_dispatch_created")
        self.assertEqual(diagnosis["evidence"]["mutation_count"], 3)
        self.assertEqual(diagnosis["evidence"]["workflow_run_id"], 51736176345)
        self.assertEqual(diagnosis["evidence"]["workflow_event"], "workflow_dispatch")
        self.assertEqual(diagnosis["evidence"]["failed_run_event"], "workflow_dispatch")
        self.assertEqual(diagnosis["evidence"]["artifact_id"], 900)
        self.assertEqual(diagnosis["evidence"]["release_asset_digests"], ["sha256:" + "d" * 64])
        notice = build_reconciliation_notice(
            15167, self.record, "mojtaba-arvin", "2026-12-25T10:00:00Z", diagnosis=diagnosis
        )
        self.assertTrue(notice["evidence_complete"])
        self.assertIs(notice["retry_authorized"], False)
        self.assertEqual(notice["evidence"]["mutation_count"], 3)

    def test_workflow_dispatch_run_must_match_exact_readback_id_and_workflow_identity(self):
        overrides = self._workflow_dispatch_publication_fixture(dispatch_run_id=51736176346)
        diagnosis = self.diagnose(overrides)
        self.assertEqual(diagnosis["status"], "unresolved")
        self.assertIs(diagnosis["retry_authorized"], False)

        self._workflow_dispatch_publication_fixture()
        self.record["mutation_evidence"][2]["path"] = (
            f"/repos/{self.repository}/actions/workflows/455985560/dispatches"
        )
        diagnosis = self.diagnose()
        self.assertEqual(diagnosis["status"], "unresolved")
        self.assertIs(diagnosis["retry_authorized"], False)

        for field, value in (
            ("event", "push"),
            ("path", ".github/workflows/other.yml"),
            ("head_branch", "v1.0.8"),
            ("head_sha", "a" * 40),
        ):
            with self.subTest(field=field):
                bad = self._workflow_dispatch_publication_fixture()
                run_path = f"/repos/{self.repository}/actions/runs/51736176345"
                bad[run_path] = {**bad[run_path], field: value}
                result = self.diagnose(bad)
                self.assertEqual(result["status"], "unresolved")
                self.assertIs(result["retry_authorized"], False)

    def test_workflow_dispatch_requires_request_id_correlation_in_run_title(self):
        overrides = self._workflow_dispatch_publication_fixture()
        run_path = f"/repos/{self.repository}/actions/runs/51736176345"
        overrides[run_path] = {
            **overrides[run_path],
            "name": "Gateway Product Release / unrelated",
            "display_title": "Gateway Product Release / unrelated",
        }
        diagnosis = self.diagnose(overrides)
        self.assertEqual(diagnosis["status"], "unresolved")
        self.assertIs(diagnosis["retry_authorized"], False)

    def test_accepted_workflow_dispatch_without_verified_release_is_never_retryable(self):
        overrides = self._workflow_dispatch_publication_fixture(release=False)
        diagnosis = self.diagnose(overrides)
        self.assertEqual(diagnosis["status"], "unresolved")
        self.assertIs(diagnosis["retry_authorized"], False)

    def test_published_workflow_dispatch_requires_exact_named_unexpired_artifact_and_transformed_notes(self):
        base = self._workflow_dispatch_publication_fixture()
        artifact_path = f"/repos/{self.repository}/actions/runs/51736176345/artifacts?per_page=100"
        release_path = f"/repos/{self.repository}/releases?per_page=100"
        invalid_artifact = dict(base)
        invalid_artifact[artifact_path] = {"total_count": 0, "artifacts": []}
        diagnosis = self.diagnose(invalid_artifact)
        self.assertEqual(diagnosis["status"], "unresolved")
        self.assertIs(diagnosis["retry_authorized"], False)

        invalid_notes = dict(base)
        invalid_notes[release_path] = [{**base[release_path][0], "body": "wrong release notes"}]
        diagnosis = self.diagnose(invalid_notes)
        self.assertEqual(diagnosis["status"], "unresolved")
        self.assertIs(diagnosis["retry_authorized"], False)

    def test_unexpected_mutation_or_tag_mismatch_blocks_safe_retry(self):
        self.record["mutation_evidence"].append({
            "method": "POST", "path": f"/repos/{self.repository}/actions/workflows/455985559/dispatches",
            "accepted": True, "outcome": "accepted",
        })
        diagnosis = self.diagnose()
        self.assertEqual(diagnosis["reason_code"], ReasonCode.REACHABLE_PARTIAL_WRITE.value)
        self.assertFalse(diagnosis["retry_authorized"])
        self.record["mutation_evidence"].pop()
        tag_path = f"/repos/{self.repository}/git/tags/{self.tag_ref_sha}"
        diagnosis = self.diagnose({tag_path: {
            "tag": self.tag_name, "message": "wrong message",
            "object": {"type": "commit", "sha": self.target_sha},
        }})
        self.assertFalse(diagnosis["retry_authorized"])




class IdempotentReconciliationNoticeTests(unittest.TestCase):
    def test_notice_keeps_reason_and_reports_missing_required_evidence(self):
        record = {
            "request_id": "r-unknown",
            "request_digest": "a" * 64,
            "repository": "owner/repo",
            "operation": "rest.request",
            "reconciliation_reason_code": ReasonCode.UNKNOWN_MUTATION_OUTCOME.value,
        }
        notice = build_reconciliation_notice(13768, record, "owner", "2026-12-23T16:00:00Z")
        self.assertEqual(notice["reason_code"], ReasonCode.UNKNOWN_MUTATION_OUTCOME.value)
        self.assertFalse(notice["evidence_complete"])
        self.assertIn("workflow_run", notice["missing_evidence"])
        self.assertIn("mutation_evidence_sha256", notice["missing_evidence"])

    def test_repeated_delivery_finds_same_notice_without_creating_a_second_key(self):
        record = {"request_id": "r-13697", "request_digest": "6" * 64,
            "repository": "mojtaba-arvin/open-ielts-strategy", "operation": "rest.request",
            "reconciliation_reason_code": ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value}
        first = build_reconciliation_notice(13697, record, "mojtaba-arvin", "2026-12-23T15:00:00Z")
        second = build_reconciliation_notice(13697, record, "mojtaba-arvin", "2026-12-23T15:00:00Z")
        self.assertEqual(first["reconciliation_key"], second["reconciliation_key"])
        comment = {"id": 55, "user": {"login": "github-actions[bot]"},
            "body": render_reconciliation_notice(first)}
        found = find_existing_reconciliation_notice([comment], "r-13697", "6" * 64)
        self.assertIsNotNone(found)
        self.assertEqual(found[0]["id"], 55)
        self.assertEqual(reconciliation_key(record["repository"], "r-13697", "6" * 64,
            ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value), first["reconciliation_key"])



class QueueReconciliationIntegrationTests(unittest.TestCase):
    def test_repeated_manual_review_delivery_updates_one_closed_receipt_without_duplicate_notice(self):
        from scripts import process_gateway_queue as queue
        record = {
            "request_id": "r-13697",
            "request_digest": "6" * 64,
            "repository": "mojtaba-arvin/open-ielts-strategy",
            "operation": "rest.request",
            "reason": "semantic read-back requires exact target verification",
            "reconciliation_reason_code": ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value,
            "reconciliation_due_at": "2026-12-23T15:00:00Z",
            "reconciliation_owner": "mojtaba-arvin",
        }
        notice = build_reconciliation_notice(13697, record, "mojtaba-arvin", record["reconciliation_due_at"])
        comments = [{"id":55,"user":{"login":"github-actions[bot]"},"body":render_reconciliation_notice(notice)}]
        issue = {
            "number":13697,"state":"open",
            "labels":[{"name":queue.MANUAL_REVIEW_LABEL}],
            "assignees":[{"login":"mojtaba-arvin"}],
            "created_at":"2026-12-23T14:00:00Z",
        }
        items=[]
        previous=queue.MANUAL_REVIEW_LABEL_READY
        try:
            queue.MANUAL_REVIEW_LABEL_READY=True
            with patch("scripts.process_gateway_queue.api") as api_mock:
                queue.index_manual_review("token","mojtaba-arvin","github-agent-gateway",
                    "mojtaba-arvin/github-agent-gateway","repo-id",issue,record,items,comments=comments)
                notice_update=next(call for call in api_mock.call_args_list
                    if call.args[1]=="PATCH" and "/issues/comments/" in call.args[2])
                comments[0]["body"]=notice_update.args[3]["body"]
                issue["state"]="closed"
                issue["labels"]=[{"name":queue.FINALIZED_UNCONFIRMED_LABEL}]
                api_mock.reset_mock()
                queue.index_manual_review("token","mojtaba-arvin","github-agent-gateway",
                    "mojtaba-arvin/github-agent-gateway","repo-id",issue,record,items,comments=comments)
                api_mock.assert_called_once_with("token","PATCH","/repos/mojtaba-arvin/github-agent-gateway/issues/13697",{"assignees":[]})
            self.assertEqual(len(items),1)
            self.assertEqual(items[0]["reason_code"],ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value)
        finally:
            queue.MANUAL_REVIEW_LABEL_READY=previous

    def test_new_reconciliation_notice_is_persisted_once_without_owner_notification(self):
        from scripts import process_gateway_queue as queue
        record = {
            "request_id":"r-new-notice","request_digest":"c"*64,
            "repository":"mojtaba-arvin/github-agent-gateway","operation":"rest.request",
            "reconciliation_reason_code":ReasonCode.UNKNOWN_MUTATION_OUTCOME.value,
            "reconciliation_due_at":"2026-12-23T17:00:00Z","reconciliation_owner":"mojtaba-arvin",
        }
        issue={"number":13768,"labels":[{"name":queue.MANUAL_REVIEW_LABEL}],
            "assignees":[{"login":"mojtaba-arvin"}],"created_at":"2026-12-23T16:00:00Z"}
        previous=queue.MANUAL_REVIEW_LABEL_READY
        metric_keys=("reconciliation_cases_created","reconciliation_owner_notifications",
            "reconciliation_duplicate_events_suppressed")
        saved={key:queue.METRICS.get(key) for key in metric_keys}
        try:
            queue.MANUAL_REVIEW_LABEL_READY=True
            for key in metric_keys: queue.METRICS[key]=0
            with patch("scripts.process_gateway_queue.api") as api_mock:
                queue.index_manual_review("token","mojtaba-arvin","github-agent-gateway",
                    "mojtaba-arvin/github-agent-gateway","repo-id",issue,record,[],comments=[])
                self.assertEqual(api_mock.call_count,4)
            self.assertEqual(queue.METRICS["reconciliation_cases_created"],1)
            self.assertEqual(queue.METRICS["reconciliation_owner_notifications"],0)
            self.assertEqual(queue.METRICS["reconciliation_duplicate_events_suppressed"],0)
        finally:
            queue.MANUAL_REVIEW_LABEL_READY=previous
            for key,value in saved.items():
                if value is None: queue.METRICS.pop(key,None)
                else: queue.METRICS[key]=value

    def test_manual_review_uses_bounded_complete_history_before_finalizing_closed_receipt(self):
        from scripts import process_gateway_queue as queue
        record={
            "request_id":"r-old-notice","request_digest":"a"*64,
            "repository":"mojtaba-arvin/github-agent-gateway","operation":"rest.request",
            "reconciliation_reason_code":ReasonCode.UNKNOWN_MUTATION_OUTCOME.value,
            "reconciliation_due_at":"2026-12-23T17:00:00Z","reconciliation_owner":"mojtaba-arvin",
        }
        notice=build_reconciliation_notice(13768,record,"mojtaba-arvin",record["reconciliation_due_at"])
        existing={"id":777,"user":{"login":"github-actions[bot]"},
            "body":render_reconciliation_notice(notice)}
        recent_comments=[{"id":n,"body":"ordinary comment"} for n in range(50)]
        issue={"number":13768,"state":"open","labels":[{"name":queue.MANUAL_REVIEW_LABEL}],
            "assignees":[{"login":"mojtaba-arvin"}],"created_at":"2026-12-23T16:00:00Z"}
        previous=queue.MANUAL_REVIEW_LABEL_READY
        try:
            queue.MANUAL_REVIEW_LABEL_READY=True
            with patch("scripts.process_gateway_queue.bounded_pages",return_value=([existing],True)) as pages, \
                 patch("scripts.process_gateway_queue.api") as api_mock:
                queue.index_manual_review("token","mojtaba-arvin","github-agent-gateway",
                    "mojtaba-arvin/github-agent-gateway","repo-id",issue,record,[],comments=recent_comments)
                pages.assert_called_once()
                self.assertTrue(any(call.args[1]=="PATCH" and "/issues/comments/777" in call.args[2]
                    for call in api_mock.call_args_list))
                self.assertFalse(any(call.args[1]=="POST" and call.args[2].endswith("/comments")
                    for call in api_mock.call_args_list))
                self.assertTrue(any(call.args[1]=="PATCH" and call.args[2].endswith("/issues/13768")
                    for call in api_mock.call_args_list))
        finally:
            queue.MANUAL_REVIEW_LABEL_READY=previous

    def test_manual_review_does_not_create_notice_when_comment_inventory_is_truncated(self):
        from scripts import process_gateway_queue as queue
        record = {
            "request_id": "r-truncated",
            "request_digest": "b" * 64,
            "repository": "mojtaba-arvin/github-agent-gateway",
            "operation": "rest.request",
            "reconciliation_reason_code": ReasonCode.UNKNOWN_MUTATION_OUTCOME.value,
        }
        issue = {
            "number": 13768,
            "labels": [{"name": queue.MANUAL_REVIEW_LABEL}],
            "assignees": [{"login": "mojtaba-arvin"}],
        }
        previous = queue.MANUAL_REVIEW_LABEL_READY
        try:
            queue.MANUAL_REVIEW_LABEL_READY = True
            with patch("scripts.process_gateway_queue.bounded_pages", return_value=([], False)), \
                 patch("scripts.process_gateway_queue.api") as api_mock:
                with self.assertRaisesRegex(RuntimeError, "comment history is incomplete"):
                    queue.index_manual_review(
                        "token", "mojtaba-arvin", "github-agent-gateway",
                        "mojtaba-arvin/github-agent-gateway", "repo-id",
                        issue, record, [], comments=[{"id": n} for n in range(50)],
                    )
                api_mock.assert_not_called()
        finally:
            queue.MANUAL_REVIEW_LABEL_READY = previous

    def test_public_target_reader_accepts_exact_metadata_path_without_authorization_header(self):
        from scripts.process_gateway_queue import read_public_target
        class FakeResponse:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def geturl(self):
                return "https://api.github.com/repos/mojtaba-arvin/open-ielts-strategy"
            def read(self, _limit):
                return b'{"private":false}'
        response = FakeResponse()
        with patch("scripts.process_gateway_queue.urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value = response
            status, body = read_public_target(
                "mojtaba-arvin/open-ielts-strategy",
                "/repos/mojtaba-arvin/open-ielts-strategy",
            )
        self.assertEqual(status, 200)
        self.assertEqual(body, {"private": False})
        request = urlopen.call_args.args[0]
        self.assertNotIn("Authorization", request.headers)

    def test_public_target_reader_uses_only_the_matching_target_scoped_token(self):
        from scripts.process_gateway_queue import read_public_target
        class FakeResponse:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def geturl(self):
                return "https://api.github.com/repos/mojtaba-arvin/ghif/actions/runs/99"
            def read(self, _limit):
                return b'{"id":99}'
        with patch.dict(os.environ, {
            "GATEWAY_TARGET_READ_TOKEN": "scoped-token",
            "GATEWAY_TARGET_READ_REPOSITORIES": "mojtaba-arvin/ghif,mojtaba-arvin/github-agent-gateway",
        }, clear=False), patch(
            "scripts.process_gateway_queue.urllib.request.urlopen"
        ) as urlopen:
            urlopen.return_value.__enter__.return_value = FakeResponse()
            status, body = read_public_target(
                "mojtaba-arvin/ghif",
                "/repos/mojtaba-arvin/ghif/actions/runs/99",
            )
            self.assertEqual(status, 200)
            self.assertEqual(body, {"id": 99})
            request = urlopen.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer scoped-token")

    def test_terminal_record_retains_unconfirmed_payload_and_typed_reason(self):
        from scripts.process_gateway_queue import terminal_record
        import json
        digest = "6" * 64
        payload = {
            "operation": "rest.request",
            "mutation_evidence": [{
                "accepted": True, "method": "PUT",
                "path": "repos/mojtaba-arvin/open-ielts-strategy/immutable-releases",
                "readbacks": [{"method": "GET", "http_status": 200, "path": "repos/mojtaba-arvin/open-ielts-strategy/immutable-releases"}],
            }],
        }
        body = "\n".join([
            "gateway-result:v1", "",
            "Request: r-13697",
            "Request digest: " + digest,
            "Target repository: mojtaba-arvin/open-ielts-strategy",
            "Status: RESULT_UNCONFIRMED",
            "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/99",
            "JSON result:",
            "```json",
            json.dumps(payload),
            "```",
        ])
        comment = {"id": 101, "user": {"login": "github-actions[bot]"}, "body": body}
        record = {
            "request_id": "r-13697", "request_digest": digest,
            "repository": "mojtaba-arvin/open-ielts-strategy",
            "operation": "rest.request", "status": "dispatching",
        }
        terminal = terminal_record(record, [comment])
        self.assertEqual(terminal["status"], "manual_review")
        self.assertEqual(terminal["terminal_status"], "RESULT_UNCONFIRMED")
        self.assertEqual(terminal["reconciliation_reason_code"], ReasonCode.SEMANTIC_READBACK_UNVERIFIED.value)
        self.assertEqual(terminal["terminal_result_payload"], payload)


class MergedManualReviewContextTests(unittest.TestCase):
    def test_malformed_batch_authorization_resolves_with_merged_queue_marker(self):
        queue_record = {
            "request_id": "aimarket-gh005-20261223-v2-001",
            "request_digest": "4" * 64,
            "repository": "mojtaba-arvin/ai-service-marketplace",
            "operation": "rest.refs.delete",
            "reason": "batch authorization contains a malformed branch entry",
            "attempt": 0,
            "dispatch_authorized": True,
            "queue_run_id": "",
            "terminal_result_comment_id": "",
            "terminal_result_run": "",
            "mutation_evidence_sha256": "",
            "mutation_count": 0,
        }
        reconciliation_record = {
            "status": "manual_review",
            "diagnosis_reason": queue_record["reason"],
            "reason_code": ReasonCode.UNKNOWN_MUTATION_OUTCOME.value,
            "evidence": {"mutation_count": 0, "workflow_run": "", "mutation_evidence_sha256": ""},
        }
        merged = merge_reconciliation_context(queue_record, reconciliation_record)
        request = SimpleNamespace(repository=queue_record["repository"], operation="rest.refs.delete", params={})
        def unexpected_read(*_args):
            raise AssertionError("proven pre-dispatch no-op must not probe or mutate the target")
        decision = diagnose_read_only(request, merged, None, unexpected_read)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["close_reason"], "not_planned")

    def test_preview_marker_conflict_resolves_with_merged_queue_marker(self):
        queue_record = {
            "request_id": "phdnews-preview-conflict",
            "request_digest": "5" * 64,
            "repository": "mojtaba-arvin/phdnews-md",
            "operation": "bootstrap.adoption",
            "reason": "queue marker history conflicts on immutable field preview_run",
            "attempt": 0,
            "dispatch_authorized": True,
            "queue_run_id": "",
            "terminal_result_comment_id": "",
            "terminal_result_run": "",
            "mutation_evidence_sha256": "",
            "mutation_count": 0,
        }
        reconciliation_record = {
            "status": "manual_review",
            "diagnosis_reason": queue_record["reason"],
            "reason_code": ReasonCode.CONFLICTING_TERMINAL_RESULTS.value,
            "evidence": {"mutation_count": 0, "workflow_run": "", "mutation_evidence_sha256": ""},
        }
        merged = merge_reconciliation_context(queue_record, reconciliation_record)
        request = SimpleNamespace(repository=queue_record["repository"], operation="bootstrap.adoption", params={})
        def unexpected_read(*_args):
            raise AssertionError("preview-only marker conflict must not probe or mutate the target")
        decision = diagnose_read_only(request, merged, None, unexpected_read)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["close_reason"], "not_planned")


class ExactTerminalReconciliationTests(unittest.TestCase):
    def test_malformed_batch_authorization_is_a_proven_pre_dispatch_noop(self):
        request = SimpleNamespace(
            repository="mojtaba-arvin/ai-service-marketplace",
            operation="rest.refs.delete",
            params={"ref": "heads/chore/old-branch", "expected_sha": "b" * 40,
                    "expected_default_branch_sha": "a" * 40},
        )
        record = {
            "request_id": "aimarket-gh005-20261223-v2-001",
            "request_digest": "4" * 64,
            "repository": request.repository,
            "operation": "rest.refs.delete",
            "reason": "batch authorization contains a malformed branch entry",
            "attempt": 0,
            "dispatch_authorized": True,
            "mutation_count": 0,
        }

        def unexpected_read(*_args):
            raise AssertionError("a proven pre-dispatch rejection must not probe or mutate the target")

        decision = diagnose_read_only(request, record, None, unexpected_read)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertEqual(decision["close_reason"], "not_planned")
        self.assertIs(decision["retry_authorized"], False)

    def _dispatch_without_run_id_case(self, runs, total_count=None, run_status=200, terminal_at="2000-01-01T00:00:00Z", payload_fields=None):
        repository = "mojtaba-arvin/wardrobecommerceforge"
        request_id = "bootstrap-init-dispatch-wardrobecommerceforge-20261225-02"
        params = {
            "workflow": "initialize-template.yml",
            "ref": "main",
            "inputs": {"preview_only": "false"},
            "request_id_input": "gateway_request_id",
        }
        request = SimpleNamespace(repository=repository, operation="workflow.dispatch", params=params)
        record = {
            "request_id": request_id, "request_digest": "e" * 64,
            "repository": repository, "operation": "workflow.dispatch",
            "terminal_at": terminal_at,
        }
        result_payload = {"data": {"request_id": request_id}, "mutation_evidence": []}
        result_payload.update(payload_fields or {})
        result = {"status": "RESULT_UNCONFIRMED", "payload": result_payload}
        workflow_path = "/repos/mojtaba-arvin/wardrobecommerceforge/actions/workflows/initialize-template.yml"
        runs_path = "/repos/mojtaba-arvin/wardrobecommerceforge/actions/workflows/456/runs?event=workflow_dispatch&per_page=100&page=1"
        def read_public(repo, path):
            if path == f"/repos/{repository}":
                return 200, {"private": False, "default_branch": "main"}
            if path == workflow_path:
                return 200, {"id": 456, "path": ".github/workflows/initialize-template.yml", "state": "active"}
            if path == runs_path:
                if run_status != 200:
                    return run_status, {"message": "forbidden"}
                return 200, {"total_count": len(runs) if total_count is None else total_count, "workflow_runs": runs}
            raise AssertionError(path)
        return diagnose_read_only(request, record, result, read_public)

    def test_dispatch_without_run_id_resolves_only_after_complete_inventory_has_no_match(self):
        decision = self._dispatch_without_run_id_case([], total_count=0)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.NO_REACHABLE_CHANGE.value)
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertEqual(decision["close_reason"], "not_planned")
        self.assertIn("request_id_matches=0", decision["evidence"]["read_only_observation"])
        self.assertIs(decision["retry_authorized"], False)

    def test_dispatch_without_run_id_confirms_one_exact_correlated_run(self):
        request_id = "bootstrap-init-dispatch-wardrobecommerceforge-20261225-02"
        run = {
            "id": 987, "workflow_id": 456, "path": ".github/workflows/initialize-template.yml",
            "event": "workflow_dispatch", "head_branch": "main",
            "name": f"Template initialization / {request_id}", "status": "completed", "conclusion": "success",
        }
        decision = self._dispatch_without_run_id_case([run])
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.DISPATCH_CONFIRMED.value)
        self.assertEqual(decision["resolution"], "dispatch_confirmed")
        self.assertEqual(decision["evidence"]["run_id"], 987)

    def test_dispatch_without_run_id_uses_immutable_admission_when_result_identity_is_omitted(self):
        decision = self._dispatch_without_run_id_case([], total_count=0)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], ReasonCode.NO_REACHABLE_CHANGE.value)

    def test_dispatch_without_run_id_rejects_conflicting_present_result_identity(self):
        decision = self._dispatch_without_run_id_case(
            [], total_count=0, payload_fields={"repository": "someone/else"}
        )
        self.assertEqual(decision["status"], "unresolved")
        self.assertIn("conflicts with the immutable request", decision["reason"])

    def test_dispatch_without_run_id_rejects_wrong_ref_and_duplicate_matches(self):
        request_id = "bootstrap-init-dispatch-wardrobecommerceforge-20261225-02"
        wrong_ref = {
            "id": 987, "workflow_id": 456, "path": ".github/workflows/initialize-template.yml",
            "event": "workflow_dispatch", "head_branch": "release",
            "name": f"Template initialization / {request_id}",
        }
        wrong = self._dispatch_without_run_id_case([wrong_ref])
        self.assertEqual(wrong["status"], "unresolved")
        self.assertEqual(wrong["reason_code"], ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value)
        exact = dict(wrong_ref, head_branch="main")
        duplicate = self._dispatch_without_run_id_case([exact, dict(exact, id=988)], total_count=2)
        self.assertEqual(duplicate["status"], "unresolved")
        self.assertEqual(duplicate["reason_code"], ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value)

    def test_dispatch_without_run_id_fails_closed_for_incomplete_inventory_or_permission_error(self):
        incomplete = self._dispatch_without_run_id_case([], total_count=1001)
        self.assertEqual(incomplete["status"], "unresolved")
        self.assertIn("bounded 1,000-run", incomplete["reason"])
        forbidden = self._dispatch_without_run_id_case([], total_count=0, run_status=403)
        self.assertEqual(forbidden["status"], "unresolved")
        self.assertEqual(forbidden["reason_code"], ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value)

    def test_dispatch_without_run_id_fails_closed_when_inventory_changes_during_readback(self):
        repository = "mojtaba-arvin/wardrobecommerceforge"
        request_id = "bootstrap-init-dispatch-wardrobecommerceforge-20261225-02"
        params = {"workflow": "initialize-template.yml", "ref": "main", "inputs": {},
                  "request_id_input": "gateway_request_id"}
        request = SimpleNamespace(repository=repository, operation="workflow.dispatch", params=params)
        record = {"request_id": request_id, "request_digest": "e" * 64,
                  "repository": repository, "operation": "workflow.dispatch",
                  "terminal_at": "2000-01-01T00:00:00Z"}
        result = {"status": "RESULT_UNCONFIRMED", "payload": {
            "operation": "workflow.dispatch", "repository": repository, "request_id": request_id,
            "data": {"request_id": request_id}, "mutation_evidence": [],
        }}
        runs_path = "/repos/mojtaba-arvin/wardrobecommerceforge/actions/workflows/456/runs?event=workflow_dispatch&per_page=100&page=1"
        calls = {"runs": 0}
        def read_public(repo, path):
            if path == f"/repos/{repository}":
                return 200, {"private": False, "default_branch": "main"}
            if path == "/repos/mojtaba-arvin/wardrobecommerceforge/actions/workflows/initialize-template.yml":
                return 200, {"id": 456, "path": ".github/workflows/initialize-template.yml"}
            if path == runs_path:
                calls["runs"] += 1
                ids = [1] if calls["runs"] == 1 else [2]
                return 200, {"total_count": 1, "workflow_runs": [{"id": ids[0]}]}
            raise AssertionError(path)
        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "unresolved")
        self.assertEqual(decision["reason_code"], ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value)
        self.assertIn("changed during verification", decision["reason"])

    def test_exact_workflow_dispatch_run_success_resolves_completed(self):
        repository = "mojtaba-arvin/ghif"
        request_id = "gateway-20261224-ghif-issue433-linux-baseline-rerun-02"
        request = SimpleNamespace(repository=repository, operation="workflow.dispatch", params={})
        record = {
            "request_id": request_id,
            "request_digest": "d" * 64,
            "repository": repository,
            "operation": "workflow.dispatch",
            "terminal_status": "RESULT_UNCONFIRMED",
        }
        result = {
            "status": "RESULT_UNCONFIRMED",
            "payload": {
                "operation": "workflow.dispatch",
                "repository": repository,
                "request_id": request_id,
                "data": {
                    "request_id": request_id,
                    "run_id": 51438726286,
                    "run_url": f"https://github.com/{repository}/actions/runs/51438726286",
                    "workflow_id": 456327140,
                    "workflow_path": ".github/workflows/local-product-e2e.yml",
                    "target_ref": "main",
                },
                "mutation_evidence": [{"accepted": True, "method": "POST", "outcome": "accepted"}],
            },
        }
        run = {
            "id": 51438726286,
            "workflow_id": 456327140,
            "path": ".github/workflows/local-product-e2e.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "name": f"Local product E2E / {request_id}",
            "status": "completed",
            "conclusion": "success",
        }

        def read_public(repo, path):
            if path == f"/repos/{repository}":
                return 200, {"private": False, "default_branch": "main"}
            if path == f"/repos/{repository}/actions/runs/51438726286":
                return 200, run
            raise AssertionError(path)

        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["resolution"], "dispatch_confirmed")
        self.assertEqual(decision["reason_code"], ReasonCode.DISPATCH_CONFIRMED.value)
        self.assertEqual(decision["close_reason"], "completed")
        self.assertEqual(decision["evidence"]["exact_run_inventory"].split(":")[0], "51438726286")

    def test_resolution_notice_retains_terminal_mutation_evidence(self):
        record = {
            "request_id": "dispatch-1",
            "request_digest": "a" * 64,
            "repository": "mojtaba-arvin/ghif",
            "operation": "workflow.dispatch",
            "terminal_result_run": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/99",
        }
        result = {
            "status": "RESULT_UNCONFIRMED",
            "payload": {
                "operation": "workflow.dispatch",
                "mutation_evidence": [{"method": "POST", "accepted": True, "path": "/actions/workflows/check.yml/dispatches"}],
            },
        }
        diagnosis = {
            "status": "resolved",
            "evidence": {"exact_run_inventory": "99:34:check.yml:completed:success"},
        }
        notice = build_reconciliation_notice(
            14359, record, "mojtaba-arvin", "2026-12-24T05:00:00Z",
            result=result, diagnosis=diagnosis,
        )
        self.assertEqual(notice["evidence"]["mutation_count"], 1)
        self.assertEqual(len(notice["evidence"]["mutation_evidence_sha256"]), 64)
        self.assertTrue(notice["evidence_complete"])
        self.assertEqual(notice["missing_evidence"], [])

    def test_exact_mutating_workflow_dispatch_resolves_when_run_is_correlated_regardless_of_target_state(self):
        repository = "mojtaba-arvin/github-agent-gateway"
        request_id = "gateway-branch-cleanup-batch-20261223-006"
        request = SimpleNamespace(repository=repository, operation="workflow.dispatch", params={})
        record = {"request_id": request_id, "request_digest": "b" * 64,
                  "repository": repository, "operation": "workflow.dispatch"}
        result = {"status": "result_unconfirmed", "payload": {
            "operation": "workflow.dispatch", "repository": repository, "request_id": request_id,
            "data": {"request_id": request_id, "run_id": 123, "run_url": f"https://github.com/{repository}/actions/runs/123",
                "workflow_id": 55, "workflow_path": ".github/workflows/gateway-branch-cleanup-batch.yml",
                "target_ref": "main"},
        }}
        states = [
            ("queued", None),
            ("in_progress", None),
            ("completed", "success"),
            ("completed", "failure"),
            ("completed", "cancelled"),
        ]
        for status, conclusion in states:
            with self.subTest(status=status, conclusion=conclusion):
                run = {"id": 123, "workflow_id": 55, "path": ".github/workflows/gateway-branch-cleanup-batch.yml",
                       "event": "workflow_dispatch", "head_branch": "main",
                       "name": f"Gateway batch cleanup / {request_id}", "status": status, "conclusion": conclusion}
                def read_public(repo, path):
                    if path == f"/repos/{repository}":
                        return 200, {"private": False, "default_branch": "main"}
                    return 200, run
                decision = diagnose_read_only(request, record, result, read_public)
                self.assertEqual(decision["status"], "resolved")
                self.assertEqual(decision["reason_code"], ReasonCode.DISPATCH_CONFIRMED.value)
                self.assertEqual(decision["resolution"], "dispatch_confirmed")
                self.assertEqual(decision["close_reason"], "completed")
                self.assertEqual(decision["evidence"]["status"], status)
                self.assertEqual(decision["evidence"]["conclusion"], conclusion)

    def test_initial_bootstrap_preview_exception_with_explicit_no_write_resolves(self):
        repository = "mojtaba-arvin/agent-native"
        request = SimpleNamespace(
            repository=repository,
            operation="bootstrap.adoption",
            params={"operation": "preview"},
        )
        record = {
            "request_id": "bootstrap-preview-failure-1",
            "request_digest": "a" * 64,
            "repository": repository,
            "operation": "bootstrap.adoption",
            "mutation_count": 0,
            "mutation_evidence_sha256": "",
        }
        result = {
            "status": "error",
            "payload": {
                "operation": "bootstrap.adoption",
                "repository": repository,
                "data": {
                    "adoption_status": "PREVIEW_FAILED",
                    "stage": "bootstrap_preview",
                    "retryable": False,
                    "writes_performed": False,
                },
                "mutation_evidence": [],
            },
        }

        def unexpected_read(*_args):
            raise AssertionError("a read-only Preview exception with zero mutation evidence needs no target mutation probe")

        decision = diagnose_read_only(request, record, result, unexpected_read)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], "NO_REACHABLE_CHANGE")
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertEqual(decision["close_reason"], "completed")
        self.assertEqual(decision["evidence"]["mutation_count"], 0)

    def test_blocked_self_adoption_preview_with_explicit_no_writes_resolves(self):
        repository = "mojtaba-arvin/github-repository-bootstrap"
        request = SimpleNamespace(
            repository=repository,
            operation="bootstrap.self_adoption",
            params={"operation": "preview"},
        )
        record = {
            "request_id": "bootstrap-self-adoption-preview-blocked-1",
            "request_digest": "f" * 64,
            "repository": repository,
            "operation": "bootstrap.self_adoption",
            "mutation_count": 0,
            "mutation_evidence_sha256": "",
        }
        result = {
            "status": "error",
            "payload": {
                "operation": "bootstrap.self_adoption",
                "repository": repository,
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
            },
        }

        def unexpected_read(*_args):
            raise AssertionError("an explicit zero-write self-adoption Preview needs no target-side business read")

        decision = diagnose_read_only(request, record, result, unexpected_read)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["reason_code"], "NO_REACHABLE_CHANGE")
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertEqual(decision["close_reason"], "completed")
        self.assertEqual(decision["evidence"]["mutation_count"], 0)

    def test_blocked_self_adoption_preview_requires_complete_no_write_proof(self):
        repository = "mojtaba-arvin/github-repository-bootstrap"
        request = SimpleNamespace(
            repository=repository,
            operation="bootstrap.self_adoption",
            params={"operation": "preview"},
        )
        base = {
            "status": "error",
            "payload": {
                "operation": "bootstrap.self_adoption",
                "repository": repository,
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
            },
        }
        record = {
            "request_id": "bootstrap-self-adoption-preview-blocked-2",
            "request_digest": "e" * 64,
            "repository": repository,
            "operation": "bootstrap.self_adoption",
            "mutation_count": 0,
            "mutation_evidence_sha256": "",
        }

        def read_public(repo, path):
            if path == f"/repos/{repository}":
                return 200, {"private": False, "default_branch": "main"}
            raise AssertionError(f"unexpected read: {path}")

        variants = [
            (request, {**base, "payload": {**base["payload"], "data": {"result": {**base["payload"]["data"]["result"], "no_writes": False}}}}, record),
            (request, {**base, "payload": {**base["payload"], "data": {"result": {**base["payload"]["data"]["result"], "writes_performed": True}}}}, record),
            (request, {**base, "payload": {**base["payload"], "data": {"result": {**base["payload"]["data"]["result"], "operations": [{"kind": "write"}]}}}}, record),
            (request, {**base, "payload": {**base["payload"], "mutation_evidence": [{"accepted": True}]}}, record),
            (request, base, {**record, "mutation_count": 1}),
            (SimpleNamespace(repository=repository, operation="bootstrap.self_adoption", params={"operation": "apply"}), base, record),
        ]
        for candidate_request, candidate_result, candidate_record in variants:
            with self.subTest(candidate_request=candidate_request, candidate_result=candidate_result, candidate_record=candidate_record):
                decision = diagnose_read_only(candidate_request, candidate_record, candidate_result, read_public)
                self.assertEqual(decision["status"], "unresolved")
                self.assertFalse(decision.get("retry_authorized", False))

    def test_initial_bootstrap_preview_exception_requires_exact_read_only_no_write_proof(self):
        repository = "mojtaba-arvin/agent-native"
        request = SimpleNamespace(
            repository=repository,
            operation="bootstrap.adoption",
            params={"operation": "preview"},
        )
        base = {
            "status": "error",
            "payload": {
                "operation": "bootstrap.adoption",
                "repository": repository,
                "data": {
                    "adoption_status": "PREVIEW_FAILED",
                    "stage": "bootstrap_preview",
                    "retryable": False,
                    "writes_performed": False,
                },
                "mutation_evidence": [],
            },
        }
        record = {
            "request_id": "bootstrap-preview-failure-2",
            "request_digest": "b" * 64,
            "repository": repository,
            "operation": "bootstrap.adoption",
            "mutation_count": 0,
            "mutation_evidence_sha256": "",
        }
        variants = [
            (SimpleNamespace(repository=repository, operation="bootstrap.adoption", params={"operation": "apply"}), base, record),
            (request, {**base, "payload": {**base["payload"], "data": {**base["payload"]["data"], "retryable": True}}}, record),
            (request, {**base, "payload": {**base["payload"], "data": {**base["payload"]["data"], "writes_performed": True}}}, record),
            (request, base, {**record, "mutation_count": 1}),
            (request, {**base, "payload": {**base["payload"], "mutation_evidence": [{"accepted": True}]}}, record),
        ]
        for candidate_request, candidate_result, candidate_record in variants:
            with self.subTest(candidate_request=candidate_request, candidate_result=candidate_result, candidate_record=candidate_record):
                decision = diagnose_read_only(candidate_request, candidate_record, candidate_result, lambda *_: (200, {"private": False}))
                self.assertEqual(decision["status"], "unresolved")
                self.assertFalse(decision.get("retry_authorized", False))

    def test_bootstrap_existing_pr_conflict_with_explicit_zero_writes_resolves_not_planned(self):
        repository = "mojtaba-arvin/phdnews-md"
        request = SimpleNamespace(repository=repository, operation="bootstrap.adoption", params={})
        record = {"request_id": "bootstrap-preview-1", "request_digest": "c" * 64,
                  "repository": repository, "operation": "bootstrap.adoption"}
        result = {"status": "error", "payload": {
            "operation": "bootstrap.adoption", "repository": repository,
            "data": {"adoption_status": "BLOCKED_EXISTING_PR_MERGE_CONFLICT",
                "no_writes": True, "writes_performed": False,
                "destination_base_sha": "7" * 40, "plan": {"operation_count": 0}},
            "mutation_evidence": [],
        }}
        def unexpected_read(*_args):
            raise AssertionError("an explicit zero-write bootstrap preflight requires no target probe")
        decision = diagnose_read_only(request, record, result, unexpected_read)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertEqual(decision["close_reason"], "not_planned")

    def test_conflicting_preview_only_markers_resolve_when_no_apply_exists(self):
        repository = "mojtaba-arvin/phdnews-md"
        request = SimpleNamespace(repository=repository, operation="bootstrap.adoption", params={})
        record = {"request_id": "bootstrap-preview-2", "request_digest": "e" * 64,
            "repository": repository, "operation": "bootstrap.adoption",
            "reason": "queue marker history conflicts on immutable field preview_run",
            "attempt": 0, "dispatch_authorized": True, "mutation_count": 0}
        def unexpected_read(*_args):
            raise AssertionError("preview-only marker conflict must not probe or mutate the target")
        decision = diagnose_read_only(request, record, None, unexpected_read)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["resolution"], "no_target_mutation")
        self.assertEqual(decision["close_reason"], "not_planned")

    def test_result_parser_preserves_inline_mutation_evidence_without_json_block(self):
        from scripts.process_gateway_queue import parse_result
        body = "\n".join([
            "gateway-result:v1", "",
            "Request: release-request-1",
            "Request digest: " + "f" * 64,
            "Target repository: mojtaba-arvin/android-sim-call-recorder",
            "Status: RESULT_UNCONFIRMED",
            "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/99",
            'Mutation evidence: [{"method":"POST","path":"/git/refs","accepted":true,"http_status":201}]',
        ])
        parsed = parse_result(body)
        self.assertEqual(parsed["payload"]["mutation_evidence"][0]["http_status"], 201)

    def test_workflow_dispatch_run_identity_mismatch_stays_unresolved(self):
        repository = "mojtaba-arvin/ghif"
        request_id = "request-123"
        request = SimpleNamespace(repository=repository, operation="workflow.dispatch", params={})
        record = {"request_id": request_id, "request_digest": "d" * 64, "repository": repository}
        result = {"status": "result_unconfirmed", "payload": {
            "operation": "workflow.dispatch", "repository": repository, "request_id": request_id,
            "data": {"request_id": request_id, "run_id": 12,
                "run_url": f"https://github.com/{repository}/actions/runs/12",
                "workflow_id": 34, "workflow_path": ".github/workflows/check.yml", "target_ref": "main"},
        }}

        def read_public(repo, path):
            if path == f"/repos/{repository}":
                return 200, {"private": False, "default_branch": "main"}
            return 200, {"id": 99, "workflow_id": 34, "path": ".github/workflows/check.yml",
                "event": "workflow_dispatch", "head_branch": "main", "name": "unrelated",
                "status": "completed", "conclusion": "success"}

        decision = diagnose_read_only(request, record, result, read_public)
        self.assertEqual(decision["status"], "unresolved")
        self.assertEqual(decision["reason_code"], ReasonCode.UNMATCHED_WORKFLOW_DISPATCH.value)

    def test_update_branch_422_rejection_is_a_proven_noop(self):
        repository = "mojtaba-arvin/ios-sim-call-recorder"
        request = SimpleNamespace(repository=repository, operation="rest.pull_requests.update_branch",
                                  params={"pull_number": 315})
        record = {"request_id": "iossim-pr315-sync-20261224-01",
                  "request_digest": "8" * 64, "repository": repository,
                  "operation": "rest.pull_requests.update_branch"}
        result = {"status": "error", "payload": {
            "data": {"errors": [{"code": "UPDATE_REJECTED"}]},
            "mutation_evidence": [{
                "method": "PUT",
                "path": f"/repos/{repository}/pulls/315/update-branch",
                "http_status": 422,
                "accepted": False,
                "outcome": "rejected",
                "retry_safe": True,
            }],
        }}

        def unexpected_read(*_args):
            raise AssertionError("a definitive HTTP 422 rejection needs no target mutation")

        decision = diagnose_read_only(request, record, result, unexpected_read)
        self.assertEqual(decision["status"], "resolved")
        self.assertEqual(decision["resolution"], "no_reachable_change")
        self.assertEqual(decision["close_reason"], "not_planned")

if __name__ == "__main__":
    unittest.main()
