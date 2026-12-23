from __future__ import annotations

import unittest

from gateway.reconciliation import (
    ReconciliationReason,
    build_reconciliation_case,
    classify_reconciliation_reason,
    reconciliation_comment_marker,
    record_reconciliation_case_metrics,
    record_reconciliation_resolution_metrics,
)


class ReconciliationTaxonomyTests(unittest.TestCase):
    def setUp(self):
        self.issue = {
            "number": 456,
            "user": {"id": 6056661, "login": "mojtaba-arvin"},
        }
        self.record = {
            "request_id": "gateway-request-456",
            "request_digest": "a" * 64,
            "repository": "owner/target",
            "operation": "workflow.dispatch",
            "actor_id": 6056661,
            "reconciliation_failure_code": "RESULT_UNCONFIRMED",
            "terminal_result_run": "https://github.com/owner/gateway/actions/runs/99",
            "mutation_evidence_sha256": "b" * 64,
            "reconciliation_owner": "mojtaba-arvin",
            "reconciliation_created_at": "2026-12-23T12:00:00Z",
            "reconciliation_due_at": "2026-12-23T13:00:00Z",
        }

    def test_reason_codes_are_typed_and_unknown_codes_fail_closed(self):
        self.assertEqual(
            classify_reconciliation_reason("RESULT_UNCONFIRMED", self.record),
            ReconciliationReason.UNKNOWN_MUTATION_OUTCOME,
        )
        self.assertEqual(
            classify_reconciliation_reason("SOURCE_IDENTITY_MISMATCH", self.record),
            ReconciliationReason.SOURCE_IDENTITY_MISMATCH,
        )
        self.assertEqual(
            classify_reconciliation_reason("unrecognized-error", self.record),
            ReconciliationReason.OPERATIONAL_STATE_UNCERTAIN,
        )

    def test_case_id_is_stable_and_bound_to_immutable_request_and_reason(self):
        first = build_reconciliation_case("owner/gateway", self.issue, self.record)
        second = build_reconciliation_case("owner/gateway", self.issue, self.record)
        changed = build_reconciliation_case(
            "owner/gateway", self.issue, {**self.record, "request_digest": "c" * 64}
        )
        self.assertEqual(first["case_id"], second["case_id"])
        self.assertNotEqual(first["case_id"], changed["case_id"])
        self.assertEqual(first["reason_code"], "unknown_mutation_outcome")
        self.assertEqual(first["evidence_sha256"], second["evidence_sha256"])

    def test_incomplete_reason_evidence_is_explicit_and_never_silently_downgraded(self):
        record = {**self.record, "terminal_result_run": ""}
        case = build_reconciliation_case("owner/gateway", self.issue, record)
        self.assertEqual(case["reason_code"], "unknown_mutation_outcome")
        self.assertFalse(case["evidence_complete"])
        self.assertIn("workflow_run", case["missing_evidence"])

    def test_reconciliation_comment_marker_is_stable_and_validated(self):
        case = build_reconciliation_case("owner/gateway", self.issue, self.record)
        marker = reconciliation_comment_marker(case["case_id"])
        self.assertEqual(marker, reconciliation_comment_marker(case["case_id"]))
        with self.assertRaises(ValueError):
            reconciliation_comment_marker("not-a-case-id")

    def test_case_metrics_count_unique_creation_and_suppress_duplicates(self):
        case = build_reconciliation_case("owner/gateway", self.issue, self.record)
        metrics = {}
        record_reconciliation_case_metrics(metrics, case, created=True)
        record_reconciliation_case_metrics(metrics, case, created=False, duplicate_suppressed=True)
        self.assertEqual(metrics["reconciliation_cases_created"], 1)
        self.assertEqual(metrics["reconciliation_cases_by_reason"]["unknown_mutation_outcome"], 1)
        self.assertEqual(metrics["reconciliation_owner_notifications"], 1)
        self.assertEqual(metrics["reconciliation_duplicate_events_suppressed"], 1)

    def test_resolution_metrics_track_outcomes_and_false_positives(self):
        metrics = {}
        record_reconciliation_resolution_metrics(
            metrics, "unknown_mutation_outcome", "verified_no_reachable_change", false_positive=True
        )
        self.assertEqual(metrics["reconciliation_resolutions_by_outcome"]["verified_no_reachable_change"], 1)
        self.assertEqual(metrics["reconciliation_resolutions_by_reason"]["unknown_mutation_outcome"], 1)
        self.assertEqual(metrics["reconciliation_false_positive_count"], 1)


if __name__ == "__main__":
    unittest.main()
