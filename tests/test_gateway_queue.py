from __future__ import annotations
import unittest
from scripts.process_gateway_queue import parse_marker, render, epoch

class GatewayQueueRecordTests(unittest.TestCase):
    def test_queue_marker_round_trip(self):
        record={"status":"queued","request_id":"gateway-test","retry_at":"2026-12-10T16:00:00Z"}
        self.assertEqual(parse_marker(render(record)),record)
    def test_non_queue_comment_is_ignored(self):
        self.assertIsNone(parse_marker("ordinary issue comment"))
    def test_retry_time_is_parsed_as_utc(self):
        self.assertEqual(epoch("1970-01-01T00:16:40Z"),1000)

if __name__=="__main__":
    unittest.main()
