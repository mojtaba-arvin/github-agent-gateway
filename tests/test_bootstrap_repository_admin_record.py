from __future__ import annotations

import hashlib
import json
import unittest

from gateway.api_contract import (
    BOOTSTRAP_REPOSITORY_ADMIN_SOURCE_COMMIT,
    MARKER,
    parse_request,
    required_permissions_for_request,
)
from gateway.bootstrap_repository_admin_record import (
    _manifest_commit_payload, _record_branch_name, _record_pr_body, _record_prs_path,
    _validate_tracking_issue,
)
from gateway.task import TaskError


class RepositoryAdminRecordContractTests(unittest.TestCase):
    def request_body(self, params):
        return MARKER + "\n" + json.dumps({
            "schema_version": 1,
            "request_id": "gateway-20261218-record-0001",
            "operation": "bootstrap.adoption",
            "target": {"repository": "mojtaba-arvin/resilient-delivery"},
            "params": params,
        })

    def valid_params(self):
        return {
            "contract_version": 1,
            "operation": "repository_admin_record",
            "source_commit": BOOTSTRAP_REPOSITORY_ADMIN_SOURCE_COMMIT,
            "merged_pr_number": 259,
            "merge_sha": "a" * 40,
            "destination_base_sha": "b" * 40,
            "audit_issue_number": 8377,
            "audit_request_id": "gateway-20261218-audit-retry2-resilient-delivery",
            "audit_idempotency_key": "c" * 64,
            "idempotency_key": "repository-admin-record-v1:" + hashlib.sha256(
                ("mojtaba-arvin/resilient-delivery|" + "a" * 40 + "|" + "c" * 64 + "|gateway-20261218-record-0001").encode()
            ).hexdigest(),
        }

    def test_record_mode_uses_exact_minimum_target_permissions(self):
        request = parse_request(self.request_body(self.valid_params()))
        self.assertEqual(required_permissions_for_request(request), {
            "contents": "write",
            "pull_requests": "write",
            "administration": "read",
        })


    def test_record_mode_accepts_prior_gh024_only_with_explicit_same_issue_authorization(self):
        params = self.valid_params()
        params["gh024_issue_number"] = 8081
        params["authorization_issue_number"] = 8081
        request = parse_request(self.request_body(params))
        self.assertEqual(required_permissions_for_request(request), {
            "contents": "write", "pull_requests": "write", "administration": "read",
        })

    def test_record_mode_rejects_unpaired_gh024_authorization(self):
        params = self.valid_params()
        params["gh024_issue_number"] = 8081
        with self.assertRaises(TaskError):
            parse_request(self.request_body(params))

    def test_record_mode_rejects_unpinned_bootstrap_source(self):
        params = self.valid_params()
        params["source_commit"] = "d" * 40
        with self.assertRaises(TaskError):
            parse_request(self.request_body(params))

    def test_record_mode_rejects_missing_exact_audit_binding(self):
        params = self.valid_params()
        del params["audit_idempotency_key"]
        with self.assertRaises(TaskError):
            parse_request(self.request_body(params))

    def test_record_mode_rejects_invalid_default_branch_sha(self):
        params = self.valid_params()
        params["destination_base_sha"] = "not-a-sha"
        with self.assertRaises(TaskError):
            parse_request(self.request_body(params))

    def test_record_mode_rejects_non_deterministic_idempotency_key(self):
        params = self.valid_params()
        params["idempotency_key"] = "repository-admin-record-v1:" + "d" * 64
        with self.assertRaises(TaskError):
            parse_request(self.request_body(params))

    def test_record_mode_schema_requires_the_bound_idempotency_key(self):
        from pathlib import Path
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "gateway-request-v1.schema.json").read_text())
        adoption = next(item for item in schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.adoption")
        record = next(item for item in adoption["then"]["properties"]["params"]["oneOf"] if item.get("properties", {}).get("operation", {}).get("const") == "repository_admin_record")
        self.assertIn("idempotency_key", record["required"])
        self.assertEqual(record["properties"]["idempotency_key"]["pattern"], "^repository-admin-record-v1:[0-9a-f]{64}$")

    def test_existing_record_pr_lookup_is_head_filtered_and_bounded(self):
        path = _record_prs_path(
            "mojtaba-arvin/resilient-delivery",
            "chore/issue-8245-repository-admin-evidence-1234567890abcdef",
            "main",
        )
        self.assertIn("head=mojtaba-arvin%3Achore%2Fissue-8245-repository-admin-evidence-1234567890abcdef", path)
        self.assertIn("base=main", path)
        self.assertIn("per_page=10", path)

    def test_record_branch_is_bound_to_request_idempotency_key(self):
        first = _record_branch_name("mojtaba-arvin/resilient-delivery", "a" * 40, "repository-admin-record-v1:" + "1" * 64)
        second = _record_branch_name("mojtaba-arvin/resilient-delivery", "a" * 40, "repository-admin-record-v1:" + "2" * 64)
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("chore/issue-8245-repository-admin-evidence-"))

    def test_record_branch_uses_canonical_target_issue_when_tracking_issue_is_supplied(self):
        branch = _record_branch_name(
            "mojtaba-arvin/wardrobecommerceforge", "a" * 40,
            "repository-admin-record-v1:" + "1" * 64, 432,
        )
        self.assertEqual(branch, "chore/issue-432")

    def test_record_branch_rejects_invalid_tracking_issue_number(self):
        for value in (0, -1, "432", True):
            with self.subTest(value=value):
                with self.assertRaises(TaskError):
                    _record_branch_name("mojtaba-arvin/wardrobecommerceforge", "a" * 40, "key", value)

    def test_tracking_issue_must_be_open_chore_issue_not_a_pull_request(self):
        class IssueClient:
            def __init__(self, issue):
                self.issue = issue
                self.path = None

            def get(self, path):
                self.path = path
                return self.issue

        valid = IssueClient({"number": 432, "state": "open", "title": "chore(repository-admin): record verified audit evidence"})
        _validate_tracking_issue(valid, "/repos/mojtaba-arvin/wardrobecommerceforge", 432)
        self.assertEqual(valid.path, "/repos/mojtaba-arvin/wardrobecommerceforge/issues/432")

        invalid_issues = (
            {"number": 432, "state": "closed", "title": "chore(repository-admin): record verified audit evidence"},
            {"number": 432, "state": "open", "title": "chore(repository-admin): record verified audit evidence", "pull_request": {}},
            {"number": 432, "state": "open", "title": "feat: unrelated work"},
        )
        for issue in invalid_issues:
            with self.subTest(issue=issue):
                with self.assertRaises(TaskError):
                    _validate_tracking_issue(IssueClient(issue), "/repos/mojtaba-arvin/wardrobecommerceforge", 432)

    def test_record_pr_body_closes_the_target_tracking_issue(self):
        body = _record_pr_body("Gateway-Repository-Admin-Record: example", 17944, 432)
        self.assertIn("Closes #432", body)
        self.assertNotIn("Related to #432", body)
        self.assertIn("issues/17944", body)

    def test_tracking_issue_uses_canonical_issue_linked_branch(self):
        branch = _record_branch_name(
            "mojtaba-arvin/resilient-delivery", "a" * 40,
            "repository-admin-record-v1:" + "1" * 64, tracking_issue_number=37,
        )
        self.assertEqual(branch, "chore/issue-37")

    def test_tracking_issue_validation_reads_exact_target_and_requires_open_chore_issue(self):
        class FakeClient:
            def __init__(self, issue):
                self.issue = issue
                self.paths = []

            def get(self, path):
                self.paths.append(path)
                return self.issue

        valid = FakeClient({"number": 37, "state": "open", "title": "chore(repository-admin): record audit evidence"})
        _validate_tracking_issue(valid, "/repos/mojtaba-arvin/resilient-delivery", 37)
        self.assertEqual(valid.paths, ["/repos/mojtaba-arvin/resilient-delivery/issues/37"])

        invalid_issues = (
            {"number": 37, "state": "closed", "title": "chore(repository-admin): record audit evidence"},
            {"number": 37, "state": "open", "title": "feat: unrelated change"},
            {"number": 37, "state": "open", "title": "chore(repository-admin): pull request", "pull_request": {"url": "https://api.github.com/pulls/37"}},
        )
        for issue in invalid_issues:
            with self.subTest(issue=issue):
                with self.assertRaises(TaskError):
                    _validate_tracking_issue(FakeClient(issue), "/repos/mojtaba-arvin/resilient-delivery", 37)

    def test_tracking_issue_validation_rejects_non_positive_and_boolean_numbers(self):
        class FakeClient:
            def get(self, path):
                raise AssertionError("invalid issue number must fail before target API access")

        for number in (0, -1, True, "37"):
            with self.subTest(number=number):
                with self.assertRaises(TaskError):
                    _validate_tracking_issue(FakeClient(), "/repos/mojtaba-arvin/resilient-delivery", number)

    def test_record_pr_body_closes_the_exact_tracking_issue(self):
        body = _record_pr_body(
            "Gateway-Repository-Admin-Record: mojtaba-arvin/resilient-delivery:" + "a" * 40 + ":" + "b" * 64,
            8377,
            tracking_issue_number=37,
        )
        self.assertIn("Audit issue: https://github.com/mojtaba-arvin/github-agent-gateway/issues/8377", body)
        self.assertTrue(body.rstrip().endswith("Closes #37"))

    def test_record_branch_keeps_legacy_deterministic_name_without_tracking_issue(self):
        branch = _record_branch_name(
            "mojtaba-arvin/resilient-delivery", "a" * 40,
            "repository-admin-record-v1:" + "1" * 64,
        )
        self.assertTrue(branch.startswith("chore/issue-8245-repository-admin-evidence-"))

    def test_manifest_commit_uses_verified_maintainer_identity(self):
        payload = _manifest_commit_payload("{\\n  \"repository\": \"example\"\\n}\\n", "a" * 40, "chore/issue-8245-repository-admin-evidence-1234567890abcdef")
        self.assertEqual(payload["author"], {"name": "Mojtaba Arvin", "email": "m.arvin@live.com"})
        self.assertEqual(payload["committer"], payload["author"])
        self.assertEqual(payload["sha"], "a" * 40)


if __name__ == "__main__":
    unittest.main()
