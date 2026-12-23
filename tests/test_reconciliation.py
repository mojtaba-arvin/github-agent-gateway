from __future__ import annotations

import unittest
from unittest.mock import patch

from scripts import process_gateway_queue as queue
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

    def test_manual_review_index_uses_one_idempotent_source_issue_notice(self):
        calls = []
        def fake_api(token, method, path, payload=None):
            calls.append((method, path, payload))
            if method == "POST" and path.endswith("/comments"):
                return {"id": 9001}, {}
            return {}, {}
        issue = {
            "number": 456,
            "user": {"id": 6056661, "login": "mojtaba-arvin"},
            "labels": [],
            "assignees": [],
        }
        record = dict(self.record)
        items = []
        comments = []
        with patch.object(queue, "api", side_effect=fake_api), patch.object(queue, "MANUAL_REVIEW_LABEL_READY", True), patch.object(queue, "METRICS", {}):
            queue.index_manual_review(
                "token", "owner", "gateway", "owner/gateway", "123", issue, record, items, comments
            )
            notice_calls = [call for call in calls if call[0] == "POST" and call[1].endswith("/comments")]
            self.assertEqual(len(notice_calls), 1)
            notice_body = notice_calls[0][2]["body"]
            self.assertIn("<!-- gateway-reconciliation-case:", notice_body)
            marker = notice_body.splitlines()[-1]
            comments.append({"id": 9001, "body": notice_body})
            issue["labels"] = [{"name": "gateway-reconciliation-required"}]
            issue["assignees"] = [{"login": "mojtaba-arvin"}]
            queue.index_manual_review(
                "token", "owner", "gateway", "owner/gateway", "123", issue, record, items, comments
            )
        notice_calls = [call for call in calls if call[0] == "POST" and call[1].endswith("/comments")]
        self.assertEqual(len(notice_calls), 1)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["reason_code"], "unknown_mutation_outcome")
        self.assertIn(marker, comments[0]["body"])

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
