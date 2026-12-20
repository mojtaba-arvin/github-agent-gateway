from __future__ import annotations

import hashlib
import unittest
from types import SimpleNamespace

from scripts.process_gateway_queue import admission_candidate_record


def request(
    *,
    request_id: str = "request-secret-id",
    repository: str = "Owner/Private-Repo",
    operation: str = "rest.pull_requests.update_branch",
    permissions: dict | None = None,
    params: dict | None = None,
    high_risk: bool = True,
    graphql_mutation: bool = False,
):
    return SimpleNamespace(
        request_id=request_id,
        repository=repository,
        operation=operation,
        permissions=permissions or {"contents": "write"},
        params=params or {},
        spec=SimpleNamespace(high_risk=high_risk, graphql_mutation=graphql_mutation),
    )


class AdmissionCandidateExportTests(unittest.TestCase):
    def setUp(self):
        self.record = {
            "queued_at": "2026-12-20T01:00:00Z",
            "retry_at": "2026-12-20T01:05:00Z",
        }
        self.issue = {"created_at": "2026-12-20T00:59:00Z"}
        self.now = 1_798_000_000

    def test_candidate_hashes_request_and_casefolded_target_identity(self):
        first = admission_candidate_record(request(), self.record, self.issue, self.now)
        second = admission_candidate_record(
            request(repository="owner/private-repo"), self.record, self.issue, self.now,
        )
        expected_target = "sha256:" + hashlib.sha256(
            "owner/private-repo".encode("utf-8")
        ).hexdigest()
        self.assertEqual(first["target_id"], expected_target)
        self.assertEqual(first["target_id"], second["target_id"])
        self.assertEqual(
            first["request_id"],
            hashlib.sha256("request-secret-id".encode("utf-8")).hexdigest(),
        )
        rendered = str(first)
        self.assertNotIn("Owner/Private-Repo", rendered)
        self.assertNotIn("request-secret-id", rendered)
        self.assertEqual(first["operation_variant"], "default")

    def test_bootstrap_apply_and_graphql_mutation_flags_come_from_validated_spec(self):
        apply = admission_candidate_record(
            request(
                operation="bootstrap.adoption",
                params={"operation": "template_update_apply"},
                permissions={"contents": "write", "pull_requests": "write"},
                high_risk=True,
            ),
            self.record, self.issue, self.now,
        )
        graphql = admission_candidate_record(
            request(
                operation="graphql.request",
                permissions={"issues": "write"},
                high_risk=True,
                graphql_mutation=True,
            ),
            self.record, self.issue, self.now,
        )
        self.assertTrue(apply["is_apply"])
        self.assertTrue(apply["mutates_target"])
        self.assertEqual(apply["operation_variant"], "template_update_apply")
        self.assertTrue(graphql["graphql_mutation"])
        self.assertEqual(graphql["operation_variant"], "mutation")
        self.assertFalse(graphql["is_apply"])

    def test_read_only_repository_admin_audit_is_not_marked_as_target_mutation(self):
        audit = admission_candidate_record(
            request(
                operation="bootstrap.adoption",
                params={"operation": "repository_admin_audit"},
                permissions={"contents": "write", "pull_requests": "read"},
                high_risk=False,
            ),
            self.record, self.issue, self.now,
        )
        self.assertFalse(audit["mutates_target"])
        self.assertEqual(audit["operation_variant"], "repository_admin_audit")
        self.assertFalse(audit["is_apply"])

    def test_active_request_has_no_due_time(self):
        active = admission_candidate_record(
            request(), self.record, self.issue, self.now, active=True,
        )
        self.assertEqual(active["due_at_epoch"], 0)

    def test_invalid_timestamps_fail_closed(self):
        invalid = admission_candidate_record(
            request(), {"queued_at": "not-a-time"}, self.issue, self.now,
        )
        self.assertIsNone(invalid)


if __name__ == "__main__":
    unittest.main()
