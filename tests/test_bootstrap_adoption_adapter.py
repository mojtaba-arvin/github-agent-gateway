from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from gateway.api_contract import BOOTSTRAP_SOURCE_COMMIT
from gateway.bootstrap_adoption import execute

BASE="b"*40
DIGEST="c"*64
GATEWAY_SHA="d"*40

class BootstrapAdoptionAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        scripts=self.root/"scripts"/"github-repository-bootstrap"
        scripts.mkdir(parents=True)
        (scripts/"adoption.py").write_text("# pinned test stub\n",encoding="utf-8")
        (scripts/"adoption_contract.py").write_text("# pinned test stub\n",encoding="utf-8")
        self.preview={
            "status":"READY","default_branch":"main","destination_base_sha":BASE,
            "operations":[],"source_verification":[],"destination_verification":[],
            "adopt_identical":[],"preserved_destination_paths":[],"conflicts":[],
            "summary":{"create":0,"adopt_identical":0,"conflicts":0},
            "plan_id":"f"*64,
        }
        self.adoption=types.ModuleType("adoption")
        self.adoption.inspect_adoption=lambda *args: self.preview
        self.contract=types.ModuleType("adoption_contract")
        self.contract.canonical_plan_document=Mock(side_effect=lambda **kwargs: kwargs)
        self.contract.plan_digest=Mock(return_value=DIGEST)
        self.apply_module=types.ModuleType("adoption_apply")
        self.apply_calls=0
        def apply(*args, **kwargs):
            self.apply_calls+=1
            self.last_expected_plan_id=kwargs.get("expected_plan_id")
            self.last_commit_identity=kwargs.get("commit_identity")
            if self.apply_calls==1:
                raise RuntimeError("simulated uncertain post-write failure")
            return {"status":"EXISTING_PR","pull_request_number":99,"head_sha":"e"*40}
        self.apply_module.create_adoption_pr=apply
        class FakeSourceCheckoutError(ValueError):
            def __init__(self, code, message):
                super().__init__(message)
                self.code = code
        self.source_checkout_error = FakeSourceCheckoutError
        template_update = types.ModuleType("template_update")
        template_update.SourceCheckoutError = FakeSourceCheckoutError
        self.modules={"adoption":self.adoption,"adoption_contract":self.contract,"adoption_apply":self.apply_module,"template_update":template_update}
        self.env=patch.dict(os.environ,{
            "BOOTSTRAP_SOURCE_ROOT":str(self.root),
            "GITHUB_REPOSITORY":"example/gateway",
            "GITHUB_SHA":GATEWAY_SHA,
            "GATEWAY_ACTOR_ID":"6056661",
            "GATEWAY_ACTOR_LOGIN":"mojtaba-arvin",
        })
        self.env.start()
        self.git=patch("gateway.bootstrap_adoption._git",side_effect=lambda root,*args: BOOTSTRAP_SOURCE_COMMIT if args == ("rev-parse","HEAD") else "https://github.com/mojtaba-arvin/github-repository-bootstrap")
        self.git.start()
        self.module_patch=patch.dict(sys.modules,self.modules)
        self.module_patch.start()

    def tearDown(self):
        self.module_patch.stop()
        self.git.stop()
        self.env.stop()
        self.temp.cleanup()

    def request(self, operation, **extra):
        params={"source_commit":BOOTSTRAP_SOURCE_COMMIT,"operation":operation,**extra}
        return SimpleNamespace(repository="example/target",params=params)

    def test_preview_binds_digest_to_exact_gateway_source(self):
        result=execute(self.request("preview"))
        self.assertEqual(result["status"],"ok")
        self.assertEqual(result["data"]["plan_digest"],DIGEST)
        self.assertEqual(self.contract.canonical_plan_document.call_args.kwargs["gateway_source"],{
            "repository":"example/gateway","commit":GATEWAY_SHA,"version":"gateway-protocol-v1"
        })

    def test_already_adopted_preview_is_successful_read_only_noop(self):
        self.preview = {
            "status": "ALREADY_ADOPTED",
            "default_branch": "main",
            "destination_base_sha": BASE,
            "manifest_schema_version": 2,
            "conflicts": [],
            "operations": [],
            "next_action": "Use the existing pinned template-update workflow; do not run adoption.",
        }
        result = execute(self.request("preview"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["adoption_status"], "ALREADY_ADOPTED")
        self.assertEqual(result["data"]["destination_base_sha"], BASE)
        self.assertEqual(result["data"]["next_action"],
            "Use the existing pinned template-update workflow; do not run adoption.")
        self.assertFalse(result["data"]["apply_required"])
        self.assertFalse(result["data"]["writes_performed"])
        self.assertNotIn("plan_digest", result["data"])
        self.assertEqual(self.apply_calls, 0)
        self.contract.canonical_plan_document.assert_not_called()

    def test_large_preview_keeps_digest_and_all_operation_paths_visible(self):
        self.preview["operations"] = [
            {"path": f".agents/skills/generated-{index:03d}/SKILL.md", "mode": "100644",
             "sha256": f"{index:064x}", "source_path": f".agents/skills/generated-{index:03d}/SKILL.md"}
            for index in range(120)
        ]
        self.preview["destination_verification"] = [
            {"path": f".agents/skills/generated-{index:03d}/SKILL.md", "status": "ABSENT"}
            for index in range(120)
        ]
        self.preview["source_verification"] = [
            {"path": f".agents/skills/generated-{index:03d}/SKILL.md", "status": "MATCH"}
            for index in range(120)
        ]
        result = execute(self.request("preview"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["plan_digest"], DIGEST)
        compact = result["data"]["plan"]
        self.assertEqual(compact["operation_count"], 120)
        self.assertEqual(len(compact["operation_paths"]), 120)
        self.assertEqual(compact["operation_paths"][119], ".agents/skills/generated-119/SKILL.md")
        self.assertNotIn("operations", compact)
        self.assertEqual(compact["destination_verification_summary"], {
            "count": 120, "status_counts": {"ABSENT": 120},
        })
        self.assertEqual(compact["source_verification_summary"], {
            "count": 120, "status_counts": {"MATCH": 120},
        })
        self.assertEqual(compact["gateway_child_validation"], {"status": "NOT_RUN"})
        self.assertNotIn("destination_verification", compact)
        self.assertIs(self.contract.canonical_plan_document.call_args.kwargs["plan"], self.preview)
        self.assertFalse(result["data"]["writes_performed"])
        self.assertEqual(len(self.preview["destination_verification"]), 120)

    def test_preview_validation_errors_are_structured_and_non_mutating(self):
        self.adoption.inspect_adoption=lambda *args: (_ for _ in ()).throw(ValueError("destination repository has no readable default branch"))
        result=execute(self.request("preview"))
        self.assertEqual(result["status"],"error")
        self.assertEqual(result["data"]["adoption_status"],"PREVIEW_FAILED")
        self.assertEqual(result["data"]["stage"],"bootstrap_preview")
        self.assertFalse(result["data"]["writes_performed"])

    def test_apply_uses_commit_identity_for_authenticated_gateway_actor(self):
        captured = {}
        def create_pr(*args, **kwargs):
            captured.update(kwargs)
            return {
                "status": "PULL_REQUEST_CREATED",
                "pull_request_number": 321,
                "pull_request_url": "https://github.com/example/target/pull/321",
                "head_sha": "e" * 40,
                "verified_paths": ["AGENTS.md"],
            }
        self.apply_module.create_adoption_pr = create_pr
        result = execute(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-run-0006"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(captured["commit_identity"], {
            "name": "Mojtaba Arvin", "email": "m.arvin@live.com",
        })

    def test_unmapped_gateway_actor_is_blocked_before_apply_writes(self):
        self.apply_module.create_adoption_pr = Mock()
        with patch.dict(os.environ, {
            "GATEWAY_ACTOR_ID": "999999",
            "GATEWAY_ACTOR_LOGIN": "unmapped-user",
        }):
            result = execute(self.request("apply", destination_base_sha=BASE,
                plan_digest=DIGEST, idempotency_key="adoption-run-0007"))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["error_code"], "COMMIT_IDENTITY_UNAVAILABLE")
        self.assertFalse(result["data"]["writes_performed"])
        self.apply_module.create_adoption_pr.assert_not_called()

    def test_typed_source_checkout_failure_during_apply_is_no_write(self):
        def fail_before_writes(*args, **kwargs):
            raise self.source_checkout_error(
                "SOURCE_DEFAULT_BRANCH_REF_MISSING",
                "private source checkout detail",
            )
        self.apply_module.create_adoption_pr = fail_before_writes
        result = execute(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-run-0003"))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["adoption_status"], "BLOCKED_SOURCE_VALIDATION")
        self.assertEqual(result["data"]["error_code"], "SOURCE_DEFAULT_BRANCH_REF_MISSING")
        self.assertEqual(result["data"]["stage"], "bootstrap_apply_source_verification")
        self.assertFalse(result["data"]["writes_performed"])
        self.assertNotIn("private source checkout detail", str(result))

    def test_bootstrap_partial_readback_result_remains_partial_with_pr_metadata(self):
        self.apply_module.create_adoption_pr = lambda *args, **kwargs: {
            "status": "PARTIAL",
            "reason": "POST_WRITE_HASH_VALIDATION_ERROR",
            "pull_request_number": 123,
            "pull_request_url": "https://github.com/example/target/pull/123",
            "head_sha": "e" * 40,
        }
        result = execute(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-run-0004"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["data"]["error_code"], "POST_WRITE_HASH_VALIDATION_ERROR")
        self.assertEqual(result["data"]["stage"], "apply_readback")
        self.assertEqual(result["data"]["pull_request_number"], 123)
        self.assertTrue(result["data"]["reconciliation_required"])
        self.assertTrue(result["data"]["writes_may_have_occurred"])

    def test_stale_apply_preflight_is_explicitly_no_write(self):
        self.apply_module.create_adoption_pr = lambda *args, **kwargs: {"status": "STALE_PREVIEW"}
        result = execute(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-run-0005"))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["error_code"], "STALE_PREVIEW")
        self.assertFalse(result["data"]["writes_performed"])

    def test_ambiguous_apply_failure_is_partial_and_retry_reconciles_exact_pr(self):
        first=execute(self.request("apply",destination_base_sha=BASE,
            plan_digest=DIGEST,idempotency_key="adoption-run-0001"))
        self.assertEqual(first["status"],"partial")
        self.assertTrue(first["data"]["reconciliation_required"])
        self.assertTrue(first["data"]["writes_may_have_occurred"])
        second=execute(self.request("apply",destination_base_sha=BASE,
            plan_digest=DIGEST,idempotency_key="adoption-run-0002"))
        self.assertEqual(second["status"],"ok")
        self.assertEqual(second["data"]["adoption_status"],"EXISTING_PR")
        self.assertTrue(second["data"]["read_back_verified"])
        self.assertEqual(self.last_expected_plan_id, "f"*64)

if __name__=="__main__":
    unittest.main()
