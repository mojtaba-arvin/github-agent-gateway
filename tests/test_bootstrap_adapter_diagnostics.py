from __future__ import annotations

import os
from contextlib import nullcontext
from pathlib import Path
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gateway.api_cli import _execution_error_details, _safe_execution_error
from gateway.api_contract import BOOTSTRAP_SOURCE_COMMIT
from gateway.bootstrap_adoption import BootstrapAdapterError, _adapter_error, _git, execute

BASE = "b" * 40


class BootstrapDiagnosticTests(unittest.TestCase):
    def test_source_preflight_git_timeout_is_typed_and_non_retryable(self):
        with patch("gateway.bootstrap_adoption.subprocess.run", side_effect=TimeoutError("private command output")):
            with self.assertRaises(BootstrapAdapterError) as caught:
                _git(Path("/private/runner/checkout"), "rev-parse", "HEAD")
        self.assertEqual(caught.exception.category, "SOURCE_VALIDATION_FAILED")
        self.assertEqual(caught.exception.error_code, "SOURCE_CHECKOUT_INVALID")
        self.assertEqual(caught.exception.stage, "bootstrap_source_preflight")
        self.assertFalse(caught.exception.retryable)
        self.assertNotIn("private command output", caught.exception.summary)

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

    def test_untyped_value_error_is_internal_not_guessed_destination_failure(self):
        result = _adapter_error(ValueError("unexpected parser failure at /private/runner"), "bootstrap_preview")
        self.assertEqual(result.category, "INTERNAL_ERROR")
        self.assertEqual(result.error_code, "BOOTSTRAP_UNEXPECTED_EXCEPTION")
        self.assertFalse(result.retryable)
        self.assertIn("ValueError", result.summary)
        self.assertIn("unexpected parser failure", result.summary)
        self.assertNotIn("/private/runner", result.summary)

    def test_known_preview_domain_conflicts_are_typed_and_non_retryable(self):
        cases = {
            "GATEWAY_CAPABILITY_BASE_AMBIGUOUS": "SOURCE_VALIDATION_FAILED",
            "GATEWAY_CAPABILITY_BASE_UNKNOWN": "SOURCE_VALIDATION_FAILED",
            "EXISTING_PR_IDENTITY_MISMATCH": "DESTINATION_CONFLICT",
            "EXISTING_PR_TRACKING_ISSUE_MISMATCH": "DESTINATION_CONFLICT",
            "MANAGED_PATH_DRIFT": "DESTINATION_CONFLICT",
            "STALE_DESTINATION_BASE": "DESTINATION_BASE_STALE",
            "READ_ONLY_CONTRACT_VIOLATION": "SOURCE_CONTRACT_FAILED",
        }
        for code, category in cases.items():
            with self.subTest(code=code):
                exc = ValueError(code)
                result = _adapter_error(exc, "bootstrap_preview")
                self.assertEqual(result.category, category)
                self.assertEqual(result.error_code, code)
                self.assertEqual(result.stage, "bootstrap_preview")
                self.assertFalse(result.retryable)
                self.assertNotIn("ValueError", result.summary)

    def test_allow_listed_error_prefix_is_classified_and_sanitized(self):
        result = _adapter_error(
            ValueError(
                "GATEWAY_CAPABILITY_BASE_UNKNOWN: destination Gateway ref has no verified immutable migration base"
            ),
            "bootstrap_preview",
        )
        self.assertEqual(result.category, "SOURCE_VALIDATION_FAILED")
        self.assertEqual(result.error_code, "GATEWAY_CAPABILITY_BASE_UNKNOWN")
        self.assertEqual(
            result.summary,
            "The destination Gateway ref has no verified immutable migration base; refresh the approved source revision before Preview.",
        )
        self.assertFalse(result.retryable)

    def test_unrecognized_error_prefix_remains_internal(self):
        result = _adapter_error(
            ValueError("UNKNOWN_PRIVATE_CODE: secret destination details"),
            "bootstrap_preview",
        )
        self.assertEqual(result.category, "INTERNAL_ERROR")
        self.assertEqual(result.error_code, "BOOTSTRAP_UNEXPECTED_EXCEPTION")
        self.assertFalse(result.retryable)
        self.assertNotIn("secret destination details", result.summary)

    def test_unknown_bootstrap_error_code_is_internal(self):
        exc = ValueError("unrecognized failure")
        exc.code = "UNRECOGNIZED_PRIVATE_CODE"
        result = _adapter_error(exc, "bootstrap_preview")
        self.assertEqual(result.category, "INTERNAL_ERROR")
        self.assertEqual(result.error_code, "BOOTSTRAP_UNEXPECTED_EXCEPTION")
        self.assertFalse(result.retryable)
        self.assertIn("ValueError", result.summary)
        self.assertIn("unrecognized failure", result.summary)
        self.assertNotIn("UNRECOGNIZED_PRIVATE_CODE", result.summary)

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

    def test_safe_cli_message_includes_stable_code_but_not_raw_exception(self):
        exc = BootstrapAdapterError(
            "SOURCE_VALIDATION_FAILED",
            "bootstrap_preview",
            "Sanitized summary.",
            error_code="SOURCE_DEFAULT_BRANCH_REF_MISSING",
        )
        rendered = _safe_execution_error(exc)
        self.assertIn("code=SOURCE_DEFAULT_BRANCH_REF_MISSING", rendered)
        self.assertNotIn("Sanitized summary", rendered)

    def test_preview_failure_is_structured_and_never_calls_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts" / "github-repository-bootstrap"
            scripts.mkdir(parents=True)
            (scripts / "adoption.py").write_text("# test stub\n", encoding="utf-8")
            (scripts / "adoption_contract.py").write_text("# test stub\n", encoding="utf-8")
            (scripts / "template_update.py").write_text("# test stub\n", encoding="utf-8")
            (scripts / "github_api_client.py").write_text("# test stub\n", encoding="utf-8")
            (scripts / "self_adoption.py").write_text("# test stub\n", encoding="utf-8")
            adoption = types.ModuleType("adoption")
            failure = ValueError("missing source default branch")
            failure.code = "SOURCE_DEFAULT_BRANCH_REF_MISSING"
            adoption.inspect_adoption = lambda *args, **kwargs: (_ for _ in ()).throw(failure)
            contract = types.ModuleType("adoption_contract")
            apply_module = types.ModuleType("adoption_apply")
            apply_module.create_adoption_pr = lambda *args, **kwargs: self.fail("Apply must not run after Preview failure")
            client_module = types.ModuleType("github_api_client")
            client_module.use_github_api_client = lambda client: nullcontext(client)
            env = patch.dict(os.environ, {
                "BOOTSTRAP_SOURCE_ROOT": str(root),
                "GH_APP_TOKEN": "target-installation-token",
                "GH_TOKEN": "target-installation-token",
                "GATEWAY_CHILD_APP_TOKEN": "read-only-child-token",
                "GITHUB_REPOSITORY": "example/gateway",
                "GITHUB_SHA": "d" * 40,
            })
            modules = patch.dict(sys.modules, {
                "adoption": adoption,
                "adoption_contract": contract,
                "adoption_apply": apply_module,
                "github_api_client": client_module,
            })
            git = patch("gateway.bootstrap_adoption._git", side_effect=lambda _root, *args:
                BOOTSTRAP_SOURCE_COMMIT if args == ("rev-parse", "HEAD")
                else "https://github.com/mojtaba-arvin/github-repository-bootstrap")
            with env, modules, git:
                request = SimpleNamespace(
                    repository="example/target",
                    params={"source_commit": BOOTSTRAP_SOURCE_COMMIT, "operation": "preview"},
                )
                with patch("gateway.bootstrap_adoption._build_child_result", return_value={"status": "READY"}):
                    result = execute(
                        request,
                        target_app_token="target-installation-token",
                        child_app_token="read-only-child-token",
                        gateway_token="gateway-read-token",
                        target_app_id=6081322,
                        target_installation_id=189590100,
                        target_repository_id=98765,
                    )
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["data"]["error_category"], "SOURCE_VALIDATION_FAILED")
            self.assertEqual(result["data"]["error_code"], "SOURCE_DEFAULT_BRANCH_REF_MISSING")
            self.assertEqual(result["data"]["stage"], "bootstrap_preview")
            self.assertFalse(result["data"]["writes_performed"])
            self.assertNotIn("missing source default branch", str(result))



    def test_contract_destination_and_package_codes_have_distinct_categories(self):
        expected = {
            "SOURCE_CONTRACT_MISSING": "SOURCE_CONTRACT_FAILED",
            "SOURCE_CONTRACT_INVALID": "SOURCE_CONTRACT_FAILED",
            "PACKAGE_INTEGRITY_FAILED": "PACKAGE_INTEGRITY_FAILED",
            "DESTINATION_UNAVAILABLE": "DESTINATION_UNAVAILABLE",
            "DESTINATION_MANIFEST_INVALID": "DESTINATION_MANIFEST_INVALID",
            "DESTINATION_PATH_COLLISION": "DESTINATION_CONFLICT",
        }
        for code, category in expected.items():
            with self.subTest(code=code):
                exc = ValueError("sanitized stage failure")
                exc.code = code
                result = _adapter_error(exc, "bootstrap_preview")
                self.assertEqual(result.error_code, code)
                self.assertEqual(result.category, category)
                self.assertNotIn("sanitized stage failure", result.summary)

    def test_blocked_preview_plan_code_is_mapped_without_exception_text(self):
        result = _adapter_error(ValueError("DESTINATION_PATH_COLLISION"), "bootstrap_preview")
        self.assertEqual(result.error_code, "DESTINATION_PATH_COLLISION")
        self.assertEqual(result.category, "DESTINATION_CONFLICT")
        self.assertNotIn("DESTINATION_PATH_COLLISION", result.summary)

if __name__ == "__main__":
    unittest.main()
