from __future__ import annotations
import unittest
from pathlib import Path
from scripts.process_gateway_queue import parse_marker, render, epoch

class GatewayQueueRecordTests(unittest.TestCase):
    def test_script_adds_repository_root_before_gateway_module_import(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('ROOT=Path(__file__).resolve().parents[1]',source)
        self.assertIn('sys.path.insert(0,str(ROOT))',source)

    def test_queue_marker_round_trip(self):
        record={"status":"queued","request_id":"gateway-test","retry_at":"2026-12-10T16:00:00Z"}
        self.assertEqual(parse_marker(render(record)),record)
    def test_non_queue_comment_is_ignored(self):
        self.assertIsNone(parse_marker("ordinary issue comment"))
    def test_retry_time_is_parsed_as_utc(self):
        self.assertEqual(epoch("1970-01-01T00:16:40Z"),1000)

if __name__=="__main__":
    unittest.main()
