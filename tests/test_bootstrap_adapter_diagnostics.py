from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gateway.api_cli import _execution_error_details
from gateway.api_contract import BOOTSTRAP_SOURCE_COMMIT
from gateway.bootstrap_adoption import BootstrapAdapterError, _adapter_error, execute

BASE = "b" * 40


class BootstrapDiagnosticTests(unittest.TestCase):
    def test_source_checkout_code_is_preserved_and_sanitized(self):
        exc = ValueError("private path /runner/_work/repo and raw diagnostics")
        exc.code = "SOURCE_DEFAULT_BRANCH_REF_MISSING"
        result = _adapter_error(exc, "bootstrap_preview")
        self.assertEqual(result.category, "SOURCE_VALIDATION_FAILED")
        self.assertEqual(result.error_code, "SOURCE_DEFAULT_BRANCH_REF_MISSING")
        self.assertNotIn("/runner", result.summary)
        self.assertNotIn("raw diagnostics", result.summary)

    def test_non_ancestor_code_is_preserved(self):
        exc = ValueError("not an ancestor")
        exc.code = "SOURCE_COMMIT_NOT_ANCESTOR"
        result = _adapter_error(exc, "bootstrap_preview")
        self.assertEqual(result.error_code, "SOURCE_COMMIT_NOT_ANCESTOR")
        self.assertEqual(result.category, "SOURCE_VALIDATION_FAILED")

    def test_unknown_exception_becomes_internal_error_without_raw_text(self):
        result = _adapter_error(RuntimeError("secret token and response body"), "bootstrap_preview")
        self.assertEqual(result.category, "INTERNAL_ERROR")
        self.assertFalse(result.retryable)
        self.assertNotIn("secret", result.summary)
        self.assertNotIn("response body", result.summary)

    def test_cli_exports_stable_error_code_and_stage(self):
        exc = BootstrapAdapterError(
            "SOURCE_VALIDATION_FAILED",
            "bootstrap_preview",
            "The default-branch tracking ref is missing.",
            error_code="SOURCE_DEFAULT_BRANCH_REF_MISSING",
        )
        details = _execution_error_details(exc)
        self.assertEqual(details["category"], "SOURCE_VALIDATION_FAILED")
        self.assertEqual(details["error_code"], "SOURCE_DEFAULT_BRANCH_REF_MISSING")
        self.assertEqual(details["stage"], "bootstrap_preview")
        self.assertEqual(details["retryable"], "false")

    def test_preview_failure_is_structured_and_never_calls_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts" / "github-repository-bootstrap"
            scripts.mkdir(parents=True)
            (scripts / "adoption.py").write_text("# test stub\n", encoding="utf-8")
            (scripts / "adoption_contract.py").write_text("# test stub\n", encoding="utf-8")
            adoption = types.ModuleType("adoption")
            failure = ValueError("missing source default branch")
            failure.code = "SOURCE_DEFAULT_BRANCH_REF_MISSING"
            adoption.inspect_adoption = lambda *args: (_ for _ in ()).throw(failure)
            contract = types.ModuleType("adoption_contract")
            apply_module = types.ModuleType("adoption_apply")
            apply_module.create_adoption_pr = lambda *args, **kwargs: self.fail("Apply must not run after Preview failure")
            env = patch.dict(os.environ, {
                "BOOTSTRAP_SOURCE_ROOT": str(root),
                "GITHUB_REPOSITORY": "example/gateway",
                "GITHUB_SHA": "d" * 40,
            })
            modules = patch.dict(sys.modules, {
                "adoption": adoption,
                "adoption_contract": contract,
                "adoption_apply": apply_module,
            })
            git = patch("gateway.bootstrap_adoption._git", side_effect=lambda _root, *args:
                BOOTSTRAP_SOURCE_COMMIT if args == ("rev-parse", "HEAD")
                else "https://github.com/mojtaba-arvin/github-repository-bootstrap")
            with env, modules, git:
                request = SimpleNamespace(
                    repository="example/target",
                    params={"source_commit": BOOTSTRAP_SOURCE_COMMIT, "operation": "preview"},
                )
                result = execute(request)
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["data"]["error_category"], "SOURCE_VALIDATION_FAILED")
            self.assertEqual(result["data"]["error_code"], "SOURCE_DEFAULT_BRANCH_REF_MISSING")
            self.assertEqual(result["data"]["stage"], "bootstrap_preview")
            self.assertFalse(result["data"]["writes_performed"])
            self.assertNotIn("missing source default branch", str(result))


if __name__ == "__main__":
    unittest.main()
