from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from scripts.openstrategist_exact_objects import (
    _evidence,
    _labels,
    _linked_prs_from_timeline,
    _milestone,
    _safe_error,
    parse_exact_ids,
)


class ExactIdParsingTests(unittest.TestCase):
    def test_accepts_exact_positive_integer_arrays(self):
        self.assertEqual(parse_exact_ids("[69,70,171]", field="objects"), [69, 70, 171])
        self.assertEqual(parse_exact_ids("", field="objects"), [])

    def test_rejects_non_arrays_non_integer_values_and_duplicates(self):
        for raw in ('{"id":69}', '[69,"70"]', "[true]", "[69,69]", "[-1]", "null"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_exact_ids(raw, field="objects")


class MinimizedMetadataTests(unittest.TestCase):
    def test_milestone_contains_only_structured_identity_and_dates(self):
        value = _milestone({
            "milestone": {
                "id": 123,
                "number": 4,
                "title": "private free text",
                "state": "open",
                "due_on": "2026-12-20T00:00:00Z",
            }
        })
        self.assertEqual(value, {
            "id": 123,
            "number": 4,
            "state": "open",
            "due_on": "2026-12-20T00:00:00Z",
        })
        self.assertNotIn("title", value)

    def test_labels_are_sorted_and_only_label_names_are_retained(self):
        self.assertEqual(
            _labels({"labels": [{"name": "zeta", "description": "free text"}, {"name": "alpha"}]}),
            ["alpha", "zeta"],
        )

    def test_timeline_extracts_only_linked_pull_request_identifiers(self):
        linked = _linked_prs_from_timeline([
            {
                "event": "cross-referenced",
                "source": {
                    "issue": {
                        "id": 991,
                        "number": 42,
                        "state": "closed",
                        "title": "must not be copied",
                        "body": "must not be copied",
                        "pull_request": {"merged_at": "2026-12-16T00:00:00Z"},
                        "repository": {"id": 777},
                    }
                },
            },
            {"event": "commented", "body": "ignored"},
        ])
        self.assertEqual(linked, [{
            "id": 991,
            "number": 42,
            "repository_id": 777,
            "state": "closed",
            "created_at": None,
            "updated_at": None,
            "closed_at": None,
            "merged_at": "2026-12-16T00:00:00Z",
        }])
        self.assertNotIn("title", json.dumps(linked))
        self.assertNotIn("body", json.dumps(linked))

    def test_errors_are_sanitized_without_echoing_api_payloads(self):
        self.assertEqual(
            _safe_error(RuntimeError("HTTP 404 with private payload")),
            "exact source object is not available to the installed App",
        )
        self.assertNotIn("private payload", _safe_error(RuntimeError("private payload")))


class WorkflowContractTests(unittest.TestCase):
    def test_gateway_workflow_exposes_exact_mode_and_pins_reviewed_collector_source(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/openstrategist-evidence-ingestion.yml").read_text(encoding="utf-8")
        self.assertIn("exact_source_repository_ids", workflow)
        self.assertIn("exact_object_numbers", workflow)
        self.assertIn("exact_workflow_run_ids", workflow)
        self.assertIn("ref: b8e0ac3c63f82fb6b7d714c8f4868aff1b89c5bb", workflow)
        self.assertIn("--exact-source-repository-ids", workflow)
        self.assertIn("--exact-object-numbers", workflow)
        self.assertIn("--exact-workflow-run-ids", workflow)
        self.assertIn('branch="feat/issue-69-exact-evidence-run-${GITHUB_RUN_ID}"', workflow)
        self.assertNotIn('branch="feat/exact-github-evidence-run-', workflow)
        self.assertIn("policy-gate", workflow)
        self.assertIn("rev-parse \"origin/main:$path\"", workflow)


class DeterministicEvidenceTests(unittest.TestCase):
    class FakeCollector:
        NORMALIZER_VERSION = "1"

        @staticmethod
        def make_evidence(repository_id, kind, item, **kwargs):
            return {
                "evidence_id": "temporary",
                "source": {"object_id": str(item["id"])},
                "occurred_at": item.get("updated_at"),
                "provenance": {"payload_digest": "temporary", "capture_method": kwargs["capture_method"]},
                "payload": {"state": item.get("state")},
            }

        @staticmethod
        def canonical_json(value):
            return json.dumps(value, sort_keys=True, separators=(",", ":"))

        @staticmethod
        def sha256_text(value):
            return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def test_evidence_id_is_deterministic_and_missing_source_time_stays_missing(self):
        collector = self.FakeCollector()
        item = {"id": 6916813665, "state": "open"}
        first = _evidence(
            collector, 1484734686, "issue", item,
            project_id="github-repository-1484734686",
            observed_at="2026-12-17T04:00:00Z",
            coverage_status="complete_for_declared_scope",
            coverage_reason=None,
        )
        second = _evidence(
            collector, 1484734686, "issue", item,
            project_id="github-repository-1484734686",
            observed_at="2026-12-17T04:01:00Z",
            coverage_status="complete_for_declared_scope",
            coverage_reason=None,
        )
        self.assertEqual(first["evidence_id"], second["evidence_id"])
        self.assertIsNone(first["occurred_at"])
        self.assertEqual(first["source"]["object_id"], "6916813665")
        self.assertEqual(first["provenance"]["capture_method"], "github_actions")


if __name__ == "__main__":
    unittest.main()
