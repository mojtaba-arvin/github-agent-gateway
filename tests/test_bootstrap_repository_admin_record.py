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
from gateway.bootstrap_repository_admin_record import _manifest_commit_payload, _record_branch_name, _record_prs_path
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

    def test_manifest_commit_uses_verified_maintainer_identity(self):
        payload = _manifest_commit_payload("{\\n  \"repository\": \"example\"\\n}\\n", "a" * 40, "chore/issue-8245-repository-admin-evidence-1234567890abcdef")
        self.assertEqual(payload["author"], {"name": "Mojtaba Arvin", "email": "m.arvin@live.com"})
        self.assertEqual(payload["committer"], payload["author"])
        self.assertEqual(payload["sha"], "a" * 40)


if __name__ == "__main__":
    unittest.main()
