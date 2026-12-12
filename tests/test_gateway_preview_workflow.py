from pathlib import Path
import re
import unittest


class GatewayPreviewWorkflowTests(unittest.TestCase):
    def test_preview_admission_concurrency_is_scoped_per_issue(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-preview.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertRegex(
            content,
            r"group:\\s*gateway-inbox-admission-\\$\\{\\{\\s*github\\.event\\.issue\\.number\\s*\\}\\}",
        )
        self.assertIn("cancel-in-progress: false", content)

