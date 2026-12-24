from __future__ import annotations

import unittest
from pathlib import Path

from gateway.bootstrap_repository_admin_apply import BOOTSTRAP_RULESET_SOURCE_SHA


class BootstrapInitializationRulesetWorkflowTests(unittest.TestCase):
    def test_ruleset_token_is_minted_only_after_exact_head_gate_verification(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github/workflows/gateway-inbox-apply.yml"
        ).read_text(encoding="utf-8")
        gate = workflow.index("id: initialization-pr-gate")
        token = workflow.index("id: ruleset-admin-token")
        apply = workflow.index("id: apply-initialization-ruleset")
        self.assertLess(gate, token)
        self.assertLess(token, apply)
        token_block = workflow[token:workflow.index("- name:", token + 1)]
        self.assertIn("enforcement_mode == 'RULESET'", token_block)
        self.assertIn("permission-administration: write", token_block)
        self.assertIn("permission-checks: read", token_block)
        self.assertIn("permission-pull-requests: read", token_block)
        self.assertNotIn("permission-metadata: read", token_block)
        self.assertNotIn("permission-contents: write", token_block)
        self.assertNotIn("permission-issues: write", token_block)

    def test_workflow_uses_exact_pinned_bootstrap_source_and_module_invocation(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github/workflows/gateway-inbox-apply.yml"
        ).read_text(encoding="utf-8")
        self.assertIn(f"ref: {BOOTSTRAP_RULESET_SOURCE_SHA}", workflow)
        self.assertIn("python -m scripts.bootstrap_initialization_ruleset prepare", workflow)
        self.assertIn("python -m scripts.bootstrap_initialization_ruleset verify", workflow)
        self.assertIn("python -m scripts.bootstrap_initialization_ruleset apply", workflow)
        self.assertNotIn("python scripts/bootstrap_initialization_ruleset.py", workflow)

    def test_ruleset_step_is_part_of_bootstrap_adoption_apply_only(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github/workflows/gateway-inbox-apply.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("REQUEST_OPERATION: ${{ steps.validate-request.outputs.operation }}", workflow)
        self.assertIn("BOOTSTRAP_MODE: ${{ steps.validate-request.outputs.bootstrap_mode }}", workflow)
        self.assertIn("steps.initialization-pr.outputs.required == 'true'", workflow)
        self.assertIn("steps.initialization-pr-gate.outputs.verified == 'true'", workflow)
        self.assertIn("steps.initialization-pr-gate.outputs.enforcement_mode == 'RULESET'", workflow)
        self.assertIn("GATEWAY_INITIALIZATION_TOKEN:", workflow)


if __name__ == "__main__":
    unittest.main()
