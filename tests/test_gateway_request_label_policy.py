from __future__ import annotations

import unittest

from scripts.enforce_gateway_request_label import (
    REQUEST_LABEL,
    has_gateway_request_envelope,
    labels_without_request_label,
    should_retain_request_label,
)


class GatewayRequestLabelPolicyTests(unittest.TestCase):
    def test_exact_protocol_marker_is_eligible(self):
        self.assertTrue(has_gateway_request_envelope("gateway-request:v1\\n{}"))
        self.assertTrue(should_retain_request_label("gateway-request:v1\\n{}"))

    def test_ordinary_engineering_issue_is_not_eligible(self):
        self.assertFalse(has_gateway_request_envelope("fix(inbox): repair label policy"))
        self.assertFalse(should_retain_request_label("fix(inbox): repair label policy"))

    def test_marker_must_be_the_first_complete_line(self):
        self.assertFalse(has_gateway_request_envelope("text\\ngateway-request:v1\\n{}"))
        self.assertFalse(has_gateway_request_envelope("gateway-request:v10\\n{}"))
        self.assertFalse(has_gateway_request_envelope("gateway-request:v1"))
        self.assertFalse(has_gateway_request_envelope(None))

    def test_pull_requests_are_never_eligible(self):
        self.assertFalse(
            should_retain_request_label("gateway-request:v1\\n{}", is_pull_request=True)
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


if __name__ == "__main__":
    unittest.main()
