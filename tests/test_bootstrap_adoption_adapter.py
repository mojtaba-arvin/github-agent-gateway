from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from gateway.api_contract import BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT, BOOTSTRAP_SOURCE_COMMIT, required_permissions_for_request
from gateway.bootstrap_adoption import BootstrapAdapterError, execute, _target_snapshot_matches, _bootstrap_client_context, _build_child_result, _run_pinned_gateway_child_cli, _adapter_error, _gateway_source_from_contract_result, _gateway_child_source_matches, _validate_bootstrap_source_for_operation

BASE="b"*40
DIGEST="c"*64
GATEWAY_SHA="d"*40

class BootstrapAdoptionAdapterTests(unittest.TestCase):
    def test_initial_adoption_source_is_preview_primary_and_prior_apply_only(self):
        primary = BOOTSTRAP_SOURCE_COMMIT
        self.assertIsNone(_validate_bootstrap_source_for_operation("preview", primary))
        previous = (
            BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT,
            "1b409e11345615b2a363d42bc8df2fd6697b01ea",
            "55603992cf3fcc220fe5971596797dc6523fb47f",
            "9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e",
            "5a970416f0ad503f5f91aca231ab87ec5e30e6cb",
        )
        for source in previous:
            with self.subTest(source=source), self.assertRaises(Exception):
                _validate_bootstrap_source_for_operation("preview", source)
            self.assertIsNone(_validate_bootstrap_source_for_operation("apply", source))
        with self.assertRaises(Exception):
            _validate_bootstrap_source_for_operation("apply", "a" * 40)

    def test_legacy_template_source_path_is_accepted_only_for_canonical_capabilities_destination(self):
        self.assertTrue(_gateway_child_source_matches(
            ".github/agent-capabilities.md", "templates/agent-capabilities.md",
            ".github/agent-capabilities.md",
        ))
        self.assertFalse(_gateway_child_source_matches(
            ".github/agent-gateway.json", "templates/agent-capabilities.md",
            "templates/target-agent-gateway.json",
        ))
        self.assertFalse(_gateway_child_source_matches(
            ".github/agent-capabilities.md", "templates/other.md",
            ".github/agent-capabilities.md",
        ))

    def test_gateway_source_contract_accepts_legacy_and_current_shapes(self):
        gateway_source = {"repository": "mojtaba-arvin/github-agent-gateway"}
        self.assertIs(_gateway_source_from_contract_result((gateway_source, {})), gateway_source)
        self.assertIs(_gateway_source_from_contract_result((gateway_source, {}, {})), gateway_source)
        with self.assertRaisesRegex(ValueError, "unsupported shape"):
            _gateway_source_from_contract_result((gateway_source,))

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        scripts=self.root/"scripts"/"github-repository-bootstrap"
        scripts.mkdir(parents=True)
        (scripts/"adoption.py").write_text("# pinned test stub\n",encoding="utf-8")
        (scripts/"adoption_contract.py").write_text("# pinned test stub\n",encoding="utf-8")
        (scripts/"template_update.py").write_text("# pinned test stub\n",encoding="utf-8")
        (scripts/"adoption_apply.py").write_text("# pinned test stub\n",encoding="utf-8")
        (scripts/"github_api_client.py").write_text("# pinned test stub\n",encoding="utf-8")
        (scripts/"self_adoption.py").write_text("# pinned test stub\n",encoding="utf-8")
        self.preview={
            "status":"READY","default_branch":"main","destination_base_sha":BASE,
            "operations":[],"source_verification":[],"destination_verification":[],
            "adopt_identical":[],"preserved_destination_paths":[],"conflicts":[],
            "summary":{"create":0,"adopt_identical":0,"conflicts":0},
            "plan_id":"f"*64,
            "composite_plan_digest":DIGEST,
            "gateway_child_validation":{"status":"READY","mode":"BOOTSTRAP_CHILD","source_commit":"a"*40},
        }
        self.adoption=types.ModuleType("adoption")
        self.adoption.inspect_adoption=Mock(side_effect=lambda *args, **kwargs: self.preview)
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
        self.template_update = template_update
        self.injected_clients = []
        client_module = types.ModuleType("github_api_client")
        @contextmanager
        def use_github_api_client(client):
            self.injected_clients.append(client)
            yield client
        client_module.use_github_api_client = use_github_api_client
        self.modules={"adoption":self.adoption,"adoption_contract":self.contract,"adoption_apply":self.apply_module,"template_update":template_update,"github_api_client":client_module}
        self.child_result={
            "schema_version":1,"mode":"BOOTSTRAP_CHILD","status":"READY",
            "target":{
                "repository":"example/target","default_branch":"main",
                "destination_base_sha":BASE,"repository_id":98765,"visibility":"public",
            },
            "execution":{"creates_issue":False,"creates_branch":False,"creates_commit":False,
                "creates_pull_request":False,"starts_workflow":False,"merges":False},
        }
        self.child_patch=patch("gateway.bootstrap_adoption._build_child_result",return_value=self.child_result)
        self.child_patch.start()
        self.env=patch.dict(os.environ,{
            "BOOTSTRAP_SOURCE_ROOT":str(self.root),
            "GH_APP_TOKEN":"target-installation-token",
            "GH_TOKEN":"target-installation-token",
            "GATEWAY_CHILD_APP_TOKEN":"read-only-child-token",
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
        self.child_patch.stop()
        self.git.stop()
        self.env.stop()
        self.temp.cleanup()

    def run_adapter(self, request):
        return execute(
            request,
            target_app_token="target-installation-token",
            child_app_token="read-only-child-token",
            gateway_token="gateway-read-token",
            target_app_id=6081322,
            target_installation_id=189590100,
            target_repository_id=98765,
        )

    def request(self, operation, **extra):
        params={"source_commit":BOOTSTRAP_SOURCE_COMMIT,"operation":operation,**extra}
        return SimpleNamespace(operation="bootstrap.adoption",repository="example/target",params=params)

    def test_bootstrap_refuses_any_cli_token_other_than_the_target_app_installation_token(self):
        with patch.dict(os.environ, {"GH_TOKEN": "workflow-github-token"}):
            with self.assertRaises(Exception) as caught:
                self.run_adapter(self.request("preview"))
        self.assertIn("target-scoped App Installation Token", str(caught.exception))


    def test_legacy_bootstrap_source_without_injected_client_uses_scoped_cli_context(self):
        with tempfile.TemporaryDirectory() as directory:
            with _bootstrap_client_context(Path(directory), "target-app-token", "owner/target", "gateway-read-token"):
                self.assertTrue(True)

    def test_preview_injects_gateway_app_client_object_into_bootstrap_engine(self):
        result = self.run_adapter(self.request("preview"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(self.injected_clients), 1)
        client = self.injected_clients[0]
        self.assertEqual(client.target_repository, "example/target")
        self.assertEqual(client._source_token, "gateway-read-token")
        self.assertNotIn("target-installation-token", repr(client))
        self.assertNotIn("gateway-read-token", repr(client))


    def test_child_contract_keeps_contents_read_only_while_parent_uses_operation_scopes(self):
        gateway_source = {
            "repository": "mojtaba-arvin/github-agent-gateway",
            "repository_id": 12345,
            "app_id": 6081322,
            "commit": GATEWAY_SHA,
            "visibility": "public",
            "version": "0.1.0-dev.14",
        }
        self.adoption.load_gateway_source_contract = Mock(return_value=(gateway_source, {}))
        self.template_update.repository_snapshot = Mock(return_value={
            "nameWithOwner": "example/target",
            "defaultBranchRef": {"name": "main", "target": {"oid": BASE}},
        })
        qualification = {
            "qualified": True,
            "target": {
                "repository": "example/target",
                "repository_id": 98765,
                "visibility": "public",
            },
        }
        source_files = [
            {"path": path, "mode": "100644", "content": b"{}\\n", "sha256": "a" * 64}
            for path in (
                ".github/agent-gateway.json",
                ".github/agent-gateway-skill.json",
                ".github/agent-capabilities.md",
            )
        ]
        child_plan = {"qualified": True, "status": "PREVIEW_PLAN_READY"}
        child_permissions = {"contents": "read"}
        with (
            patch("gateway.instance.discover_gateway_instance", return_value=qualification) as discover,
            patch("gateway.instance.build_bootstrap_adoption_child_result",
                  side_effect=lambda *args, **kwargs: {"required_permissions": kwargs["required_permissions"]}) as build_result,
            patch("gateway.bootstrap_adoption._gateway_child_files", return_value=source_files),
            patch("gateway.bootstrap_adoption._run_pinned_gateway_child_cli",
                  return_value=child_plan) as run_child,
            patch("gateway.bootstrap_adoption._validate_bootstrap_child_cli_result"),
        ):
            for operation, extra, parent_permissions in (
                ("preview", {}, {"contents": "read", "issues": "read", "pull_requests": "read"}),
                ("apply", {"destination_base_sha": BASE, "plan_digest": DIGEST,
                           "idempotency_key": "adoption-parent-apply-001"},
                 {"contents": "write", "workflows": "write", "issues": "write", "pull_requests": "write", "checks": "read"}),
            ):
                request = self.request(operation, **extra)
                self.assertEqual(required_permissions_for_request(request), parent_permissions)
                result = _build_child_result(
                    request, self.root, "gateway-read-token", "target-installation-token", "read-only-child-token",
                    6081322, 189590100, 98765,
                )
                self.assertEqual(result["required_permissions"], child_permissions)
                self.assertEqual(discover.call_args.kwargs["required_permissions"], child_permissions)
                child_request = run_child.call_args.args[1]
                self.assertEqual(child_request["required_permissions"], child_permissions)
                self.assertEqual(build_result.call_args.kwargs["required_permissions"], child_permissions)

    def test_pinned_child_cli_receives_separate_read_only_target_token(self):
        gateway_source = {
            "repository": "mojtaba-arvin/github-agent-gateway",
            "visibility": "public",
            "commit": GATEWAY_SHA,
        }
        completed = [
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout=GATEWAY_SHA, stderr=""),
            SimpleNamespace(returncode=0, stdout="https://github.com/mojtaba-arvin/github-agent-gateway.git", stderr=""),
            SimpleNamespace(returncode=0, stdout=json.dumps({"qualified": True, "status": "PREVIEW_PLAN_READY"}), stderr=""),
        ]
        with patch("gateway.bootstrap_adoption.subprocess.run", side_effect=completed) as mocked:
            result = _run_pinned_gateway_child_cli(
                gateway_source, {"contract": {"name": "BOOTSTRAP_CHILD", "version": 1}},
                [], child_app_token="read-only-child-token",
            )
        child_env = mocked.call_args.kwargs["env"]
        self.assertEqual(child_env["GATEWAY_TARGET_APP_TOKEN"], "read-only-child-token")
        self.assertEqual(child_env["GH_APP_TOKEN"], "target-installation-token")
        self.assertEqual(result["status"], "PREVIEW_PLAN_READY")

    def test_graphql_node_id_is_not_confused_with_numeric_repository_id(self):
        snapshot = {
            "id": "R_kgDOExampleOpaqueNodeId",
            "nameWithOwner": "mojtaba-arvin/data-to-decision-copilot",
            "defaultBranchRef": {"name": "main", "target": {"oid": BASE}},
        }
        qualified_target = {
            "repository": "mojtaba-arvin/data-to-decision-copilot",
            "repository_id": 1467436189,
        }
        self.assertTrue(_target_snapshot_matches(
            snapshot, qualified_target, "mojtaba-arvin/data-to-decision-copilot", 1467436189
        ))
        self.assertFalse(_target_snapshot_matches(
            snapshot, {**qualified_target, "repository_id": 1467436190},
            "mojtaba-arvin/data-to-decision-copilot", 1467436189
        ))
        self.assertFalse(_target_snapshot_matches(
            snapshot, qualified_target, "mojtaba-arvin/another-repository", 1467436189
        ))

    def test_preview_recovers_destination_sha_from_verified_child_when_composite_omits_it(self):
        self.preview.pop("destination_base_sha")
        result = self.run_adapter(self.request("preview"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["default_branch"], "main")
        self.assertEqual(result["data"]["destination_base_sha"], BASE)
        self.assertEqual(result["data"]["composite_plan_digest"], DIGEST)
        self.assertFalse(result["data"]["writes_performed"])

    def test_preview_rejects_composite_target_sha_drift_from_verified_child(self):
        self.preview["destination_base_sha"] = "a" * 40
        with self.assertRaisesRegex(Exception, "target context differs"):
            self.run_adapter(self.request("preview"))

    def test_preview_binds_digest_to_exact_gateway_source(self):
        result=self.run_adapter(self.request("preview"))
        self.assertEqual(result["status"],"ok")
        self.assertEqual(result["data"]["plan_digest"],DIGEST)
        self.assertEqual(self.adoption.inspect_adoption.call_args.kwargs["gateway_child_result"], self.child_result)
        self.assertEqual(result["data"]["composite_plan_digest"], DIGEST)
        self.assertEqual(result["data"]["gateway_child_validation"]["status"], "READY")

    def test_preview_result_never_contains_app_tokens_or_private_key_material(self):
        result = self.run_adapter(self.request("preview"))
        serialized = json.dumps(result, sort_keys=True)
        self.assertNotIn("target-installation-token", serialized)
        self.assertNotIn("gateway-read-token", serialized)
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY", serialized)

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
        result = self.run_adapter(self.request("preview"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["adoption_status"], "ALREADY_ADOPTED")
        self.assertEqual(result["data"]["destination_base_sha"], BASE)
        self.assertEqual(result["data"]["next_action"],
            "Use the existing pinned template-update workflow; do not run adoption.")
        self.assertFalse(result["data"]["apply_required"])
        self.assertFalse(result["data"]["writes_performed"])
        self.assertNotIn("plan_digest", result["data"])
        self.assertEqual(self.apply_calls, 0)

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
        self.preview["preview_report"] = {
            "hash_verification": {
                "method": "sha256", "verifier_version": 1,
                "independent_implementations_agree": "PASS", "status": "PASS",
            },
            "counts": {"match": 120, "conflict": 0, "add": 120, "noop": 0, "preserve": 0, "changed": 120},
            "file_changes": [
                {"path": f".agents/skills/generated-{index:03d}/SKILL.md", "status": "MATCH",
                 "decision": "ADD", "source_sha256": f"{index:064x}",
                 "destination_sha256": None, "before_sha256": None,
                 "after_sha256": f"{index:064x}", "source_mode": "100644", "after_mode": "100644"}
                for index in range(120)
            ],
        }
        result = self.run_adapter(self.request("preview"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["plan_digest"], DIGEST)
        compact = result["data"]["plan"]
        self.assertEqual(compact["operation_count"], 120)
        self.assertNotIn("operations", compact)
        self.assertEqual(compact["gateway_child_validation"], {"status": "READY", "mode": "BOOTSTRAP_CHILD", "source_commit": "a"*40})
        self.assertEqual(len(compact["file_decisions"]), 120)
        self.assertEqual(compact["hash_verification"]["independent_implementations_agree"], "PASS")
        self.assertEqual(result["data"]["composite_plan_digest"], DIGEST)
        self.assertFalse(result["data"]["writes_performed"])
        self.assertEqual(len(self.preview["destination_verification"]), 120)

    def test_schema_v2_template_update_preview_exposes_per_file_hash_and_ownership_evidence(self):
        self.preview.update({
            "plan_mode": "TEMPLATE_UPDATE",
            "source_verification": [{
                "path": ".github/agent-task.yml", "source_path": ".github/agent-task.yml",
                "status": "VERIFIED", "code": None, "mode": "100644", "owner": "bootstrap-managed",
                "expected_sha256": "1" * 64, "actual_sha256": "1" * 64,
            }],
            "destination_verification": [{
                "path": "docs/architecture/local.md", "status": "PRESERVED",
                "code": "NOT_BOOTSTRAP_MANAGED", "expected_sha256": "2" * 64,
                "actual_sha256": None, "mode": None, "owner": "repository-owned",
            }],
            "operations": [{
                "path": ".github/agent-task.yml", "action": "replace", "mode": "100644",
                "owner": "bootstrap-managed", "source_path": ".github/agent-task.yml",
                "sha256": "3" * 64, "content_base64": "must-not-leak",
            }],
            "ownership": {
                "preserved_destination_owners": {"docs/architecture/local.md": "repository-owned"},
            },
            "manifest_update": {"path": "bootstrap-manifest.json", "owner": "bootstrap-manifest",
                "sha256": "4" * 64, "changed": True},
            "manifest_sha256": "4" * 64,
            "changed_paths": [".github/agent-task.yml", "bootstrap-manifest.json"],
            "preview_report": {
                "hash_verification": {"independent_implementations_agree": "PASS", "status": "PASS"},
                "counts": {"match": 2, "conflict": 0, "add": 0, "noop": 0, "preserve": 1, "changed": 1},
                "file_changes": [
                    {"path": ".github/agent-task.yml", "status": "MATCH", "decision": "UPDATE",
                     "source_sha256": "1" * 64, "destination_sha256": "5" * 64,
                     "before_sha256": "5" * 64, "after_sha256": "3" * 64},
                    {"path": "docs/architecture/local.md", "status": "MATCH", "decision": "PRESERVE",
                     "source_sha256": None, "destination_sha256": "2" * 64,
                     "before_sha256": "2" * 64, "after_sha256": "2" * 64},
                ],
            },
        })
        result = self.run_adapter(self.request("preview"))
        self.assertEqual(result["status"], "ok")
        plan = result["data"]["plan"]
        self.assertEqual(plan["plan_mode"], "TEMPLATE_UPDATE")
        self.assertEqual(plan["hash_verification"]["independent_implementations_agree"], "PASS")
        self.assertEqual(plan["file_decisions"][0]["after_sha256"], "3" * 64)
        self.assertEqual(plan["file_ownership"][".github/agent-task.yml"]["source_owner"], "bootstrap-managed")
        self.assertEqual(plan["file_ownership"]["docs/architecture/local.md"]["destination_owner"], "repository-owned")
        self.assertEqual(plan["ownership"]["preserved_destination_owners"]["docs/architecture/local.md"], "repository-owned")
        self.assertEqual(plan["manifest_sha256"], "4" * 64)
        self.assertEqual(plan["changed_paths"], [".github/agent-task.yml", "bootstrap-manifest.json"])
        self.assertNotIn("must-not-leak", json.dumps(result, sort_keys=True))
        self.assertFalse(result["data"]["writes_performed"])

    def test_preview_validation_errors_are_structured_and_non_mutating(self):
        self.adoption.inspect_adoption=lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("destination repository has no readable default branch"))
        result=self.run_adapter(self.request("preview"))
        self.assertEqual(result["status"],"error")
        self.assertEqual(result["data"]["adoption_status"],"PREVIEW_FAILED")
        self.assertEqual(result["data"]["stage"],"bootstrap_preview")
        self.assertTrue(result["data"]["no_writes"])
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
        result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-run-0006"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(captured["commit_identity"], {
            "name": "Mojtaba Arvin", "email": "m.arvin@live.com", "login": "mojtaba-arvin",
        })
        self.assertIs(captured["gateway_child_result"], self.child_result)
        self.assertEqual(len(self.injected_clients), 2)
        self.assertTrue(all(client.target_repository == "example/target" for client in self.injected_clients))

    def test_unmapped_gateway_actor_is_blocked_before_apply_writes(self):
        self.apply_module.create_adoption_pr = Mock()
        with patch.dict(os.environ, {
            "GATEWAY_ACTOR_ID": "999999",
            "GATEWAY_ACTOR_LOGIN": "unmapped-user",
        }):
            result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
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
        result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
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
        result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-run-0004"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["data"]["error_code"], "POST_WRITE_HASH_VALIDATION_ERROR")
        self.assertEqual(result["data"]["stage"], "apply_readback")
        self.assertEqual(result["data"]["pull_request_number"], 123)
        self.assertTrue(result["data"]["reconciliation_required"])
        self.assertTrue(result["data"]["writes_may_have_occurred"])

    def test_stale_apply_preflight_is_explicitly_no_write(self):
        self.apply_module.create_adoption_pr = lambda *args, **kwargs: {"status": "STALE_PREVIEW"}
        result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-run-0005"))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["error_code"], "STALE_PREVIEW")
        self.assertFalse(result["data"]["writes_performed"])

    def test_destination_preflight_blocks_are_explicit_no_write_errors(self):
        for status, message, expected_code in (
            ("BLOCKED_DESTINATION_PREFLIGHT", "DESTINATION_ISSUE_TITLE_CONTRACT_UNSUPPORTED",
             "DESTINATION_ISSUE_TITLE_CONTRACT_UNSUPPORTED"),
            ("BLOCKED_EXISTING_BRANCH_IDENTITY", "commit identity read-back failed",
             "BLOCKED_EXISTING_BRANCH_IDENTITY"),
        ):
            with self.subTest(status=status):
                self.apply_module.create_adoption_pr = lambda *args, **kwargs: {
                    "status": status,
                    "reason": "ValueError",
                    "message": message,
                    "writes_performed": False,
                    "no_writes": True,
                }
                result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
                    plan_digest=DIGEST, idempotency_key=f"adoption-preflight-{status.lower()}"))
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["data"]["adoption_status"], status)
                self.assertEqual(result["data"]["error_category"], "APPLY_PREFLIGHT_FAILED")
                self.assertEqual(result["data"]["error_code"], expected_code)
                self.assertEqual(result["data"]["stage"], "bootstrap_apply_preflight")
                self.assertFalse(result["data"]["writes_performed"])
                self.assertTrue(result["data"]["no_writes"])
                self.assertNotIn("reconciliation_required", result["data"])

    def test_unknown_apply_result_with_explicit_no_write_is_error_and_preserves_safe_details(self):
        for no_write_fields in (
            {"no_writes": True},
            {"writes_performed": False},
        ):
            with self.subTest(no_write_fields=no_write_fields):
                self.apply_module.create_adoption_pr = lambda *args, **kwargs: {
                    "status": "UNKNOWN_PRECONDITION",
                    "reason": "NO_WRITE_PRECONDITION",
                    "message": "destination preflight did not perform a write",
                    **no_write_fields,
                }
                result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
                    plan_digest=DIGEST, idempotency_key="adoption-unknown-no-write-0001"))
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["data"]["adoption_status"], "UNKNOWN_PRECONDITION")
                self.assertEqual(result["data"]["bootstrap_status"], "UNKNOWN_PRECONDITION")
                self.assertEqual(result["data"]["bootstrap_reason"], "NO_WRITE_PRECONDITION")
                self.assertEqual(result["data"]["bootstrap_message"], "destination preflight did not perform a write")
                self.assertEqual(result["data"]["error_code"], "APPLY_RESULT_UNCLASSIFIED_NO_WRITE")
                self.assertFalse(result["data"]["writes_performed"])
                self.assertTrue(result["data"]["no_writes"])
                self.assertFalse(result["data"]["reconciliation_required"])
                self.assertFalse(result["data"]["writes_may_have_occurred"])

    def test_unknown_no_write_apply_result_redacts_credential_diagnostic(self):
        secret = "ghp_" + "A" * 40
        self.apply_module.create_adoption_pr = lambda *args, **kwargs: {
            "status": "UNKNOWN_PRECONDITION",
            "reason": "TOKEN_REJECTED",
            "message": f"GitHub token {secret} rejected",
            "no_writes": True,
        }
        result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-unknown-no-write-0002"))
        self.assertEqual(result["status"], "error")
        self.assertEqual(
            result["data"]["bootstrap_message"],
            "[redacted credential-bearing exception detail]",
        )
        self.assertNotIn(secret, str(result))

    def test_unknown_apply_result_with_possible_or_conflicting_writes_remains_partial(self):
        for flags in (
            {},
            {"writes_performed": True},
            {"no_writes": False, "writes_performed": False},
            {"no_writes": True, "writes_performed": True},
        ):
            with self.subTest(flags=flags):
                self.apply_module.create_adoption_pr = lambda *args, **kwargs: {
                    "status": "UNKNOWN_RESULT",
                    **flags,
                }
                result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
                    plan_digest=DIGEST, idempotency_key="adoption-unknown-possible-write-0003"))
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["data"]["error_code"], "APPLY_RESULT_UNCLASSIFIED")
                self.assertTrue(result["data"]["reconciliation_required"])
                self.assertTrue(result["data"]["writes_may_have_occurred"])
                self.assertNotIn("no_writes", result["data"])

    def test_github_api_error_preserves_allowlisted_http_status(self):
        error_type = type("GitHubAPIError", (RuntimeError,), {})
        forbidden = error_type("GitHub API HTTP 403: Resource not accessible by integration")
        forbidden.status_code = 403
        failure = _adapter_error(forbidden, "template_update_apply")
        self.assertEqual(failure.category, "ACCESS_DENIED")
        self.assertEqual(failure.error_code, "GITHUB_HTTP_403")
        self.assertIn("HTTP 403", failure.summary)

        protected = error_type("GitHub API HTTP 422: protected branch update failed")
        protected.status_code = 422
        failure = _adapter_error(protected, "template_update_apply")
        self.assertEqual(failure.category, "GITHUB_API_ERROR")
        self.assertEqual(failure.error_code, "GITHUB_HTTP_422")
        self.assertIn("HTTP 422", failure.summary)
        self.assertIn("protected branch update failed", failure.summary)

        missing = error_type("GitHub API HTTP 404: Not Found")
        missing.status_code = 404
        failure = _adapter_error(missing, "template_update_apply")
        self.assertEqual(failure.error_code, "GITHUB_HTTP_404")

    def test_github_graphql_error_has_stable_code_and_safe_detail(self):
        error_type = type("GitHubAPIError", (RuntimeError,), {})
        failure = _adapter_error(error_type("GitHub GraphQL request failed: validation error"), "bootstrap_preview")
        self.assertEqual(failure.category, "GRAPHQL_ERROR")
        self.assertEqual(failure.error_code, "GITHUB_GRAPHQL_ERROR")
        self.assertIn("validation error", failure.summary)

    def test_github_api_error_redacts_credential_details_but_keeps_status(self):
        error_type = type("GitHubAPIError", (RuntimeError,), {})
        secret = "ghp_" + "A" * 40
        failure = error_type(f"GitHub API HTTP 422: token={secret}")
        failure.status_code = 422
        result = _adapter_error(failure, "template_update_apply")
        self.assertEqual(result.error_code, "GITHUB_HTTP_422")
        self.assertIn("[redacted credential-bearing exception detail]", result.summary)
        self.assertNotIn(secret, result.summary)

    def test_typed_bootstrap_qualification_error_preserves_exact_category_and_code(self):
        error = BootstrapAdapterError(
            "GATEWAY_QUALIFICATION_FAILED",
            "gateway_child_qualification",
            "The pinned Gateway or its App installation could not be qualified for this exact target.",
            error_code="GATEWAY_SOURCE_READ_UNAVAILABLE",
        )
        mapped = _adapter_error(error, "bootstrap_preview")
        self.assertIs(mapped, error)
        self.assertEqual(mapped.category, "GATEWAY_QUALIFICATION_FAILED")
        self.assertEqual(mapped.stage, "gateway_child_qualification")
        self.assertEqual(mapped.error_code, "GATEWAY_SOURCE_READ_UNAVAILABLE")

    def test_unsupported_destination_branch_policy_is_a_stable_deferred_conflict(self):
        failure = _adapter_error(
            ValueError("DESTINATION_BRANCH_POLICY_UNSUPPORTED"),
            "template_update_preview",
        )
        self.assertEqual(failure.category, "DESTINATION_CONFLICT")
        self.assertEqual(failure.error_code, "DESTINATION_BRANCH_POLICY_UNSUPPORTED")
        self.assertIn("machine-readable contract", failure.summary)
        self.assertNotIn("github-repository-bootstrap/", failure.summary)

    def test_unexpected_preview_exception_includes_safe_diagnostic(self):
        failure = _adapter_error(
            TypeError("combine_composite_plan() missing required destination_base_sha"),
            "bootstrap_preview",
        )
        self.assertEqual(failure.category, "INTERNAL_ERROR")
        self.assertEqual(failure.error_code, "BOOTSTRAP_UNEXPECTED_EXCEPTION")
        self.assertIn("TypeError", failure.summary)
        self.assertIn("missing required destination_base_sha", failure.summary)

    def test_unexpected_preview_exception_redacts_credentials(self):
        secret = "ghp_" + "A" * 40
        failure = _adapter_error(
            RuntimeError(f"GitHub token {secret} rejected"),
            "bootstrap_preview",
        )
        self.assertEqual(failure.error_code, "BOOTSTRAP_UNEXPECTED_EXCEPTION")
        self.assertIn("[redacted credential-bearing exception detail]", failure.summary)
        self.assertNotIn(secret, failure.summary)

    def test_unexpected_apply_exception_includes_safe_diagnostic(self):
        def fail(*args, **kwargs):
            raise TypeError("combine_composite_plan() missing required destination_base_sha")
        self.apply_module.create_adoption_pr = fail
        result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-run-0011"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["data"]["error_type"], "TypeError")
        self.assertIn("missing required destination_base_sha", result["data"]["error_detail"])
        self.assertTrue(result["data"]["writes_may_have_occurred"])
        self.assertTrue(result["data"]["reconciliation_required"])

    def test_unexpected_apply_exception_redacts_credential_details(self):
        secret = "ghp_" + "A" * 40
        self.apply_module.create_adoption_pr = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError(f"GitHub token {secret} rejected")
        )
        result = self.run_adapter(self.request("apply", destination_base_sha=BASE,
            plan_digest=DIGEST, idempotency_key="adoption-run-0012"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["data"]["error_type"], "RuntimeError")
        self.assertEqual(result["data"]["error_detail"], "[redacted credential-bearing exception detail]")
        self.assertNotIn(secret, str(result))

    def test_ambiguous_apply_failure_is_partial_and_retry_reconciles_exact_pr(self):
        first=self.run_adapter(self.request("apply",destination_base_sha=BASE,
            plan_digest=DIGEST,idempotency_key="adoption-run-0001"))
        self.assertEqual(first["status"],"partial")
        self.assertTrue(first["data"]["reconciliation_required"])
        self.assertTrue(first["data"]["writes_may_have_occurred"])
        second=self.run_adapter(self.request("apply",destination_base_sha=BASE,
            plan_digest=DIGEST,idempotency_key="adoption-run-0002"))
        self.assertEqual(second["status"],"ok")
        self.assertEqual(second["data"]["adoption_status"],"EXISTING_PR")
        self.assertTrue(second["data"]["read_back_verified"])
        self.assertEqual(self.last_expected_plan_id, "f"*64)

if __name__=="__main__":
    unittest.main()
