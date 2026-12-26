from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from scripts import bootstrap_consumer_rollout_report as report


SOURCE_COMMIT = "944e2a687ca46dd47eab3f801056e1f9c04024bc"


def ready_record(repository: str = "example/consumer") -> dict:
    record = report.new_target_record(repository, "schema_v2")
    report.update_target_record(
        record,
        status="preview_ready",
        stage="preview",
        preview_data={
            "changed_paths": ["managed-one", "managed-two"],
            "destination_base_sha": "a" * 40,
            "plan_digest": "b" * 64,
            "idempotency_key": "bootstrap-template-update-v1:" + "c" * 64,
            "no_writes": True,
            "writes_performed": False,
        },
    )
    return record


def build_report(records: list[dict], *, mode: str = "preview", counts: dict | None = None) -> dict:
    if counts is None:
        counts = {"eligible": len(records), "legacy": 0}
    return report.build_report(
        request_id="test-request-123",
        run_id="12345",
        run_attempt="1",
        mode=mode,
        scope_expanded=True,
        inventory_complete=True,
        classification="CONSUMER_PROTOCOL_SCHEMA_MIGRATION",
        version="1.1.3",
        source_commit=SOURCE_COMMIT,
        counts=counts,
        records=records,
    )


class BootstrapConsumerRolloutReportTests(unittest.TestCase):
    def test_target_identifier_is_deterministic_and_casefolded(self):
        first = report.target_identifier("Example/Consumer")
        second = report.target_identifier("example/consumer")
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

    def test_target_identifier_rejects_invalid_repository_identity(self):
        with self.assertRaises(report.ReportError):
            report.target_identifier("not-a-repository")

    def test_diagnostic_redacts_identity_urls_paths_and_credentials(self):
        raw = (
            "preview:ValueError:BOOTSTRAP_UNEXPECTED_EXCEPTION | "
            "category=INTERNAL_ERROR | reported_stage=template_update_preview | "
            "summary=GET https://api.github.com/repos/mojtaba-arvin/private-repo/"
            ".github/workflows/secret.yml?token=ghp_supersecret user=person@example.com"
        )
        safe = report.sanitize_diagnostic(raw)
        for forbidden in (
            "mojtaba-arvin/private-repo",
            "https://api.github.com",
            ".github/workflows/secret.yml",
            "ghp_supersecret",
            "person@example.com",
        ):
            self.assertNotIn(forbidden, safe)

    def test_diagnostic_fields_preserve_exception_class_code_and_category(self):
        fields = report.diagnostic_fields(
            "BOOTSTRAP_UNEXPECTED_EXCEPTION | category=INTERNAL_ERROR | "
            "reported_stage=template_update_preview | "
            "summary=Bootstrap Preview failed unexpectedly (ValueError: GitHub request failed)",
            stage="preview",
        )
        self.assertEqual(fields["error_class"], "ValueError")
        self.assertEqual(fields["diagnostic_code"], "BOOTSTRAP_UNEXPECTED_EXCEPTION")
        self.assertEqual(fields["diagnostic_category"], "INTERNAL_ERROR")
        self.assertEqual(fields["diagnostic_stage"], "template_update_preview")

    def test_preview_record_counts_conflicts_without_exposing_paths(self):
        record = report.new_target_record("example/consumer", "schema_v2")
        report.update_target_record(
            record,
            status="deferred",
            stage="preview",
            preview_data={
                "conflicts": [{"path": "private/one"}, {"path": "private/two"}],
                "writes_performed": False,
            },
        )
        self.assertEqual(record["changed_path_count"], 2)
        self.assertTrue(record["no_writes"])
        self.assertNotIn("conflicts", record)
        self.assertNotIn("private/one", json.dumps(record))

    def test_preview_report_rejects_terminal_pull_request_identifiers(self):
        result = build_report([ready_record()])
        result["records"][0]["pull_request_number"] = 42
        with self.assertRaisesRegex(report.ReportError, "ROLLOUT_PREVIEW_PR_IDENTIFIER_FORBIDDEN"):
            report.validate_report(result)

    def test_preview_ready_requires_plan_binding_and_no_write_evidence(self):
        record = report.new_target_record("example/consumer", "schema_v2")
        record.update({"status": "preview_ready", "stage": "preview"})
        with self.assertRaises(report.ReportError):
            build_report([record])

    def test_inventory_must_have_exactly_one_record_per_target(self):
        with self.assertRaisesRegex(report.ReportError, "ROLLOUT_REPORT_INVENTORY_COUNT_MISMATCH"):
            build_report([ready_record()], counts={"eligible": 2, "legacy": 0})

    def test_duplicate_target_identifiers_are_rejected(self):
        record = ready_record()
        duplicate = copy.deepcopy(record)
        with self.assertRaisesRegex(report.ReportError, "ROLLOUT_REPORT_TARGET_ID_INVALID_OR_DUPLICATE"):
            build_report([record, duplicate], counts={"eligible": 2, "legacy": 0})

    def test_apply_report_can_contain_terminal_identifiers_and_write_evidence(self):
        record = ready_record()
        applied = {
            "status": "ok",
            "data": {
                "writes_performed": True,
                "pull_request_number": 42,
                "head_sha": "d" * 40,
                "apply_result": {"issue_number": 43},
            },
        }
        report.update_target_record(
            record,
            status="updated",
            stage="apply",
            applied=applied,
        )
        result = build_report([record], mode="apply")
        self.assertTrue(result["writes_performed"])
        self.assertEqual(result["records"][0]["pull_request_number"], 42)
        self.assertEqual(result["records"][0]["tracking_issue_number"], 43)

    def test_write_and_readback_verifies_digest_and_run_binding(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            result = build_report([ready_record()])
            digest = report.write_report(result, directory / report.REPORT_FILENAME)
            verified = report.verify_artifact(
                directory,
                expected_request_id="test-request-123",
                expected_run_id="12345",
                expected_run_attempt="1",
                expected_mode="preview",
            )
            self.assertEqual(verified["target_count"], 1)
            self.assertEqual(
                digest,
                report.hashlib.sha256((directory / report.REPORT_FILENAME).read_bytes()).hexdigest(),
            )
            (directory / report.REPORT_FILENAME).write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(report.ReportError, "ROLLOUT_REPORT_DIGEST_MISMATCH"):
                report.verify_artifact(
                    directory,
                    expected_request_id="test-request-123",
                    expected_run_id="12345",
                    expected_run_attempt="1",
                    expected_mode="preview",
                )

    def test_synthetic_fixture_is_pinned_to_bootstrap_v1_1_3(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            report.write_fixture(
                directory / report.REPORT_FILENAME,
                request_id="rehearsal-request",
                run_id="12345",
                run_attempt="1",
            )
            fixture = json.loads((directory / report.REPORT_FILENAME).read_text(encoding="utf-8"))
            self.assertEqual(fixture["version"], "1.1.3")
            self.assertEqual(fixture["source_commit"], SOURCE_COMMIT)
            self.assertFalse(fixture["writes_performed"])


if __name__ == "__main__":
    unittest.main()
