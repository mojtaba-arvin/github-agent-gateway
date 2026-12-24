from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import bootstrap_initialization_ruleset as workflow


class BootstrapInitializationRulesetScriptTests(unittest.TestCase):
    def test_prepare_extracts_exact_pr_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request_file = root / "request.txt"
            result_file = root / "result.json"
            output_file = root / "output.txt"
            request_file.write_text(
                "gateway-request:v1\n" + json.dumps({
                    "operation": "bootstrap.adoption",
                    "params": {"operation": "apply"},
                }),
                encoding="utf-8",
            )
            result_file.write_text(json.dumps({
                "status": "ok",
                "data": {
                    "adoption_status": "PULL_REQUEST_CREATED",
                    "apply_result": {"pull_request_number": 77, "head_sha": "a" * 40},
                },
            }), encoding="utf-8")
            with patch.dict(os.environ, {
                "REQUEST_FILE": str(request_file),
                "RESULT_FILE": str(result_file),
                "REQUEST_OPERATION": "bootstrap.adoption",
                "BOOTSTRAP_MODE": "apply",
                "GITHUB_OUTPUT": str(output_file),
            }, clear=False):
                self.assertEqual(workflow.prepare(), 0)
            output = output_file.read_text(encoding="utf-8")
        self.assertIn("required=true", output)
        self.assertIn("pr_number=77", output)
        self.assertIn(f"head_sha={'a' * 40}", output)

    def test_prepare_fails_closed_when_initialization_pr_binding_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request_file = root / "request.txt"
            result_file = root / "result.json"
            output_file = root / "output.txt"
            request_file.write_text(
                "gateway-request:v1\n" + json.dumps({
                    "operation": "bootstrap.adoption",
                    "params": {"operation": "apply"},
                }),
                encoding="utf-8",
            )
            result_file.write_text(json.dumps({
                "status": "ok",
                "data": {"adoption_status": "PULL_REQUEST_CREATED", "apply_result": {}},
            }), encoding="utf-8")
            with patch.dict(os.environ, {
                "REQUEST_FILE": str(request_file),
                "RESULT_FILE": str(result_file),
                "REQUEST_OPERATION": "bootstrap.adoption",
                "BOOTSTRAP_MODE": "apply",
                "GITHUB_OUTPUT": str(output_file),
            }, clear=False):
                self.assertEqual(workflow.prepare(), 0)
            output = output_file.read_text(encoding="utf-8")
        self.assertIn("required=true", output)
        self.assertIn("prepare_error=INITIALIZATION_PR_BINDING_MISSING", output)

    def test_prepare_skips_non_apply_operations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request_file = root / "request.txt"
            result_file = root / "result.json"
            output_file = root / "output.txt"
            request_file.write_text(
                "gateway-request:v1\n" + json.dumps({
                    "operation": "bootstrap.adoption",
                    "params": {"operation": "preview"},
                }),
                encoding="utf-8",
            )
            result_file.write_text(json.dumps({"status": "ok", "data": {}}), encoding="utf-8")
            with patch.dict(os.environ, {
                "REQUEST_FILE": str(request_file),
                "RESULT_FILE": str(result_file),
                "REQUEST_OPERATION": "bootstrap.adoption",
                "BOOTSTRAP_MODE": "preview",
                "GITHUB_OUTPUT": str(output_file),
            }, clear=False):
                self.assertEqual(workflow.prepare(), 0)
            output = output_file.read_text(encoding="utf-8")
        self.assertIn("required=false", output)

    def test_fallback_result_never_claims_pre_create_blocking_or_operational_state(self):
        result = {
            "status": "ok",
            "data": {
                "adoption_status": "PULL_REQUEST_CREATED",
                "apply_result": {"pull_request_number": 77, "head_sha": "a" * 40},
            },
        }
        apply_result = {
            "status": "ok",
            "data": {
                "adoption_status": "POST_CREATE_CLEANUP_VERIFIED",
                "enforcement_mode": "POST_CREATE_CLEANUP",
                "post_create_cleanup_verified": True,
                "ruleset_readback_verified": False,
                "writes_performed": False,
                "no_writes": True,
            },
            "errors": [],
            "mutation_evidence": [],
        }
        with patch.dict(os.environ, {"ENFORCEMENT_MODE_REASON": "PERSONAL_ACCOUNT_RULESET_UNSUPPORTED"}):
            workflow._merge_apply_result(result, apply_result)
        data = result["data"]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(data["adoption_status"], "PULL_REQUEST_CREATED_BRANCH_ENFORCEMENT_VERIFIED")
        self.assertEqual(data["branch_enforcement_mode"], "POST_CREATE_CLEANUP")
        self.assertTrue(data["branch_enforcement_verified"])
        self.assertTrue(data["post_create_cleanup_verified"])
        self.assertFalse(data["ruleset_verified"])
        self.assertFalse(data["pre_create_blocking"])
        self.assertFalse(data["installation_operational"])
        self.assertEqual(data["branch_enforcement_reason"], "PERSONAL_ACCOUNT_RULESET_UNSUPPORTED")

    def test_unconfirmed_ruleset_write_is_partial_and_requires_reconciliation(self):
        result = {"status": "ok", "data": {"adoption_status": "PULL_REQUEST_CREATED"}}
        apply_result = {
            "status": "partial",
            "data": {
                "adoption_status": "UNKNOWN_RULESET_STATE",
                "enforcement_mode": "RULESET",
                "ruleset_readback_verified": False,
                "writes_performed": True,
                "no_writes": False,
            },
            "errors": [{"code": "RULESET_READBACK_MISMATCH"}],
            "mutation_evidence": [{"method": "POST", "outcome": "accepted"}],
        }
        workflow._merge_apply_result(result, apply_result)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["data"]["reconciliation_required"])
        self.assertTrue(result["data"]["writes_may_have_occurred"])
        self.assertFalse(result["data"]["installation_operational"])
        self.assertEqual(len(result["mutation_evidence"]), 1)


if __name__ == "__main__":
    unittest.main()
