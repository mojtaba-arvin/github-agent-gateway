from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ConsumerGatewayRoutingContractTests(unittest.TestCase):
    def test_gateway_locator_template_is_explicit_and_never_defaults_upstream(self):
        config = json.loads((ROOT / "templates/target-agent-gateway.json").read_text())
        self.assertEqual(config, {
            "schema_version": 1,
            "gateway_repository": None,
            "gateway_repository_id": None,
            "gateway_app_id": None,
            "gateway_ref": "REPLACE_WITH_REVIEWED_40_CHARACTER_GATEWAY_COMMIT_SHA",
            "gateway_visibility": None,
            "gateway_skill_version": None,
        })

    def test_installed_capability_contract_routes_missing_connector_operations(self):
        content = (ROOT / "templates/agent-capabilities.md").read_text()
        for required in (
            "not from the list of direct GitHub Connector actions",
            "A missing direct action for a privileged operation is a reason to use the central Gateway",
            ".github/agent-gateway.json",
            "gateway-request:v1",
            "gateway-result:v1",
            "target read-back",
            "positively verified public",
            "task-v1",
        ):
            self.assertIn(required, content)

    def test_skill_requires_self_contained_consumer_guidance(self):
        skill = (ROOT / "skills/github-agent-gateway/SKILL.md").read_text()
        self.assertIn("Required operation routing", skill)
        self.assertIn("gateway_repository", skill)
        self.assertIn("A missing direct Connector action is not a stop condition", skill)
        self.assertIn("concise, mandatory pointer", skill)
        self.assertIn("full routing block remains in `.github/agent-capabilities.md`", skill)
        self.assertNotIn("must contain the complete **Required operation routing** block", skill)

    def test_manifest_includes_gateway_locator_and_remains_read_only(self):
        manifest = json.loads((ROOT / "templates/target-installation-manifest.json").read_text())
        destinations = {entry["destination"] for entry in manifest["files"]}
        self.assertIn(".github/agent-gateway.json", destinations)
        self.assertEqual(manifest["invariants"]["task_types"], ["inspect", "test", "build"])
        self.assertEqual(manifest["invariants"]["permissions"], ["contents:read"])
        self.assertIs(manifest["invariants"]["privileged_workflows"], False)

    def test_chatgpt_guide_calls_out_missing_connector_operation(self):
        guide = (ROOT / "docs/integrations/chatgpt/README.md").read_text()
        self.assertIn("missing direct Connector action", guide)
        self.assertIn(".github/agent-gateway.json", guide)
