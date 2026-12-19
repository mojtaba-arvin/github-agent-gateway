import json
import tempfile
import unittest
from pathlib import Path

from scripts.report_api_usage_baseline import nearest_rank, summarize_artifacts


class ApiUsageBaselineReportTests(unittest.TestCase):
    def _artifact(self, path: Path, elapsed: int, count: int, group_elapsed: int, remaining: int) -> None:
        payload = {
            "schema_version": 1,
            "operation": "gateway.queue.scan",
            "capability_id": "GATEWAY-QUEUE",
            "elapsed_ms": elapsed,
            "request_count": count,
            "groups": [{
                "credential_kind": "installation",
                "api_family": "rest",
                "route_family": "repository.actions",
                "method": "GET",
                "status_class": "2xx",
                "rate_limit_resource": "core",
                "count": count,
                "elapsed_ms": group_elapsed,
            }],
            "rate_limits": [{
                "credential_kind": "installation",
                "resource": "core",
                "remaining": str(remaining),
                "limit": "5650",
                "reset": "1797702344",
                "used": str(5650 - remaining),
            }],
        }
        path.write_text(json.dumps(payload), encoding="utf-8")

    def test_nearest_rank_percentiles(self):
        self.assertEqual(nearest_rank([500, 100, 400, 200, 300], 0.50), 300)
        self.assertEqual(nearest_rank([500, 100, 400, 200, 300], 0.95), 500)

    def test_report_computes_operation_and_per_group_percentiles(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / f"sample-{index}.json" for index in range(5)]
            for index, path in enumerate(paths, start=1):
                self._artifact(path, elapsed=index * 100, count=index, group_elapsed=index * 40, remaining=5000-index*10)
            report = summarize_artifacts(paths, minimum_samples=5)
        operation = report["operations"][0]
        self.assertTrue(operation["meets_minimum_samples"])
        self.assertEqual(operation["sample_count"], 5)
        self.assertEqual(operation["operation_elapsed_ms_p50"], 300)
        self.assertEqual(operation["operation_elapsed_ms_p95"], 500)
        group = operation["groups"][0]
        self.assertEqual(group["request_count_total"], 15)
        self.assertEqual(group["average_request_elapsed_ms_p50"], 40)
        self.assertEqual(group["average_request_elapsed_ms_p95"], 40)
        self.assertEqual(operation["rate_limit_snapshots"][0]["minimum_remaining_observed"], 4950)
        self.assertIn("not per-operation deltas", operation["rate_limit_snapshots"][0]["interpretation"])

    def test_report_keeps_operation_classes_separate_and_marks_insufficient_samples(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "queue.json"
            second = Path(directory) / "wake.json"
            self._artifact(first, 100, 1, 50, 4900)
            payload = json.loads(first.read_text(encoding="utf-8"))
            payload["operation"] = "gateway.queue.wake_recovery"
            second.write_text(json.dumps(payload), encoding="utf-8")
            report = summarize_artifacts([first, second], minimum_samples=5)
        self.assertEqual(len(report["operations"]), 2)
        self.assertTrue(all(not item["meets_minimum_samples"] for item in report["operations"]))

    def test_report_rejects_unsafe_group_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unsafe.json"
            self._artifact(path, 100, 1, 50, 4900)
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["groups"][0]["raw_url"] = "https://api.github.com/private-owner/private-repo"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError):
                summarize_artifacts([path])


if __name__ == "__main__":
    unittest.main()
