import unittest

from scripts.process_gateway_queue import METRICS, add_manual_review, manual_review_report

from gateway.reconciliation import (
    ReconciliationReason,
    classify_reconciliation_reason,
    reconciliation_reason_metadata,
)


class ReconciliationReasonTaxonomyTests(unittest.TestCase):
    def test_issue_13692_is_typed_as_source_admission_identity_mismatch(self):
        record = {
            "request_id": "gateway-20261223-d2d-cleanup-03",
            "request_digest": "d" * 64,
            "failure_code": "REQUEST_IDENTITY_MISMATCH",
            "reason": "request ID, digest, or target repository differs from the immutable admission record",
        }
        self.assertEqual(
            classify_reconciliation_reason(record),
            ReconciliationReason.SOURCE_ADMISSION_IDENTITY_MISMATCH,
        )
        metadata = reconciliation_reason_metadata(record)
        self.assertIn("expected_observed_identity", metadata["evidence_missing"])

    def test_issue_13697_transport_readback_is_not_mistaken_for_semantic_success(self):
        record = {
            "request_id": "openielts-enable-immutable-releases-20261223-001",
            "request_digest": "6b0f23a3a92dc3632c1e4ca62496cd9c17bde1c6fbc8ca3636521659105810bd",
            "status": "RESULT_UNCONFIRMED",
            "terminal_result_payload": {
                "status": "RESULT_UNCONFIRMED",
                "operation": "rest.request",
                "mutation_evidence": [{
                    "accepted": True,
                    "method": "PUT",
                    "path": "repos/mojtaba-arvin/open-ielts-strategy/immutable-releases",
                    "http_status": 204,
                    "readbacks": [{
                        "observation": "read",
                        "http_status": 200,
                        "response_sha256": "f" * 64,
                    }],
                }],
            },
        }
        self.assertEqual(
            classify_reconciliation_reason(record),
            ReconciliationReason.UNKNOWN_MUTATION_OUTCOME,
        )
        metadata = reconciliation_reason_metadata(record)
        self.assertIn("semantic_postcondition_readback", metadata["evidence_missing"])

    def test_issue_13553_blob_only_partial_write_has_no_reachable_repository_change(self):
        evidence = [{
            "accepted": True,
            "method": "POST",
            "path": "repos/mojtaba-arvin/video-service/git/blobs",
            "http_status": 201,
        } for _ in range(9)]
        record = {
            "request_id": "bootstrap-025-apply-video-service-20261223-01",
            "request_digest": "0" * 64,
            "status": "manual_review",
            "terminal_result_payload": {
                "status": "partial",
                "operation": "bootstrap.adoption",
                "data": {"adoption_status": "PARTIAL", "writes_may_have_occurred": True},
                "mutation_evidence": evidence,
            },
        }
        self.assertEqual(
            classify_reconciliation_reason(record),
            ReconciliationReason.NO_REACHABLE_CHANGE,
        )
        self.assertEqual(reconciliation_reason_metadata(record)["evidence_missing"], [])

    def test_unknown_mutation_evidence_prevents_blob_only_no_reachable_classification(self):
        record = {
            "request_id": "gateway-blob-plus-unknown-ref",
            "request_digest": "b" * 64,
            "status": "partial",
            "terminal_result_payload": {
                "status": "partial",
                "data": {"adoption_status": "PARTIAL"},
                "mutation_evidence": [
                    {"accepted": True, "outcome": "accepted", "path": "repos/o/r/git/blobs"},
                    {"accepted": None, "outcome": "unknown", "path": "repos/o/r/git/refs"},
                ],
            },
        }
        self.assertEqual(
            classify_reconciliation_reason(record),
            ReconciliationReason.UNKNOWN_MUTATION_OUTCOME,
        )
        self.assertIn(
            "semantic_postcondition_readback",
            reconciliation_reason_metadata(record)["evidence_missing"],
        )

    def test_explicitly_rejected_mutations_prove_no_reachable_change(self):
        record = {
            "request_id": "gateway-rejected-before-acceptance",
            "request_digest": "c" * 64,
            "status": "partial",
            "terminal_result_payload": {
                "status": "partial",
                "mutation_evidence": [{
                    "accepted": False,
                    "outcome": "rejected",
                    "path": "repos/o/r/git/refs",
                }],
            },
        }
        self.assertEqual(
            classify_reconciliation_reason(record),
            ReconciliationReason.NO_REACHABLE_CHANGE,
        )
        self.assertEqual(reconciliation_reason_metadata(record)["evidence_missing"], [])

    def test_partial_reachable_ref_write_is_not_classified_as_blob_only(self):
        record = {
            "request_id": "gateway-partial-ref-write",
            "request_digest": "a" * 64,
            "status": "partial",
            "terminal_result_payload": {
                "status": "partial",
                "data": {"adoption_status": "PARTIAL"},
                "mutation_evidence": [
                    {"accepted": True, "path": "repos/o/r/git/blobs"},
                    {"accepted": True, "path": "repos/o/r/git/refs"},
                ],
            },
        }
        self.assertEqual(
            classify_reconciliation_reason(record),
            ReconciliationReason.REACHABLE_PARTIAL_WRITE,
        )
        self.assertIn(
            "target_state_readback",
            reconciliation_reason_metadata(record)["evidence_missing"],
        )

    def test_manual_review_index_reports_reason_code_and_counts_each_issue_once(self):
        had_previous = "reconciliation_reason_counts" in METRICS
        previous = METRICS.get("reconciliation_reason_counts")
        METRICS["reconciliation_reason_counts"] = 0
        try:
            record = {
                "request_id": "gateway-identity-mismatch",
                "request_digest": "d" * 64,
                "failure_code": "REQUEST_IDENTITY_MISMATCH",
                "reason": "request identity differs",
            }
            items = []
            issue = {"number": 13692}
            add_manual_review(items, issue, record)
            add_manual_review(items, issue, record)
            report = manual_review_report(items)
            self.assertIn("SOURCE_ADMISSION_IDENTITY_MISMATCH", report[2])
            self.assertEqual(METRICS["reconciliation_reason_counts"], {
                "SOURCE_ADMISSION_IDENTITY_MISMATCH": 1,
            })
        finally:
            if had_previous:
                METRICS["reconciliation_reason_counts"] = previous
            else:
                METRICS.pop("reconciliation_reason_counts", None)

    def test_unknown_or_incomplete_evidence_fails_closed(self):
        self.assertEqual(
            classify_reconciliation_reason({"status": "manual_review"}),
            ReconciliationReason.UNKNOWN_MUTATION_OUTCOME,
        )
        metadata = reconciliation_reason_metadata({"status": "manual_review"})
        self.assertIn("mutation_evidence", metadata["evidence_missing"])
        self.assertIn("semantic_postcondition_readback", metadata["evidence_missing"])


if __name__ == "__main__":
    unittest.main()
