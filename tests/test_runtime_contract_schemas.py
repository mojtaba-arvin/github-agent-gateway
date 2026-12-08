from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "schemas"


class RuntimeContractSchemaTests(unittest.TestCase):
    def load(self, name: str) -> dict:
        return json.loads((SCHEMAS / name).read_text(encoding="utf-8"))

    def test_task_contract_is_versioned_and_bounded(self):
        schema = self.load("runtime-task-v1.schema.json")
        self.assertEqual(schema["properties"]["schema_version"]["const"], 1)
        self.assertTrue(schema["additionalProperties"] is False)
        self.assertIn("repository_id", schema["properties"]["target"]["properties"])
        self.assertIn("installation_id", schema["properties"]["target"]["properties"])
        self.assertEqual(
            schema["properties"]["operation"]["enum"],
            ["workspace.prepare", "patch.apply", "diff.inspect", "checks.run",
             "debug.collect", "bootstrap.prepare", "artifact.verify"],
        )
        self.assertEqual(
            schema["properties"]["limits"]["properties"]["network"]["enum"],
            ["deny", "package-registries-only"],
        )
        self.assertNotIn("command", schema["properties"]["parameters"]["properties"])
        self.assertNotIn("token", schema["properties"]["parameters"]["properties"])

    def test_result_contract_requires_source_and_content_addressed_evidence(self):
        schema = self.load("runtime-result-v1.schema.json")
        self.assertEqual(
            schema["properties"]["status"]["enum"],
            ["queued", "running", "cancelling", "succeeded", "failed", "cancelled", "timed_out"],
        )
        self.assertIn("working_tree_sha256", schema["properties"]["source"]["properties"])
        self.assertIn("sha256", schema["properties"]["evidence"]["items"]["properties"])
        self.assertIn("image_digest", schema["properties"]["runtime"]["properties"])

    def test_terminal_and_nonterminal_states_are_disjoint(self):
        schema = self.load("runtime-result-v1.schema.json")
        states = schema["properties"]["status"]["enum"]
        terminal = {"succeeded", "failed", "cancelled", "timed_out"}
        self.assertTrue(terminal.issubset(set(states)))
        self.assertTrue({"queued", "running", "cancelling"}.isdisjoint(terminal))


if __name__ == "__main__":
    unittest.main()
