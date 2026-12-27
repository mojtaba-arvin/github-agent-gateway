from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.rehearse_gateway_batch_ci import main


class GatewayBatchCIRehearsalReportTests(unittest.TestCase):
    def test_rehearsal_uses_v2_report_without_claiming_live_capacity(self):
        with tempfile.TemporaryDirectory() as output_dir:
            with patch.object(
                sys,
                "argv",
                ["rehearse_gateway_batch_ci.py", "--output-dir", output_dir],
            ), redirect_stdout(io.StringIO()):
                self.assertEqual(main(), 0)

            report_path = Path(output_dir) / "gateway-batch-finalization-report.json"
            report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(report["evidence_class"], "CI_REHEARSAL_ONLY")
        self.assertEqual(report["subrequest_count"], 100)
        self.assertEqual(report["succeeded_count"], 100)
        self.assertEqual(report["failed_count"], 0)
        self.assertEqual(report["unresolved_count"], 0)
        self.assertTrue(report["api_usage"]["telemetry_complete"])
        self.assertFalse(report["capacity_qualified"])
        self.assertEqual(report["end_to_end_elapsed_ms"], 241_000)
        self.assertEqual(report["observed_requests_per_minute"], 24.9)
        self.assertEqual(
            report["capacity_qualification_reasons"],
            ["END_TO_END_RATE_BELOW_100_PER_MINUTE"],
        )


if __name__ == "__main__":
    unittest.main()
