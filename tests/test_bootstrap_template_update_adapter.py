from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from gateway.api_contract import (
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
    BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS,
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS,
    BOOTSTRAP_TEMPLATE_UPDATE_THREE_VALUE_SOURCE_COMMITS,
)
from gateway.bootstrap_template_update import (
    execute,
    _call_with_template_update_source_compat,
    _install_informational_branch_policy_overlay,
    _reconcile_prewrite_apply_failure,
)
from gateway.result_rendering import render_result_json, render_result_summary
from gateway.task import TaskError

REPOSITORY = "example-org/example-repo"
BASE = "b" * 40
DIGEST = "c" * 64
KEY = "template-update-v1:" + "d" * 64
TARGET_TOKEN = "target-app-installation-token"
CHILD_TOKEN = "separate-read-only-child-token"


class BootstrapTemplateUpdateAdapterTests(unittest.TestCase):
    def test_informational_policy_documents_are_filtered_without_mutating_destination_entries(self):
        module = types.ModuleType("template_update")
        observed = {}

        def loader(repository, entries, cache, *, source_entries=None):
            observed["repository"] = repository
            observed["entries"] = entries
            observed["cache"] = cache
            observed["source_entries"] = source_entries
            return {"contract": "bootstrap-default"}

        module.load_destination_branch_policy = loader
        original_entries = {
            "scripts/check_branch_name.py": {"sha256": "validator"},
            "scripts/branch_name_policy.py": {"sha256": "loader"},
            ".github/workflows/branch-name-enforcement.yml": {"sha256": "workflow"},
            ".github/hooks/branch-name-enforcement.json": {"sha256": "hook"},
            "docs/branch-naming-policy.md": {"sha256": "custom-doc"},
            ".agents/skills/branch-naming/SKILL.md": {"sha256": "custom-skill"},
        }
        original_snapshot = dict(original_entries)
        cache = {"scripts/check_branch_name.py": b"validator"}
        source_entries = {
            "scripts/check_branch_name.py": {"sha256": "validator"},
            "docs/branch-naming-policy.md": {"sha256": "source-doc"},
            ".agents/skills/branch-naming/SKILL.md": {"sha256": "source-skill"},
        }

        self.assertTrue(_install_informational_branch_policy_overlay(module))
        result = module.load_destination_branch_policy(
            REPOSITORY, original_entries, cache, source_entries=source_entries
        )

        self.assertEqual(result, {"contract": "bootstrap-default"})
        self.assertEqual(observed["repository"], REPOSITORY)
        self.assertEqual(
            set(observed["entries"]),
            {
                "scripts/check_branch_name.py",
                "scripts/branch_name_policy.py",
                ".github/workflows/branch-name-enforcement.yml",
                ".github/hooks/branch-name-enforcement.json",
            },
        )
        self.assertEqual(original_entries, original_snapshot)
        self.assertIs(observed["cache"], cache)
        self.assertIs(observed["source_entries"], source_entries)

    def test_matching_informational_documents_remain_in_policy_contract(self):
        module = types.ModuleType("template_update")
        observed = {}

        def loader(repository, entries, cache, *, source_entries=None):
            observed["entries"] = entries
            return {"contract": "bootstrap-default"}

        module.load_destination_branch_policy = loader
        entries = {"docs/branch-naming-policy.md": {"sha256": "same-doc"}}
        source_entries = {"docs/branch-naming-policy.md": {"sha256": "same-doc"}}
        _install_informational_branch_policy_overlay(module)
        module.load_destination_branch_policy(
            REPOSITORY, entries, {}, source_entries=source_entries
        )
        self.assertIs(observed["entries"], entries)

    def test_existing_attestation_is_passed_through_unchanged(self):
        module = types.ModuleType("template_update")
        observed = {}

        def loader(repository, entries, cache, *, source_entries=None):
            observed["entries"] = entries
            return {"contract": "destination-branch-attestation-v1"}

        module.load_destination_branch_policy = loader
        entries = {
            ".github/branch-policy.json": {"sha256": "attestation"},
            "docs/branch-naming-policy.md": {"sha256": "custom-doc"},
        }
        _install_informational_branch_policy_overlay(module)
        result = module.load_destination_branch_policy(REPOSITORY, entries, {})

        self.assertEqual(result, {"contract": "destination-branch-attestation-v1"})
        self.assertIs(observed["entries"], entries)

    def test_custom_enforcement_files_remain_visible_to_pinned_policy_loader(self):
        module = types.ModuleType("template_update")
        observed = {}

        def loader(repository, entries, cache, *, source_entries=None):
            observed["entries"] = entries
            if entries.get(".github/workflows/branch-name-enforcement.yml", {}).get("sha256") != "pinned":
                raise ValueError("DESTINATION_BRANCH_POLICY_UNSUPPORTED")
            return {"contract": "bootstrap-default"}

        module.load_destination_branch_policy = loader
        entries = {
            ".github/workflows/branch-name-enforcement.yml": {"sha256": "custom-enforcement"},
            "docs/branch-naming-policy.md": {"sha256": "custom-doc"},
        }
        source_entries = {"docs/branch-naming-policy.md": {"sha256": "pinned-doc"}}
        _install_informational_branch_policy_overlay(module)
        with self.assertRaisesRegex(ValueError, "DESTINATION_BRANCH_POLICY_UNSUPPORTED"):
            module.load_destination_branch_policy(
                REPOSITORY, entries, {}, source_entries=source_entries
            )
        self.assertIn(".github/workflows/branch-name-enforcement.yml", observed["entries"])
        self.assertNotIn("docs/branch-naming-policy.md", observed["entries"])

    def test_three_value_contract_is_preserved_for_current_source_and_restored(self):
        adoption = types.ModuleType("adoption")
        source = {"repository": "mojtaba-arvin/github-agent-gateway"}
        capabilities = {"base": b"capabilities"}
        routing = {"base": b"routing"}
        original = lambda *_args, **_kwargs: (source, capabilities, routing)
        adoption.load_gateway_source_contract = original
        with patch.dict("sys.modules", {"adoption": adoption}):
            result = _call_with_template_update_source_compat(
                lambda **kwargs: adoption.load_gateway_source_contract("root", kwargs["source_commit"]),
                source_commit=BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            )
        self.assertIn(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_THREE_VALUE_SOURCE_COMMITS)
        self.assertEqual(result, (source, capabilities, routing))
        self.assertIs(adoption.load_gateway_source_contract, original)

    def test_current_and_historical_three_value_sources_keep_full_contract(self):
        three_value_sources = (
            "75fb12ba67215479cb8a706900b64f2b5318c1fc",
            "9e297a267ea102606bc31cdea201d23c57e8c0a8",
            "20bbb2863a341c8cf78095afef59fff6f3b9f6b7",
            "876d8c1164c120be2a3c0fba8c6c67045ab32bc2",
            "052716a23467266e4e081dc3482a72f58100dde3",
            "ff348abf385b83321c51c683806499839613e701",
            "73cb813f298f8d1a7a72ec80e6c1bf401ac341ff",
            "7851d6633de8749b8567cd02bcc12e2fa36025fd",
        )
        adoption = types.ModuleType("adoption")
        source = {"repository": "mojtaba-arvin/github-agent-gateway"}
        capabilities = {"base": b"capabilities"}
        routing = {"base": b"routing"}
        original = lambda *_args, **_kwargs: (source, capabilities, routing)
        adoption.load_gateway_source_contract = original
        with patch.dict("sys.modules", {"adoption": adoption}):
            for source_commit in three_value_sources:
                with self.subTest(source_commit=source_commit):
                    self.assertIn(source_commit, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS)
                    self.assertIn(source_commit, BOOTSTRAP_TEMPLATE_UPDATE_THREE_VALUE_SOURCE_COMMITS)
                    result = _call_with_template_update_source_compat(
                        lambda **kwargs: adoption.load_gateway_source_contract("root", kwargs["source_commit"]),
                        source_commit=source_commit,
                    )
                    self.assertEqual(result, (source, capabilities, routing))
        self.assertIs(adoption.load_gateway_source_contract, original)

    def test_apply_compatibility_selector_uses_preview_source_without_forwarding_adapter_metadata(self):
        adoption = types.ModuleType("adoption")
        source = {"repository": "mojtaba-arvin/github-agent-gateway"}
        capabilities = {"base": b"capabilities"}
        routing = {"base": b"routing"}
        original = lambda *_args, **_kwargs: (source, capabilities, routing)
        adoption.load_gateway_source_contract = original

        def apply_callback():
            return adoption.load_gateway_source_contract("root", BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)

        with patch.dict("sys.modules", {"adoption": adoption}):
            result = _call_with_template_update_source_compat(
                apply_callback,
                compat_source_commit=BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            )
        self.assertEqual(result, (source, capabilities, routing))
        self.assertIs(adoption.load_gateway_source_contract, original)

    def test_apply_compatibility_selector_keeps_historical_two_value_contract(self):
        adoption = types.ModuleType("adoption")
        source = {"repository": "mojtaba-arvin/github-agent-gateway"}
        capabilities = {"base": b"capabilities"}
        routing = {"base": b"routing"}
        original = lambda *_args, **_kwargs: (source, capabilities, routing)
        adoption.load_gateway_source_contract = original
        historical = "4aef0587d5adb5b06a1f2405c0f9f803ea65346d"
        with patch.dict("sys.modules", {"adoption": adoption}):
            result = _call_with_template_update_source_compat(
                lambda: adoption.load_gateway_source_contract("root", historical),
                compat_source_commit=historical,
            )
        self.assertEqual(result, (source, capabilities))
        self.assertIs(adoption.load_gateway_source_contract, original)

    def test_historical_two_value_consumer_gets_compatibility_view(self):
        adoption = types.ModuleType("adoption")
        source = {"repository": "mojtaba-arvin/github-agent-gateway"}
        capabilities = {"base": b"capabilities"}
        routing = {"base": b"routing"}
        original = lambda *_args, **_kwargs: (source, capabilities, routing)
        adoption.load_gateway_source_contract = original
        with patch.dict("sys.modules", {"adoption": adoption}):
            result = _call_with_template_update_source_compat(
                lambda **kwargs: adoption.load_gateway_source_contract("root", kwargs["source_commit"]),
                source_commit="4aef0587d5adb5b06a1f2405c0f9f803ea65346d",
            )
        self.assertEqual(result, (source, capabilities))
        self.assertIs(adoption.load_gateway_source_contract, original)

    def test_two_value_bootstrap_source_contract_remains_compatible(self):
        adoption = types.ModuleType("adoption")
        source = {"repository": "mojtaba-arvin/github-agent-gateway"}
        capabilities = {"base": b"capabilities"}
        original = lambda *_args, **_kwargs: (source, capabilities)
        adoption.load_gateway_source_contract = original
        with patch.dict("sys.modules", {"adoption": adoption}):
            result = _call_with_template_update_source_compat(
                lambda **kwargs: adoption.load_gateway_source_contract("root", kwargs["source_commit"]),
                source_commit="8d41897a096cb8377b26150914ca40a962114134",
            )
        self.assertEqual(result, (source, capabilities))
        self.assertIs(adoption.load_gateway_source_contract, original)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "bootstrap-source"
        scripts = self.root / "scripts" / "github-repository-bootstrap"
        scripts.mkdir(parents=True)
        for name in (
            "adoption.py",
            "adoption_contract.py",
            "template_update.py",
            "template_update_contract.py",
            "github_api_client.py",
        ):
            (scripts / name).write_text("# test source stub\n", encoding="utf-8")
        self.client = object()
        self.child = {
            "target": {
                "repository": REPOSITORY,
                "default_branch": "main",
                "destination_base_sha": BASE,
            }
        }
        self.preview = {
            "schema_version": 1,
            "status": "READY",
            "target_repository": REPOSITORY,
            "source_repository": "mojtaba-arvin/github-repository-bootstrap",
            "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            "destination_base_sha": BASE,
            "plan_digest": DIGEST,
            "idempotency_key": KEY,
            "changed_paths": [".agents/skills/example/SKILL.md"],
            "no_writes": True,
            "writes_performed": False,
            "plan": {
                "status": "READY",
                "plan_id": DIGEST,
                "default_branch": "main",
                "destination_base_sha": BASE,
                "summary": {"create": 1, "preserve": 3},
                "ownership": {"preserved_destination_owners": {"README.md": "repository-owned"}},
            },
        }
        self.preview_function = Mock(return_value=self.preview)
        self.apply_function = Mock(return_value={
            "status": "PULL_REQUEST_CREATED",
            "pull_request_number": 99,
            "pull_request_url": "https://github.com/example-org/example-repo/pull/99",
            "head_sha": "e" * 40,
            "verified_paths": [".agents/skills/example/SKILL.md"],
            "writes_performed": True,
            "result": {"status": "PULL_REQUEST_CREATED"},
        })
        api_module = types.ModuleType("github_api_client")
        api_module.current_github_api_client = lambda: self.client
        contract_module = types.ModuleType("template_update_contract")
        contract_module.preview_template_update = self.preview_function
        contract_module.apply_template_update = self.apply_function
        self.template_module = types.ModuleType("template_update")
        self.template_module.graphql_ref = Mock()
        self.template_module.graphql_commit = Mock()
        self.template_module.graphql_pull = Mock()
        self.template_module.graphql_issue = Mock()
        self.template_module.tree_map = Mock()
        self.template_module.decode_blob = Mock()
        self.template_module.sha256 = Mock()
        self.modules = patch.dict(os.environ, {
            "BOOTSTRAP_SOURCE_ROOT": str(self.root),
            "GH_APP_TOKEN": TARGET_TOKEN,
            "GH_TOKEN": TARGET_TOKEN,
            "GATEWAY_CHILD_APP_TOKEN": CHILD_TOKEN,
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.sys_modules = patch.dict("sys.modules", {
            "github_api_client": api_module,
            "template_update_contract": contract_module,
            "template_update": self.template_module,
        })
        self.sys_modules.start()
        self.addCleanup(self.sys_modules.stop)
        self.addCleanup(self.temp.cleanup)

    def request(self, mode, **extra):
        params = {
            "contract_version": 1,
            "operation": mode,
            "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            **extra,
        }
        return SimpleNamespace(repository=REPOSITORY, params=params, operation="bootstrap.adoption")

    @contextmanager
    def client_context(self, *args, **kwargs):
        yield self.client

    def execute_with_mocks(self, request):
        with patch("gateway.bootstrap_template_update._git", side_effect=lambda root, *args: (
            request.params["source_commit"]
            if args[:2] == ("rev-parse", "HEAD")
            else "https://github.com/mojtaba-arvin/github-repository-bootstrap"
        )):
            with patch("gateway.bootstrap_template_update._bootstrap_client_context", self.client_context):
                with patch("gateway.bootstrap_template_update._build_child_result", return_value=self.child):
                    with patch("gateway.bootstrap_template_update._preview_target_context", return_value=("main", BASE)):
                        with patch("gateway.bootstrap_template_update._actor_commit_identity", return_value={
                            "name": "Test Gateway Actor", "email": "gateway-test@example.invalid"
                        }):
                            return execute(
                                request,
                                target_app_token=TARGET_TOKEN,
                                child_app_token=CHILD_TOKEN,
                                gateway_token="gateway-source-read-token",
                                target_app_id=6081322,
                                target_installation_id=189590100,
                                target_repository_id=4242,
                            )


    def test_compact_plan_binding_fields_survive_bounded_issue_rendering(self):
        workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "gateway-inbox-apply.yml"
        content = workflow.read_text(encoding="utf-8")
        self.assertIn("from gateway.result_rendering import render_result_json", content)
        self.assertIn("rendered=render_result_json(result)", content)
        self.assertNotIn("...[result truncated]", content)

        plan = {
            "file_decisions": [
                {"path": f".agents/generated/{index:03d}.md", "summary": "x" * 100}
                for index in range(120)
            ]
        }
        result = {
            "status": "ok",
            "data": {
                "adoption_status": "TEMPLATE_UPDATE_READY",
                "changed_paths": [".agents/generated/example.md"],
                "default_branch": "main",
                "destination_base_sha": BASE,
                "idempotency_key": KEY,
                "no_writes": True,
                "plan": plan,
                "plan_digest": DIGEST,
            },
        }
        rendered = render_result_json(result)
        self.assertIn(BASE, rendered)
        self.assertIn(DIGEST, rendered)
        self.assertIn(KEY, rendered)
        self.assertLess(rendered.index('"destination_base_sha"'), rendered.index('"plan"'))
        self.assertLess(rendered.index('"plan_digest"'), rendered.index('"plan"'))
        self.assertLess(rendered.index('"idempotency_key"'), rendered.index('"plan"'))
        self.assertEqual(json.loads(rendered)["data"]["plan"], plan)
        with self.assertRaisesRegex(ValueError, "refusing partial JSON"):
            render_result_json(result, max_chars=10)

    def test_oversized_result_summary_preserves_preview_bindings_and_artifact(self):
        result = {
            "status": "ok",
            "operation": "bootstrap.adoption",
            "request_id": "large-preview",
            "repository": "owner/repo",
            "capability_id": "GH-021",
            "data": {
                "adoption_status": "TEMPLATE_UPDATE_READY",
                "destination_base_sha": BASE,
                "plan_digest": DIGEST,
                "idempotency_key": KEY,
                "no_writes": True,
                "writes_performed": False,
                "changed_paths": [f"managed/{index}.md" for index in range(200)],
                "plan": {
                    "status": "READY",
                    "file_decision_summary": {"total": 200, "preserved": 200},
                    "conflicts": [],
                    "file_decisions": [
                        {"path": f"managed/{index}.md", "details": "x" * 1000}
                        for index in range(200)
                    ],
                },
            },
        }
        rendered = render_result_summary(
            result,
            artifact_url="https://github.com/owner/repo/actions/runs/123/artifacts/456",
            artifact_sha256="sha256:abc123",
            artifact_size_bytes=987654,
        )
        summary = json.loads(rendered)
        self.assertEqual(summary["data"]["destination_base_sha"], BASE)
        self.assertEqual(summary["data"]["plan_digest"], DIGEST)
        self.assertEqual(summary["data"]["idempotency_key"], KEY)
        self.assertTrue(summary["data"]["no_writes"])
        self.assertEqual(summary["data"]["changed_paths"]["count"], 200)
        self.assertEqual(summary["data"]["plan_summary"]["file_decision_summary"]["total"], 200)
        self.assertEqual(
            summary["complete_result_artifact"]["url"],
            "https://github.com/owner/repo/actions/runs/123/artifacts/456",
        )
        self.assertLess(len(rendered), 60_000)
        with self.assertRaisesRegex(ValueError, "refusing partial JSON"):
            render_result_json(result)

    def test_result_renderer_preserves_non_preview_result_shapes(self):
        result = {
            "status": "ok",
            "data": {"run_id": 123, "run_url": "https://github.com/example/repo/actions/runs/123"},
        }
        self.assertEqual(json.loads(render_result_json(result)), result)

    def test_historical_dev34_source_remains_supported(self):
        historical_source = "8d41897a096cb8377b26150914ca40a962114134"
        self.assertIn(historical_source, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS)
        request = self.request("template_update_preview")
        request.params["source_commit"] = historical_source
        self.preview["source_commit"] = historical_source
        result = self.execute_with_mocks(request)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.preview_function.call_args.kwargs["source_commit"], historical_source)

    def test_blocked_preview_preserves_safe_error_code_and_aggregated_conflict_reasons(self):
        self.preview.update({
            "status": "BLOCKED",
            "conflicts": [
                {"path": "private/internal/path-a", "reason": "SOURCE_OWNERSHIP_RETIRED"},
                {"path": "private/internal/path-b", "reason": "SOURCE_OWNERSHIP_RETIRED"},
                {"path": "private/internal/path-c", "reason": "DESTINATION_MANIFEST_INVALID"},
            ],
        })
        result = self.execute_with_mocks(self.request("template_update_preview"))
        self.assertEqual(result["status"], "error")
        data = result["data"]
        self.assertEqual(data["adoption_status"], "BLOCKED")
        self.assertEqual(data["error_code"], "DESTINATION_CONFLICTS")
        self.assertEqual(
            data["summary"],
            "Destination conflicts: DESTINATION_MANIFEST_INVALID=1, SOURCE_OWNERSHIP_RETIRED=2",
        )
        self.assertTrue(data["no_writes"])
        self.assertFalse(data["writes_performed"])
        rendered = json.dumps(data, sort_keys=True)
        self.assertNotIn("private/internal/path", rendered)

    def test_blocked_preview_forwards_validated_error_code(self):
        self.preview.update({
            "status": "BLOCKED",
            "error_codes": ["GATEWAY_WORKFLOW_COMPATIBILITY_FAILED"],
            "conflicts": [{"path": "private/internal/path", "reason": "not-a-safe-code"}],
        })
        result = self.execute_with_mocks(self.request("template_update_preview"))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["error_code"], "GATEWAY_WORKFLOW_COMPATIBILITY_FAILED")
        self.assertNotIn("private/internal/path", json.dumps(result["data"]))

    def test_preview_is_read_only_and_returns_bound_digest_and_key(self):
        result = self.execute_with_mocks(self.request("template_update_preview"))
        self.assertEqual(result["status"], "ok")
        data = result["data"]
        self.assertEqual(data["adoption_status"], "TEMPLATE_UPDATE_READY")
        self.assertEqual(data["destination_base_sha"], BASE)
        self.assertEqual(data["plan_digest"], DIGEST)
        self.assertEqual(data["plan"]["plan_digest"], DIGEST)
        self.assertEqual(data["idempotency_key"], KEY)
        self.assertTrue(data["no_writes"])
        self.assertFalse(data["writes_performed"])
        self.preview_function.assert_called_once()
        self.assertIs(self.preview_function.call_args.kwargs["github_api_client"], self.client)
        self.assertIs(self.preview_function.call_args.kwargs["gateway_child_result"], self.child)

    def test_preview_exposes_compact_full_file_audit_within_comment_budget(self):
        plan = self.preview["plan"]
        changed_paths = [f".agents/skills/generated-{index:02d}/SKILL.md" for index in range(40)]
        preserved_paths = [f"docs/preserved-{index:02d}.md" for index in range(27)]
        source = [
            {"path": path, "expected_sha256": "a" * 64, "actual_sha256": "a" * 64, "mode": "100644", "owner": "bootstrap-managed"}
            for path in changed_paths
        ]
        destination = [
            {"path": path, "expected_sha256": "b" * 64, "actual_sha256": "b" * 64, "mode": "100644", "owner": "repository-owned"}
            for path in changed_paths
        ] + [
            {"path": path, "expected_sha256": "c" * 64, "actual_sha256": "c" * 64, "mode": "100644", "owner": "repository-owned"}
            for path in preserved_paths
        ]
        decisions = [
            {
                "path": path, "decision": "UPDATE", "status": "MATCH",
                "source_sha256": "a" * 64, "destination_sha256": "b" * 64,
                "before_sha256": "b" * 64, "after_sha256": "a" * 64,
                "source_mode": "100644", "before_mode": "100644", "after_mode": "100644",
            }
            for path in changed_paths
        ]
        reconciliation = [{"path": "AGENTS.md", "status": "verified", "merge_base_sha": "e" * 40}]
        plan.update({
            "source_verification": source,
            "destination_verification": destination,
            "reconciliation_evidence": reconciliation,
            "agents_integration": {"status": "ready", "files": ["AGENTS.md"]},
            "preserved_destination_paths": preserved_paths,
            "ownership": {"preserved_destination_owners": {}},
            "manifest_sha256": "f" * 64,
            "existing_pr": {"pull_request_number": 98, "merge_base_sha": "e" * 40, "pr_delta": []},
            "preview_report": {
                "schema_version": 1,
                "hash_verification": {"status": "passed", "independent_implementations": 2},
                "counts": {"source": 40, "destination": 67},
                "file_changes": decisions,
            },
            "operations": [{"path": "private.bin", "content_base64": "c2VjcmV0LXBheWxvYWQ="}],
        })
        self.preview["changed_paths"] = changed_paths
        result = self.execute_with_mocks(self.request("template_update_preview"))
        compact = result["data"]["plan"]
        for key in (
            "reconciliation_evidence", "agents_integration", "hash_verification",
            "verification_counts", "file_decisions", "file_ownership",
            "preserved_destination_paths", "manifest_sha256", "existing_pr",
        ):
            with self.subTest(key=key):
                self.assertIn(key, compact)
        self.assertNotIn("source_verification", compact)
        self.assertNotIn("destination_verification", compact)
        self.assertNotIn("ownership", compact)
        self.assertEqual(len(compact["file_decisions"]), 40)
        self.assertEqual(len(compact["file_ownership"]), 40)
        self.assertEqual(compact["file_decisions"][0]["before_sha256"], "b" * 64)
        self.assertEqual(compact["file_decisions"][0]["after_sha256"], "a" * 64)
        self.assertEqual(compact["file_decision_summary"]["updates"], 40)
        self.assertEqual(compact["file_decision_summary"]["preserved"], 27)
        self.assertEqual(compact["plan_digest"], DIGEST)
        self.assertEqual(compact["file_ownership"][changed_paths[0]]["source_owner"], "bootstrap-managed")
        self.assertEqual(compact["file_ownership"][changed_paths[0]]["destination_owner"], "repository-owned")
        self.assertEqual(compact["existing_pr"]["merge_base_sha"], "e" * 40)
        self.assertEqual(compact["hash_verification"]["status"], "passed")
        self.assertNotIn("preview_report", compact)
        self.assertNotIn("operations", compact)
        self.assertNotIn("c2VjcmV0LXBheWxvYWQ=", repr(compact))
        self.assertLess(len(json.dumps(result["data"], sort_keys=True)), 35000)

    def test_apply_bindings_survive_comment_truncation_before_large_preview_arrays(self):
        plan = self.preview["plan"]
        changed_paths = [f".agents/skills/generated-{index:04d}/SKILL.md" for index in range(800)]
        decisions = [
            {
                "path": path, "decision": "UPDATE", "status": "MATCH",
                "source_sha256": "a" * 64, "destination_sha256": "b" * 64,
                "before_sha256": "b" * 64, "after_sha256": "a" * 64,
                "source_mode": "100644", "before_mode": "100644", "after_mode": "100644",
            }
            for path in changed_paths
        ]
        plan.update({
            "source_verification": [
                {"path": path, "expected_sha256": "a" * 64, "actual_sha256": "a" * 64,
                 "mode": "100644", "owner": "bootstrap-managed"}
                for path in changed_paths
            ],
            "destination_verification": [
                {"path": path, "expected_sha256": "b" * 64, "actual_sha256": "b" * 64,
                 "mode": "100644", "owner": "repository-owned"}
                for path in changed_paths
            ],
            "ownership": {"preserved_destination_owners": {}},
            "preview_report": {
                "schema_version": 1,
                "hash_verification": {"status": "passed", "independent_implementations": 2},
                "counts": {"source": len(changed_paths), "destination": len(changed_paths)},
                "file_changes": decisions,
            },
        })
        self.preview["changed_paths"] = changed_paths

        result = self.execute_with_mocks(self.request("template_update_preview"))
        data = result["data"]
        compact = data["plan"]
        serialized = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        self.assertGreater(len(serialized.encode("utf-8")), 42_716)
        retained_prefix = serialized.encode("utf-8")[:42_716].decode("utf-8", errors="ignore")
        for key, value in (
            ("destination_base_sha", BASE),
            ("plan_digest", DIGEST),
            ("idempotency_key", KEY),
        ):
            with self.subTest(key=key):
                self.assertIn(f'"{key}":"{value}"', retained_prefix)

        compact_json = json.dumps(compact, separators=(",", ":"), ensure_ascii=False)
        array_position = compact_json.index('"file_decisions"')
        for key in ("plan_digest", "destination_base_sha", "idempotency_key"):
            with self.subTest(compact_key=key):
                self.assertLess(compact_json.index(f'"{key}"'), array_position)
        self.assertEqual(compact["plan_digest"], DIGEST)
        self.assertEqual(compact["destination_base_sha"], BASE)
        self.assertEqual(compact["idempotency_key"], KEY)

    def test_apply_exception_with_empty_target_journal_and_unchanged_base_is_retryable_no_write(self):
        self.client = SimpleNamespace(mutation_evidence=[])
        self.template_module.graphql_ref.return_value = {"target": {"oid": BASE}}
        self.apply_function.side_effect = ValueError("not enough values to unpack (expected 3, got 2)")
        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))
        self.assertEqual(result["status"], "error")
        data = result["data"]
        self.assertEqual(data["adoption_status"], "FAILED_NO_TARGET_MUTATION")
        self.assertTrue(data["no_writes"])
        self.assertFalse(data["writes_performed"])
        self.assertTrue(data["retry_authorized"])
        self.assertTrue(data["reconciliation"]["verified"])
        self.assertEqual(data["reconciliation"]["verifier_id"], "gh021-no-target-mutation-v1")
        self.assertEqual(data["reconciliation"]["reachable_mutations"], 0)
        self.assertFalse(data["reconciliation"]["automatic_replay_allowed"])

    def test_prewrite_reconciliation_fails_closed_when_target_write_was_attempted(self):
        client = SimpleNamespace(mutation_evidence=[{"method": "POST", "path": "repos/example-org/example-repo/git/refs"}])
        self.template_module.graphql_ref.return_value = {"target": {"oid": BASE}}
        self.assertIsNone(_reconcile_prewrite_apply_failure(REPOSITORY, "main", BASE, client))

    def test_prewrite_reconciliation_fails_closed_when_default_branch_moved(self):
        client = SimpleNamespace(mutation_evidence=[])
        self.template_module.graphql_ref.return_value = {"target": {"oid": "f" * 40}}
        self.assertIsNone(_reconcile_prewrite_apply_failure(REPOSITORY, "main", BASE, client))

    def test_apply_requires_exact_preview_and_forwards_trusted_identity(self):
        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))
        self.assertEqual(result["status"], "ok")
        data = result["data"]
        self.assertEqual(data["adoption_status"], "PULL_REQUEST_CREATED")
        self.assertEqual(data["pull_request_number"], 99)
        self.assertEqual(data["head_sha"], "e" * 40)
        self.assertTrue(data["read_back_verified"])
        self.assertEqual(self.apply_function.call_args.kwargs["idempotency_key"], KEY)
        self.assertEqual(self.apply_function.call_args.kwargs["commit_identity"], {
            "name": "Test Gateway Actor", "email": "gateway-test@example.invalid"
        })

    def test_apply_rejects_stale_base_before_any_write(self):
        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            destination_base_sha="f" * 40,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["adoption_status"], "STALE_DESTINATION")
        self.assertTrue(result["data"]["no_writes"])
        self.apply_function.assert_not_called()

    def test_apply_rejects_stale_digest_before_any_write(self):
        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            destination_base_sha=BASE,
            plan_digest="f" * 64,
            idempotency_key=KEY,
        ))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["adoption_status"], "STALE_PLAN")
        self.apply_function.assert_not_called()

    def test_preview_only_source_commit_is_allowed_for_preview(self):
        preview_source = "7176bfa1abe557fa8dedac64aa273c56201ea761"
        self.assertIn(preview_source, BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS)
        request = self.request("template_update_preview")
        request.params["source_commit"] = preview_source
        self.preview["source_commit"] = preview_source
        result = self.execute_with_mocks(request)
        self.assertEqual(result["status"], "ok")
        self.preview_function.assert_called_once()

    def test_preview_only_source_commit_is_rejected_for_apply(self):
        preview_source = "7176bfa1abe557fa8dedac64aa273c56201ea761"
        self.assertIn(preview_source, BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS)
        request = self.request(
            "template_update_apply",
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        )
        request.params["source_commit"] = preview_source
        with self.assertRaisesRegex(TaskError, "source revision for this mode"):
            execute(
                request,
                target_app_token=TARGET_TOKEN,
                child_app_token=CHILD_TOKEN,
                gateway_token="gateway-source-read-token",
                target_app_id=6081322,
                target_installation_id=189590100,
                target_repository_id=4242,
            )
        self.apply_function.assert_not_called()

    def test_unpinned_source_commit_is_rejected(self):
        request = self.request("template_update_preview")
        request.params["source_commit"] = "f" * 40
        with self.assertRaises(TaskError):
            execute(
                request,
                target_app_token=TARGET_TOKEN,
                child_app_token=CHILD_TOKEN,
                gateway_token="gateway-source-read-token",
                target_app_id=6081322,
                target_installation_id=189590100,
                target_repository_id=4242,
            )


    def existing_pr_context(self):
        return {
            "pull_request_number": 398,
            "tracking_issue_number": 397,
            "head_branch": "chore/issue-397-bootstrap-adoption",
            "head_sha": "d" * 40,
        }

    def bind_existing_pr_preview(self, context):
        self.preview["existing_pr_context"] = dict(context)
        self.preview["plan"]["existing_pr"] = {
            **context,
            "base_branch": "main",
            "destination_base_sha": BASE,
            "merge_base_sha": BASE,
            "base_is_ancestor": True,
            "merge_policy": {
                "allowed_merge_methods": ["rebase"],
                "required_linear_history": False,
                "applicable_ruleset_ids": [27708604],
            },
            "pr_delta": [],
        }
        self.preview["plan"]["operations"] = [{
            "path": "bootstrap-manifest.json",
            "sha256": "a" * 64,
            "mode": "100644",
        }]

    def test_existing_adoption_pr_preview_forwards_and_returns_exact_binding(self):
        context = self.existing_pr_context()
        self.bind_existing_pr_preview(context)
        result = self.execute_with_mocks(self.request("template_update_preview", existing_pr=context))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.preview_function.call_args.kwargs["existing_pr_context"], context)
        self.assertEqual(result["data"]["plan"]["existing_pr"]["pull_request_number"], 398)
        self.assertTrue(result["data"]["no_writes"])

    def test_existing_adoption_pr_apply_updates_same_pr_without_creating_another(self):
        context = self.existing_pr_context()
        self.bind_existing_pr_preview(context)
        self.apply_function.return_value = {
            "status": "EXISTING_PR_UPDATED",
            "pull_request_number": 398,
            "pull_request_url": "https://github.com/example-org/example-repo/pull/398",
            "head_sha": "f" * 40,
            "verified_paths": ["AGENTS.md", "bootstrap-manifest.json"],
            "writes_performed": True,
            "no_writes": False,
            "result": {"status": "EXISTING_PR_UPDATED"},
        }
        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            existing_pr=context,
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["adoption_status"], "EXISTING_PR_UPDATED")
        self.assertEqual(result["data"]["pull_request_number"], 398)
        self.assertTrue(result["data"]["read_back_verified"])
        self.assertTrue(result["data"]["writes_performed"])
        self.assertEqual(self.apply_function.call_args.kwargs["idempotency_key"], KEY)

    def test_existing_adoption_pr_apply_reconciles_transient_readback_without_replay(self):
        context = self.existing_pr_context()
        self.bind_existing_pr_preview(context)
        branch_sha = "f" * 40
        marker = (
            f"Bootstrap-Existing-PR-Update: 398:397:{context['head_sha']}:"
            f"{BASE}:{DIGEST}:{KEY}"
        )
        stale_pull = {
            "state": "OPEN", "headRefName": context["head_branch"],
            "headRefOid": context["head_sha"], "baseRefName": "main",
            "headRepository": {"nameWithOwner": REPOSITORY},
            "baseRepository": {"nameWithOwner": REPOSITORY},
            "body": "Closes #397", "url": "https://github.com/example-org/example-repo/pull/398",
        }
        updated_pull = {**stale_pull, "headRefOid": branch_sha}
        self.apply_function.side_effect = RuntimeError(
            "existing PR read-back did not match the updated branch, head, and base"
        )
        self.template_module.graphql_ref.side_effect = lambda _repository, ref_name: {
            "target": {"oid": BASE if ref_name == "refs/heads/main" else branch_sha}
        }
        self.template_module.graphql_commit.return_value = {
            "message": marker,
            "parents": {"nodes": [{"oid": context["head_sha"]}]},
        }
        self.template_module.graphql_pull.side_effect = [stale_pull, updated_pull]
        self.template_module.graphql_issue.return_value = {
            "state": "OPEN", "body": "Machine correlation marker: adoption",
        }
        self.template_module.tree_map.return_value = (
            "tree-sha",
            {"bootstrap-manifest.json": {"type": "blob", "mode": "100644", "oid": "blob-sha"}},
        )
        self.template_module.decode_blob.return_value = b"manifest"
        self.template_module.sha256.return_value = "a" * 64

        with patch("gateway.bootstrap_template_update.time.sleep"):
            result = self.execute_with_mocks(self.request(
                "template_update_apply",
                existing_pr=context,
                destination_base_sha=BASE,
                plan_digest=DIGEST,
                idempotency_key=KEY,
            ))

        self.assertEqual(result["status"], "ok")
        data = result["data"]
        self.assertEqual(data["adoption_status"], "EXISTING_PR_UPDATED")
        self.assertTrue(data["read_back_verified"])
        self.assertTrue(data["reconciled_after_write"])
        self.assertEqual(data["head_sha"], branch_sha)
        self.assertEqual(data["parent_shas"], [context["head_sha"]])
        self.assertEqual(data["verified_paths"], ["bootstrap-manifest.json"])
        self.assertEqual(data["reconciliation_attempts"], 2)
        self.apply_function.assert_called_once()

    def test_existing_adoption_pr_apply_prefers_current_manifest_digest_over_old_pr_delta(self):
        context = self.existing_pr_context()
        self.bind_existing_pr_preview(context)
        branch_sha = "f" * 40
        old_digest = "b" * 64
        planned_digest = "c" * 64
        self.preview["plan"]["existing_pr"]["pr_delta"] = [{
            "path": "bootstrap-manifest.json",
            "action": "replace",
            "sha256": old_digest,
            "mode": "100644",
        }]
        self.preview["plan"]["manifest_update"] = {
            "path": "bootstrap-manifest.json",
            "sha256": planned_digest,
            "changed": True,
        }
        marker = (
            f"Bootstrap-Existing-PR-Update: 398:397:{context['head_sha']}:"
            f"{BASE}:{DIGEST}:{KEY}"
        )
        self.apply_function.side_effect = RuntimeError("post-write read-back unavailable")
        self.template_module.graphql_ref.side_effect = lambda _repository, ref_name: {
            "target": {"oid": BASE if ref_name == "refs/heads/main" else branch_sha}
        }
        self.template_module.graphql_commit.return_value = {
            "message": marker,
            "parents": {"nodes": [{"oid": context["head_sha"]}]},
        }
        pull = {
            "state": "OPEN", "headRefName": context["head_branch"],
            "headRefOid": branch_sha, "baseRefName": "main",
            "headRepository": {"nameWithOwner": REPOSITORY},
            "baseRepository": {"nameWithOwner": REPOSITORY},
            "body": "Closes #397", "url": "https://github.com/example-org/example-repo/pull/398",
        }
        self.template_module.graphql_pull.return_value = pull
        self.template_module.graphql_issue.return_value = {
            "state": "OPEN", "body": "Machine correlation marker: adoption",
        }
        self.template_module.tree_map.return_value = (
            "tree-sha",
            {"bootstrap-manifest.json": {"type": "blob", "mode": "100644", "oid": "blob-sha"}},
        )
        self.template_module.decode_blob.return_value = b"current manifest"
        self.template_module.sha256.return_value = planned_digest

        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            existing_pr=context,
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))

        self.assertEqual(result["status"], "ok")
        reconciliation = result["data"]["reconciliation"]
        self.assertTrue(reconciliation["verified"])
        self.assertEqual(reconciliation["expected"]["tree_paths"], ["bootstrap-manifest.json"])
        self.assertEqual(reconciliation["observed"]["attempt"], 1)
        self.apply_function.assert_called_once()

    def test_existing_adoption_pr_apply_rejects_old_manifest_digest_after_plan_override(self):
        context = self.existing_pr_context()
        self.bind_existing_pr_preview(context)
        branch_sha = "f" * 40
        old_digest = "b" * 64
        planned_digest = "c" * 64
        self.preview["plan"]["existing_pr"]["pr_delta"] = [{
            "path": "bootstrap-manifest.json",
            "action": "replace",
            "sha256": old_digest,
            "mode": "100644",
        }]
        self.preview["plan"]["manifest_update"] = {
            "path": "bootstrap-manifest.json",
            "sha256": planned_digest,
            "changed": True,
        }
        marker = (
            f"Bootstrap-Existing-PR-Update: 398:397:{context['head_sha']}:"
            f"{BASE}:{DIGEST}:{KEY}"
        )
        self.apply_function.side_effect = RuntimeError("post-write read-back unavailable")
        self.template_module.graphql_ref.side_effect = lambda _repository, ref_name: {
            "target": {"oid": BASE if ref_name == "refs/heads/main" else branch_sha}
        }
        self.template_module.graphql_commit.return_value = {
            "message": marker,
            "parents": {"nodes": [{"oid": context["head_sha"]}]},
        }
        pull = {
            "state": "OPEN", "headRefName": context["head_branch"],
            "headRefOid": branch_sha, "baseRefName": "main",
            "headRepository": {"nameWithOwner": REPOSITORY},
            "baseRepository": {"nameWithOwner": REPOSITORY},
            "body": "Closes #397", "url": "https://github.com/example-org/example-repo/pull/398",
        }
        self.template_module.graphql_pull.return_value = pull
        self.template_module.graphql_issue.return_value = {
            "state": "OPEN", "body": "Machine correlation marker: adoption",
        }
        self.template_module.tree_map.return_value = (
            "tree-sha",
            {"bootstrap-manifest.json": {"type": "blob", "mode": "100644", "oid": "blob-sha"}},
        )
        self.template_module.decode_blob.return_value = b"old manifest"
        self.template_module.sha256.return_value = old_digest

        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            existing_pr=context,
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))

        self.assertEqual(result["status"], "partial")
        reconciliation = result["data"]["reconciliation"]
        self.assertEqual(reconciliation["reason"], "TREE_DIGEST_MISMATCH")
        self.assertEqual(reconciliation["observed"]["expected_sha256"], planned_digest)
        self.assertEqual(reconciliation["observed"]["actual_sha256"], old_digest)
        self.apply_function.assert_called_once()

    def test_new_adoption_blob_only_failure_is_reconciled_without_owner_escalation(self):
        blob_evidence = [{
            "method": "POST",
            "path": f"repos/{REPOSITORY}/git/blobs",
            "http_status": 201,
            "accepted": True,
            "outcome": "accepted",
            "request_sha256": "a" * 64,
            "response_sha256": "b" * 64,
        } for _ in range(9)]
        self.client = SimpleNamespace(mutation_evidence=blob_evidence)
        self.template_module.graphql_ref.return_value = {"target": {"oid": BASE}}
        self.apply_function.side_effect = RuntimeError("GraphQL read failed after blob creation")

        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["adoption_status"], "FAILED_NO_REACHABLE_CHANGE")
        self.assertFalse(result["data"]["reconciliation_required"])
        self.assertTrue(result["data"]["writes_performed"])
        self.assertFalse(result["data"]["reachable_writes_performed"])
        self.assertEqual(result["data"]["reconciliation"]["accepted_unreferenced_blob_writes"], 9)
        self.assertTrue(result["data"]["reconciliation"]["default_branch_unchanged"])
        self.assertFalse(result["data"]["reconciliation"]["automatic_replay_allowed"])

    def test_new_adoption_non_blob_write_remains_partial(self):
        self.client = SimpleNamespace(mutation_evidence=[{
            "method": "POST",
            "path": f"repos/{REPOSITORY}/git/refs",
            "http_status": 201,
            "accepted": True,
            "outcome": "accepted",
            "request_sha256": "a" * 64,
            "response_sha256": "b" * 64,
        }])
        self.template_module.graphql_ref.return_value = {"target": {"oid": BASE}}
        self.apply_function.side_effect = RuntimeError("read-back failed")
        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["data"]["reconciliation_required"])

    def test_new_adoption_blob_only_failure_with_moved_default_branch_remains_partial(self):
        self.client = SimpleNamespace(mutation_evidence=[{
            "method": "POST",
            "path": f"repos/{REPOSITORY}/git/blobs",
            "http_status": 201,
            "accepted": True,
            "outcome": "accepted",
            "request_sha256": "a" * 64,
            "response_sha256": "b" * 64,
        }])
        self.template_module.graphql_ref.return_value = {"target": {"oid": "e" * 40}}
        self.apply_function.side_effect = RuntimeError("read-back failed")
        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["data"]["reconciliation_required"])

    def test_existing_adoption_pr_apply_reconciliation_returns_expected_and_observed_mismatch(self):
        context = self.existing_pr_context()
        self.bind_existing_pr_preview(context)
        branch_sha = "f" * 40
        self.apply_function.side_effect = RuntimeError("existing PR read-back failed")
        self.template_module.graphql_ref.side_effect = lambda _repository, ref_name: {
            "target": {"oid": BASE if ref_name == "refs/heads/main" else branch_sha}
        }
        self.template_module.graphql_commit.return_value = {
            "message": "unrelated commit",
            "parents": {"nodes": [{"oid": context["head_sha"]}]},
        }

        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            existing_pr=context,
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))

        self.assertEqual(result["status"], "partial")
        reconciliation = result["data"]["reconciliation"]
        self.assertEqual(reconciliation["reason"], "COMMIT_MARKER_MISMATCH")
        self.assertEqual(reconciliation["expected"]["pull_request_number"], 398)
        self.assertEqual(reconciliation["observed"]["branch_ref_sha"], branch_sha)
        self.assertTrue(result["data"]["reconciliation_required"])
        self.apply_function.assert_called_once()

    def test_existing_adoption_pr_apply_replay_reports_no_additional_writes(self):
        context = self.existing_pr_context()
        self.bind_existing_pr_preview(context)
        self.apply_function.return_value = {
            "status": "EXISTING_PR_ALREADY_UPDATED",
            "pull_request_number": 398,
            "pull_request_url": "https://github.com/example-org/example-repo/pull/398",
            "head_sha": "f" * 40,
            "verified_paths": [],
            "writes_performed": False,
            "no_writes": True,
            "result": {"status": "EXISTING_PR_ALREADY_UPDATED"},
        }
        result = self.execute_with_mocks(self.request(
            "template_update_apply",
            existing_pr=context,
            destination_base_sha=BASE,
            plan_digest=DIGEST,
            idempotency_key=KEY,
        ))
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["idempotent_replay"])
        self.assertTrue(result["data"]["previous_apply_verified"])
        self.assertFalse(result["data"]["read_back_verified"])
        self.assertTrue(result["data"]["no_writes"])
        self.assertFalse(result["data"]["writes_performed"])



if __name__ == "__main__":
    unittest.main()
