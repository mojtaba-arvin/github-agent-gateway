from pathlib import Path
import re
import unittest


class GatewayPreviewWorkflowTests(unittest.TestCase):
    def test_preview_admission_concurrency_is_scoped_per_issue(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-preview.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertIn("group: gateway-inbox-admission-${{ github.event.issue.number }}", content)
        self.assertIn("cancel-in-progress: false", content)

