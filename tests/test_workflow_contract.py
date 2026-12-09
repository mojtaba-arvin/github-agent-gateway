from __future__ import annotations

import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TASK_TYPES = ["inspect", "test", "build"]


class CanonicalContractTests(unittest.TestCase):
    def test_schema_has_exact_standard_task_allowlist(self):
        schema = json.loads((ROOT / "schemas/task-v1.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["properties"]["task_type"]["enum"], EXPECTED_TASK_TYPES)

    def test_policy_example_has_exact_standard_task_allowlist(self):
        policy = json.loads((ROOT / ".github/agent-policy.example.json").read_text(encoding="utf-8"))
        self.assertEqual(policy["enabled_task_types"], EXPECTED_TASK_TYPES)

    def test_repository_policy_has_exact_standard_task_allowlist(self):
        policy = json.loads((ROOT / ".github/agent-policy.json").read_text(encoding="utf-8"))
        self.assertEqual(policy["enabled_task_types"], EXPECTED_TASK_TYPES)

    def test_task_workflow_and_template_are_identical(self):
        workflow = (ROOT / ".github/workflows/agent-task.yml").read_text(encoding="utf-8")
        template = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow, template)



    def test_task_workflow_is_read_only_and_requires_merged_ancestry(self):
        workflow = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        self.assertNotIn("contents: write", workflow)
        self.assertNotIn("cleanup-branches", workflow)
        self.assertIn("fetch-depth: 0", workflow)
        self.assertIn('policy/.github/agent-gateway.json', workflow)
        self.assertIn('gateway_config.get("gateway_ref")', workflow)
        self.assertNotIn('policy.get("gateway_ref")', workflow)
        self.assertIn('git -C policy merge-base --is-ancestor "$task_ref" HEAD', workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("github.event.issue.pull_request == null", workflow)
        self.assertIn("contains(fromJSON", workflow)
        self.assertIn("inspect", workflow)
        self.assertIn("build", workflow)


if __name__ == "__main__":
    unittest.main()
