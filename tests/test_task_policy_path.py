from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import resolve_task_policy_path as policy_path


class TaskPolicyPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.canonical = self.root / "policy" / ".github" / "agent-policy.json"
        self.canonical.parent.mkdir(parents=True)
        self.canonical_bytes = b'{"schema_version":1,"trusted_actor_ids":[]}\n'
        self.canonical.write_bytes(self.canonical_bytes)
        self.runner_temp = self.root / "runner-temp"
        self.runner_temp.mkdir()
        self.expected_sha = hashlib.sha256(self.canonical_bytes).hexdigest()

    def tearDown(self):
        self.temp.cleanup()

    def test_capture_returns_canonical_policy_digest(self):
        self.assertEqual(policy_path.capture_canonical_policy(self.canonical), self.expected_sha)

    def test_resolve_uses_canonical_policy_when_no_runtime_overlay_exists(self):
        result = policy_path.resolve_policy_path(self.canonical, self.runner_temp, self.expected_sha)
        self.assertEqual(result, str(self.canonical.resolve()))
        self.assertEqual(self.canonical.read_bytes(), self.canonical_bytes)

    def test_resolve_uses_exact_runner_temp_overlay_and_preserves_canonical_policy(self):
        runtime = self.runner_temp / "agent-policy.runtime.json"
        runtime.write_text(json.dumps({
            "schema_version": 1,
            "trusted_actor_ids": [123456],
        }), encoding="utf-8")
        result = policy_path.resolve_policy_path(self.canonical, self.runner_temp, self.expected_sha)
        self.assertEqual(result, str(runtime.resolve()))
        self.assertEqual(self.canonical.read_bytes(), self.canonical_bytes)

    def test_resolve_fails_closed_if_canonical_policy_changes(self):
        (self.runner_temp / "agent-policy.runtime.json").write_text("{}", encoding="utf-8")
        self.canonical.write_text('{"schema_version":1,"trusted_actor_ids":[123456]}\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "canonical Task-v1 policy changed"):
            policy_path.resolve_policy_path(self.canonical, self.runner_temp, self.expected_sha)

    def test_resolve_rejects_runtime_policy_symlink(self):
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        (self.runner_temp / "agent-policy.runtime.json").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "must not be a symlink"):
            policy_path.resolve_policy_path(self.canonical, self.runner_temp, self.expected_sha)

    def test_resolve_rejects_invalid_or_non_object_runtime_policy(self):
        runtime = self.runner_temp / "agent-policy.runtime.json"
        runtime.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "JSON object"):
            policy_path.resolve_policy_path(self.canonical, self.runner_temp, self.expected_sha)
        runtime.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            policy_path.resolve_policy_path(self.canonical, self.runner_temp, self.expected_sha)

    def test_capture_and_resolve_write_only_their_documented_outputs(self):
        output = self.root / "github-output.txt"
        with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
            self.assertEqual(policy_path.main(["capture", "--canonical", str(self.canonical)]), 0)
            self.assertEqual(policy_path.main([
                "resolve",
                "--canonical", str(self.canonical),
                "--runner-temp", str(self.runner_temp),
                "--expected-sha", self.expected_sha,
            ]), 0)
        lines = output.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines, [f"sha256={self.expected_sha}", f"path={self.canonical.resolve()}"])


class TaskPolicyWorkflowContractTests(unittest.TestCase):
    def test_workflow_captures_before_overlay_and_resolves_after_optional_overlay(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/agent-task.yml").read_text(encoding="utf-8")
        capture = workflow.index("id: canonical-policy")
        gateway_checkout = workflow.index("Checkout the pinned public gateway")
        provenance = workflow.index("Verify central Gateway dispatch provenance")
        self.assertLess(gateway_checkout, capture)
        resolve = workflow.index("id: policy-path")
        validate = workflow.index("Authenticate actor, validate task, and require a merged source commit")
        self.assertLess(capture, provenance)
        self.assertLess(provenance, resolve)
        self.assertLess(resolve, validate)
        self.assertIn("python gateway-src/scripts/resolve_task_policy_path.py capture", workflow)
        self.assertIn("python gateway-src/scripts/resolve_task_policy_path.py resolve", workflow)
        self.assertIn("GATEWAY_POLICY_PATH: ${{ steps.policy-path.outputs.path }}", workflow)
        self.assertNotIn("GATEWAY_POLICY_PATH: policy/.github/agent-policy.json", workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertIn("contains(fromJSON('[\"inspect\",\"test\",\"build\"]')", workflow)


if __name__ == "__main__":
    unittest.main()
