from __future__ import annotations

import unittest

from gateway.queue_config import (
    DEFAULT_DISPATCH_MAX_WORKERS,
    DEFAULT_QUEUE_MAX_BATCH,
    MAX_DISPATCH_MAX_WORKERS,
    MAX_QUEUE_MAX_BATCH,
    dispatch_max_workers,
    queue_max_batch,
)


class QueueCapacityConfigurationTests(unittest.TestCase):
    def test_defaults_remain_conservative_for_production(self):
        self.assertEqual(DEFAULT_QUEUE_MAX_BATCH, 5)
        self.assertEqual(DEFAULT_DISPATCH_MAX_WORKERS, 1)
        self.assertEqual(queue_max_batch({}), 5)
        self.assertEqual(dispatch_max_workers({}), 1)

    def test_manual_overrides_accept_only_documented_bounds(self):
        self.assertEqual(queue_max_batch({"GATEWAY_QUEUE_MAX_BATCH": "10"}), 10)
        self.assertEqual(queue_max_batch({"GATEWAY_QUEUE_MAX_BATCH": "20"}), 20)
        self.assertEqual(queue_max_batch({"GATEWAY_QUEUE_MAX_BATCH": "100"}), 100)
        self.assertEqual(dispatch_max_workers({"GATEWAY_DISPATCH_MAX_WORKERS": "2"}), 2)
        self.assertEqual(dispatch_max_workers({"GATEWAY_DISPATCH_MAX_WORKERS": "4"}), 4)
        self.assertEqual(dispatch_max_workers({"GATEWAY_DISPATCH_MAX_WORKERS": "20"}), 20)

    def test_bounds_are_not_mistaken_for_recommended_defaults(self):
        self.assertEqual(MAX_QUEUE_MAX_BATCH, 100)
        self.assertEqual(MAX_DISPATCH_MAX_WORKERS, 20)
        self.assertGreater(MAX_QUEUE_MAX_BATCH, 20)
        self.assertGreater(MAX_DISPATCH_MAX_WORKERS, 4)

    def test_zero_malformed_and_over_limit_values_fail_closed(self):
        for value in ("0", "-1", "1.5", "01", "abc", "101"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    queue_max_batch({"GATEWAY_QUEUE_MAX_BATCH": value})
        for value in ("0", "-1", "1.5", "01", "abc", "21"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    dispatch_max_workers({"GATEWAY_DISPATCH_MAX_WORKERS": value})

    def test_boolean_values_fail_closed(self):
        with self.assertRaises(ValueError):
            queue_max_batch({"GATEWAY_QUEUE_MAX_BATCH": True})
        with self.assertRaises(ValueError):
            dispatch_max_workers({"GATEWAY_DISPATCH_MAX_WORKERS": False})


if __name__ == "__main__":
    unittest.main()
