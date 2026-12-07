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



    def test_repository_operations_schema_allows_label_only_policy(self):
        schema = json.loads((ROOT / "schemas/repository-operations-policy-v1.schema.json").read_text(encoding="utf-8"))
        self.assertNotIn("minProperties", schema["properties"]["workflows"])
        policy = {"schema_version": 1, "workflows": {}, "branch_deletion": {"enabled": False},
                  "label_creation": {"enabled": True}}
        self.assertEqual(set(policy), {"schema_version", "workflows", "branch_deletion", "label_creation"})
        self.assertEqual(policy["workflows"], {})

    def test_repository_operations_template_pins_public_validator_source(self):
        workflow = (ROOT / "templates/repository-operations.yml").read_text(encoding="utf-8")
        self.assertNotIn("GATEWAY_SOURCE_SHA:", workflow)
        self.assertEqual(workflow.count("Read pinned Gateway source revision"), 4)
        self.assertEqual(workflow.count("Check out pinned Gateway operation contracts"), 4)
        self.assertEqual(workflow.count('policy.get("gateway_ref","")'), 4)
        self.assertEqual(workflow.count('output.write(f"ref={ref}\\n")'), 4)
        self.assertEqual(workflow.count("PYTHONPATH: gateway-src"), 4)
        self.assertEqual(workflow.count("path: source/gateway-src"), 2)
        self.assertNotIn('git clone --quiet --filter=blob:none --no-checkout "https://github.com/$GITHUB_REPOSITORY.git" source', workflow)
        self.assertNotIn("ref: main", workflow)


    def test_label_only_template_has_exact_minimum_permissions_and_jobs(self):
        source = (ROOT / "templates/label-create.yml").read_text(encoding="utf-8")
        self.assertIn("name: Agent label creation", source)
        self.assertIn("    permissions:\n      contents: read\n      issues: read", source)
        self.assertIn("    permissions:\n      contents: read\n      issues: write", source)
        self.assertNotIn("contents: write", source)
        self.assertNotIn("actions: write", source)
        self.assertNotIn("pull-requests:", source)
        self.assertEqual(source.count('git -C gateway-src fetch --quiet --depth=1 origin "$GATEWAY_SOURCE_SHA"'), 2)
        jobs = [line.strip()[:-1] for line in source.split("jobs:", 1)[1].splitlines() if line.startswith("  ") and not line.startswith("    ") and line.endswith(":")]
        self.assertEqual(jobs, ["preview", "create-label"])

    def test_task_workflow_is_read_only_and_requires_merged_ancestry(self):
        workflow = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        self.assertNotIn("contents: write", workflow)
        self.assertNotIn("cleanup-branches", workflow)
        self.assertIn("fetch-depth: 0", workflow)
        self.assertIn('git -C policy merge-base --is-ancestor "$task_ref" HEAD', workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("github.event.issue.pull_request == null", workflow)
        self.assertIn("contains(fromJSON", workflow)
        self.assertIn("inspect", workflow)
        self.assertIn("build", workflow)


if __name__ == "__main__":
    unittest.main()
