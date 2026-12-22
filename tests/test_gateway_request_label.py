from __future__ import annotations

import unittest

from scripts.reconcile_gateway_request_label import (
    CANONICAL_LABEL,
    canonical_request_labels,
)


class GatewayRequestLabelTests(unittest.TestCase):
    def test_removes_legacy_label_and_preserves_unrelated_labels(self):
        labels = [
            {"name": "bug"},
            {"name": "Gateway Request"},
            {"name": "priority:p1"},
            {"name": "gateway-request"},
        ]
        self.assertEqual(
            canonical_request_labels(labels),
            ["bug", "priority:p1", CANONICAL_LABEL],
        )

    def test_adds_canonical_label_for_legacy_only_issue(self):
        self.assertEqual(
            canonical_request_labels([{"name": "Gateway Request"}, {"name": "bug"}]),
            ["bug", CANONICAL_LABEL],
        )

    def test_is_idempotent_for_canonical_only_issue(self):
        labels = [{"name": "gateway-request"}, {"name": "bug"}]
        once = canonical_request_labels(labels)
        twice = canonical_request_labels([{"name": name} for name in once])
        self.assertEqual(twice, once)

    def test_deduplicates_canonical_and_unrelated_labels(self):
        labels = [
            {"name": "gateway-request"},
            {"name": "bug"},
            {"name": "bug"},
            {"name": "Gateway Request"},
        ]
        self.assertEqual(canonical_request_labels(labels), ["gateway-request", "bug"])


if __name__ == "__main__":
    unittest.main()
