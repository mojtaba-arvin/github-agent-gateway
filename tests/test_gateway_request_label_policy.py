from __future__ import annotations

from pathlib import Path
import unittest

from scripts.enforce_gateway_request_label import (
    BATCH_LABEL,
    REQUEST_LABEL,
    has_gateway_batch_envelope,
    has_gateway_request_envelope,
    labels_without_request_label,
    labels_without_reserved_labels,
    should_retain_batch_label,
    should_retain_request_label,
)

ROOT = Path(__file__).resolve().parents[1]


class GatewayRequestLabelPolicyTests(unittest.TestCase):
    def test_exact_protocol_marker_is_eligible(self):
        self.assertTrue(has_gateway_request_envelope("gateway-request:v1\n{}"))
        self.assertTrue(should_retain_request_label("gateway-request:v1\n{}"))

    def test_valid_batch_manifest_is_eligible_for_batch_label(self):
        from gateway.batch_request import build_batch_body

        body = build_batch_body({
            "schema_version": 1,
            "batch_id": "gateway-batch-20261227-abcd1234",
            "created_at": "2026-12-27T06:00:00Z",
            "subrequests": [{
                "request": {
                    "schema_version": 1,
                    "request_id": "gateway-batch-20261227-abcd1234-001",
                    "operation": "rest.repository.metadata.get",
                    "target": {"repository": "mojtaba-arvin/public-repo"},
                    "params": {},
                },
                "idempotency_key": "gateway-batch-20261227-abcd1234:001",
            }],
        })
        self.assertTrue(has_gateway_batch_envelope(body))
        self.assertTrue(should_retain_batch_label(body))

    def test_invalid_batch_manifest_and_pull_request_are_not_eligible(self):
        self.assertFalse(has_gateway_batch_envelope("gateway-batch:v1\\n{}"))
        self.assertFalse(should_retain_batch_label("gateway-batch:v1\\n{}", is_pull_request=True))

    def test_reserved_label_removal_preserves_unrelated_labels(self):
        labels = [
            {"name": "bug"},
            {"name": REQUEST_LABEL},
            {"name": BATCH_LABEL},
            {"name": "kind:bug"},
        ]
        self.assertEqual(
            labels_without_reserved_labels(labels, {REQUEST_LABEL, BATCH_LABEL}),
            ["bug", "kind:bug"],
        )

    def test_ordinary_engineering_issue_is_not_eligible(self):
        self.assertFalse(has_gateway_request_envelope("fix(inbox): repair label policy"))
        self.assertFalse(should_retain_request_label("fix(inbox): repair label policy"))

    def test_marker_must_be_the_first_complete_line(self):
        self.assertFalse(has_gateway_request_envelope("text\ngateway-request:v1\n{}"))
        self.assertFalse(has_gateway_request_envelope("gateway-request:v10\n{}"))
        self.assertFalse(has_gateway_request_envelope("gateway-request:v1"))
        self.assertFalse(has_gateway_request_envelope(None))

    def test_pull_requests_are_never_eligible(self):
        self.assertFalse(
            should_retain_request_label("gateway-request:v1\n{}", is_pull_request=True)
        )

    def test_removal_preserves_all_unrelated_labels_and_order(self):
        labels = [
            {"name": "bug"},
            {"name": REQUEST_LABEL},
            {"name": "kind:bug"},
            {"name": "priority:p1"},
        ]
        self.assertEqual(
            labels_without_request_label(labels),
            ["bug", "kind:bug", "priority:p1"],
        )

    def test_incomplete_label_inventory_fails_closed(self):
        with self.assertRaises(ValueError):
            labels_without_request_label([{"name": "bug"}, {}])

    def test_workflow_enforces_label_on_open_edit_and_label_events(self):
        workflow = (ROOT / ".github/workflows/gateway-request-label-policy.yml").read_text(encoding="utf-8")
        self.assertIn("types: [opened, edited, labeled]", workflow)
        self.assertIn("issues: write", workflow)
        self.assertIn("contains(github.event.issue.labels.*.name, 'gateway-request')", workflow)
        self.assertIn("contains(github.event.issue.labels.*.name, 'gateway-batch')", workflow)
        self.assertIn("run: python scripts/enforce_gateway_request_label.py", workflow)

    def test_contributor_policy_documents_reserved_label(self):
        policy = (ROOT / "docs/contributing/issue-label-policy.md").read_text(encoding="utf-8")
        self.assertIn("`gateway-request`", policy)
        self.assertIn("`gateway-batch`", policy)
        self.assertIn("`gateway:request`", policy)


if __name__ == "__main__":
    unittest.main()
