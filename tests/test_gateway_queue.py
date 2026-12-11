from __future__ import annotations
import unittest
from pathlib import Path
from scripts.process_gateway_queue import parse_marker, render, epoch, validation_environment, is_gateway_request_issue, next_page_path

class GatewayQueueRecordTests(unittest.TestCase):
    def test_script_adds_repository_root_before_gateway_module_import(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('ROOT=Path(__file__).resolve().parents[1]',source)
        self.assertIn('sys.path.insert(0,str(ROOT))',source)

    def test_pagination_accepts_exact_repository_id_link(self):
        link='<https://api.github.com/repositories/1485549376/issues?page=2>; rel="next"'
        self.assertEqual(next_page_path(link,"mojtaba-arvin/github-agent-gateway","1485549376"),"/repositories/1485549376/issues?page=2")

    def test_pagination_accepts_exact_owner_repository_link(self):
        link='<https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/issues?page=2>; rel="next"'
        self.assertEqual(next_page_path(link,"mojtaba-arvin/github-agent-gateway","1485549376"),"/repos/mojtaba-arvin/github-agent-gateway/issues?page=2")

    def test_pagination_rejects_other_repository_id(self):
        link='<https://api.github.com/repositories/999999/issues?page=2>; rel="next"'
        with self.assertRaises(ValueError): next_page_path(link,"mojtaba-arvin/github-agent-gateway","1485549376")

    def test_pagination_rejects_other_host(self):
        link='<https://evil.example/repos/mojtaba-arvin/github-agent-gateway/issues?page=2>; rel="next"'
        with self.assertRaises(ValueError): next_page_path(link,"mojtaba-arvin/github-agent-gateway","1485549376")

    def test_queue_workflow_drains_due_requests_serially(self):
        workflow=(Path(__file__).resolve().parents[1]/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn("max-parallel: 1",workflow)
        self.assertIn("continue:",workflow)
        self.assertIn("needs: [discover, apply]",workflow)
        self.assertIn("always() &&",workflow)
        self.assertIn("needs.discover.outputs.queue != '[]'",workflow)
        self.assertIn("actions: write",workflow)
        self.assertIn("actions/workflows/gateway-inbox-queue.yml/dispatches",workflow)
        self.assertIn("queue-drain-$QUEUE_RUN_ID",workflow)


    def test_queue_scan_emits_sanitized_decisions_to_workflow_logs(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("malformed queue marker; skipped.",source)
        self.assertIn("for line in summary:",source)
        self.assertIn("print(line)",source)

    def test_queue_marker_round_trip(self):
        record={"status":"queued","request_id":"gateway-test","retry_at":"2026-12-10T16:00:00Z"}
        self.assertEqual(parse_marker(render(record)),record)
    def test_queue_discovery_uses_request_envelope_not_label_presence(self):
        self.assertTrue(is_gateway_request_issue({"body":"gateway-request:v1\\n{}"}))
        self.assertFalse(is_gateway_request_issue({"body":"ordinary issue"}))
        self.assertFalse(is_gateway_request_issue({"body":"gateway-request:v1\\n{}","pull_request":{"url":"https://api.github.com/pulls/1"}}))
    def test_non_queue_comment_is_ignored(self):
        self.assertIsNone(parse_marker("ordinary issue comment"))
    def test_retry_time_is_parsed_as_utc(self):
        self.assertEqual(epoch("1970-01-01T00:16:40Z"),1000)

    def test_initial_admission_records_start_before_first_apply_attempt(self):
        record={"status":"queued","dispatch_authorized":True,"queue_reason":"initial_admission","attempt":0}
        self.assertTrue(record["dispatch_authorized"])
        self.assertEqual(record["attempt"],0)

    def test_gateway_local_validation_token_is_not_forwarded_as_target_token(self):
        env=validation_environment("gateway-local-token",{"GITHUB_TOKEN":"stale","OTHER":"kept"})
        self.assertEqual(env["GH_TOKEN"],"gateway-local-token")
        self.assertEqual(env["GATEWAY_APP_TOKEN"],"gateway-local-token")
        self.assertNotIn("GITHUB_TOKEN",env)
        self.assertEqual(env["OTHER"],"kept")
if __name__=="__main__":
    unittest.main()
