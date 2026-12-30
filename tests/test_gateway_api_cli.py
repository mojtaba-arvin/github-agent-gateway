from __future__ import annotations

import argparse
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import patch

from gateway.api_cli import _safe_execution_error, _safe_task_error, run_execute, validate, validate_batch
from gateway.api_contract import release_bundle_idempotency_key, release_workflow_idempotency_key, workflow_dispatch_idempotency_key
from gateway.api_executor import GitHubAPIError
from gateway.task import TaskError
from gateway.batch_request import build_batch_body, parse_batch_body


class ReleaseBundleCliOutputTests(unittest.TestCase):
    def test_validate_exports_release_bundle_idempotency_key_to_preview_queue(self):
        params = {
            "tag_name": "v1.2.3",
            "target_sha": "a" * 40,
            "body": "## [1.2.3] - 2026-12-19\n\n### Fixed\n- Fix release publishing.\n",
            "artifact_run_id": 123,
            "artifact_name": "release-bundle",
            "assets": [{
                "name": "bundle.zip", "content_type": "application/zip",
                "artifact_path": "bundle.zip", "sha256": "b" * 64,
            }],
        }
        params["idempotency_key"] = release_bundle_idempotency_key("owner/repo", params)
        payload = {
            "schema_version": 1,
            "request_id": "release-bundle-cli-test-01",
            "operation": "rest.releases.publish_bundle",
            "target": {"repository": "owner/repo"},
            "params": params,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            body = root / "request.json"
            policy = root / "api-policy.json"
            output = root / "github-output"
            body.write_text("gateway-request:v1\n" + json.dumps(payload), encoding="utf-8")
            policy.write_text(json.dumps({"trusted_actor_ids": [6056661]}), encoding="utf-8")
            args = argparse.Namespace(
                body_file=str(body), policy_file=str(policy), actor_id=6056661,
                actor_login="mojtaba-arvin", expected_digest=None,
                expected_request_id=None, expected_repository=None,
            )
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
                result = validate(args)
            values = output.read_text(encoding="utf-8")
        self.assertEqual(result, 0)
        self.assertIn("idempotency_key=" + params["idempotency_key"], values)


class WorkflowDispatchCliOutputTests(unittest.TestCase):
    def test_validate_exports_canonical_derived_dispatch_identity(self):
        params = {
            "workflow": "gateway-inbox-recovery.yml",
            "ref": "main",
            "inputs": {},
            "request_id_input": "gateway_recovery_request_id",
        }
        payload = {
            "schema_version": 1,
            "request_id": "dispatch-cli-test-01",
            "operation": "workflow.dispatch",
            "target": {"repository": "owner/repo"},
            "params": params,
        }
        expected_key = workflow_dispatch_idempotency_key(payload)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            body = root / "request.json"
            policy = root / "api-policy.json"
            output = root / "github-output"
            body.write_text("gateway-request:v1\n" + json.dumps(payload), encoding="utf-8")
            policy.write_text(json.dumps({"trusted_actor_ids": [6056661]}), encoding="utf-8")
            args = argparse.Namespace(
                body_file=str(body), policy_file=str(policy), actor_id=6056661,
                actor_login="mojtaba-arvin", expected_digest=None,
                expected_request_id=None, expected_repository=None,
            )
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
                result = validate(args)
            values = output.read_text(encoding="utf-8")
        self.assertEqual(result, 0)
        self.assertIn("idempotency_key=" + expected_key, values)
        self.assertIn("workflow=gateway-inbox-recovery.yml", values)
        self.assertIn("ref=main", values)


class ExplicitDiscardCliValidationTests(unittest.TestCase):
    def _validate_discard(self, include_confirmation):
        params = {
            "ref": "heads/old-branch",
            "expected_sha": "a" * 40,
            "expected_default_branch_sha": "b" * 40,
            "lifecycle_disposition": "DISCARD",
            "confirm_no_linked_issue_work": True,
            "lifecycle_evidence": "Exact target ref heads/old-branch at expected SHA " + "a" * 40 + "; obsolete unique paths reviewed.",
        }
        if include_confirmation:
            params["confirm_unique_content_discard"] = True
        payload = {
            "schema_version": 1,
            "request_id": "gateway-discard-cli-test-01",
            "operation": "rest.refs.delete",
            "target": {"repository": "mojtaba-arvin/example-repo"},
            "params": params,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            body = root / "request.json"
            policy = root / "api-policy.json"
            output = root / "github-output"
            body.write_text("gateway-request:v1\n" + json.dumps(payload), encoding="utf-8")
            policy.write_text(json.dumps({"trusted_actor_ids": [6056661]}), encoding="utf-8")
            args = argparse.Namespace(
                body_file=str(body), policy_file=str(policy), actor_id=6056661,
                actor_login="mojtaba-arvin", expected_digest=None,
                expected_request_id=None, expected_repository=None,
            )
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
                return validate(args)

    def test_owner_standing_policy_does_not_replace_discard_confirmation(self):
        with self.assertRaisesRegex(TaskError, "always requires explicit unique-content discard confirmation"):
            self._validate_discard(include_confirmation=False)

    def test_explicit_discard_confirmation_is_accepted_under_owner_standing_policy(self):
        self.assertEqual(self._validate_discard(include_confirmation=True), 0)


class ReleaseWorkflowCliOutputTests(unittest.TestCase):
    def test_validate_derives_and_exports_one_command_release_idempotency_key(self):
        params = {
            "tag_name": "v1.2.3", "target_sha": "a" * 40,
            "tag_message": "Release v1.2.3",
            "body": "## [1.2.3] - 2026-12-19\n",
            "workflow_path": ".github/workflows/release-distribution.yml",
            "artifact_name": "release-distribution",
        }
        expected_key = release_workflow_idempotency_key("owner/repo", params)
        payload = {
            "schema_version": 1, "request_id": "release-workflow-cli-test-01",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": "owner/repo"}, "params": params,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            body = root / "request.json"
            policy = root / "api-policy.json"
            output = root / "github-output"
            body.write_text("gateway-request:v1\n" + json.dumps(payload), encoding="utf-8")
            policy.write_text(json.dumps({"trusted_actor_ids": [6056661]}), encoding="utf-8")
            args = argparse.Namespace(
                body_file=str(body), policy_file=str(policy), actor_id=6056661,
                actor_login="mojtaba-arvin", expected_digest=None,
                expected_request_id=None, expected_repository=None,
            )
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
                result = validate(args)
            values = output.read_text(encoding="utf-8")
        self.assertEqual(result, 0)
        self.assertIn("idempotency_key=" + expected_key, values)


class GatewayInstanceCliTests(unittest.TestCase):
    @patch("gateway.api_cli.build_protocol_result")
    @patch("gateway.api_cli.execute")
    def test_run_execute_passes_workflow_minted_app_and_installation_identity(self, execute, build_result):
        config = {
            "schema_version": 1,
            "gateway_repository": "mojtaba-arvin/github-agent-gateway",
            "gateway_repository_id": 1485549376,
            "gateway_app_id": 6081322,
            "gateway_ref": "a" * 40,
            "gateway_visibility": "public",
            "gateway_skill_version": "0.1.0-dev.9",
        }
        payload = {
            "schema_version": 1,
            "request_id": "gateway-qualification-cli-test",
            "operation": "gateway.instance.qualify",
            "target": {"repository": "mojtaba-arvin/github-repository-bootstrap"},
            "params": {"instance_config": config, "required_permissions": {"contents": "read"}},
        }
        build_result.return_value = {"status": "ok"}
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "request.json"
            output = Path(directory) / "result.json"
            body.write_text("gateway-request:v1\n\n" + json.dumps(payload), encoding="utf-8")
            env = {
                "GH_APP_TOKEN": "installation-token",
                "GATEWAY_DISCOVERY_TOKEN": "gateway-read-token",
                "GATEWAY_APP_ID": "6081322",
                "GATEWAY_INSTALLATION_ID": "444",
            }
            with patch.dict(os.environ, env, clear=True):
                result = run_execute(argparse.Namespace(body_file=str(body), output_file=str(output)))
        self.assertEqual(result, 0)
        self.assertEqual(execute.call_args.kwargs["gateway_token"], "gateway-read-token")
        self.assertEqual(execute.call_args.kwargs["target_app_id"], 6081322)
        self.assertEqual(execute.call_args.kwargs["target_installation_id"], 444)
        self.assertEqual(execute.call_args.args[1], "installation-token")

    @patch("gateway.api_cli.build_protocol_result")
    @patch("gateway.api_cli.execute")
    def test_run_execute_passes_workflow_minted_app_and_installation_identity_for_dispatch(self, execute, build_result):
        payload = {
            "schema_version": 1,
            "request_id": "workflow-dispatch-installation-cli-test",
            "operation": "workflow.dispatch",
            "target": {"repository": "mojtaba-arvin/github-repository-bootstrap"},
            "params": {
                "workflow": "trusted-bootstrap-repair.yml",
                "ref": "main",
                "inputs": {},
                "request_id_input": "gateway_request_id",
                "installation_id_input": "gateway_installation_id",
            },
        }
        build_result.return_value = {"status": "ok"}
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "request.json"
            output = Path(directory) / "result.json"
            body.write_text("gateway-request:v1\n" + json.dumps(payload), encoding="utf-8")
            env = {
                "GH_APP_TOKEN": "installation-token",
                "GATEWAY_APP_ID": "6081322",
                "GATEWAY_INSTALLATION_ID": "444",
            }
            with patch.dict(os.environ, env, clear=True):
                result = run_execute(argparse.Namespace(body_file=str(body), output_file=str(output)))
        self.assertEqual(result, 0)
        self.assertEqual(execute.call_args.kwargs["target_app_id"], 6081322)
        self.assertEqual(execute.call_args.kwargs["target_installation_id"], 444)
        self.assertEqual(execute.call_args.args[1], "installation-token")

    @patch("gateway.api_cli.build_protocol_result")
    @patch("gateway.api_cli.execute")
    def test_run_execute_passes_workflow_minted_app_and_installation_identity_for_dispatch(self, execute, build_result):
        payload = {
            "schema_version": 1,
            "request_id": "workflow-dispatch-installation-cli-test",
            "operation": "workflow.dispatch",
            "target": {"repository": "mojtaba-arvin/github-repository-bootstrap"},
            "params": {
                "workflow": "trusted-bootstrap-repair.yml",
                "ref": "main",
                "inputs": {},
                "request_id_input": "gateway_request_id",
                "source_issue_number_input": "gateway_source_issue_number",
                "actor_id_input": "gateway_requester_id",
                "actor_login_input": "gateway_requester_login",
                "installation_id_input": "gateway_installation_id",
            },
        }
        build_result.return_value = {"status": "ok"}
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "request.json"
            output = Path(directory) / "result.json"
            body.write_text("gateway-request:v1\n" + json.dumps(payload), encoding="utf-8")
            env = {
                "GH_APP_TOKEN": "installation-token",
                "GATEWAY_APP_ID": "6081322",
                "GATEWAY_INSTALLATION_ID": "444",
                "GATEWAY_SOURCE_ISSUE_NUMBER": "18572",
                "GATEWAY_ACTOR_ID": "6056661",
                "GATEWAY_ACTOR_LOGIN": "mojtaba-arvin",
            }
            with patch.dict(os.environ, env, clear=True):
                result = run_execute(argparse.Namespace(body_file=str(body), output_file=str(output)))
        self.assertEqual(result, 0)
        self.assertEqual(execute.call_args.kwargs["target_app_id"], 6081322)
        self.assertEqual(execute.call_args.kwargs["target_installation_id"], 444)
        self.assertEqual(execute.call_args.args[1], "installation-token")


class GatewayRequestValidationSideEffectTests(unittest.TestCase):
    @patch("gateway.api_cli.execute")
    def test_invalid_observation_id_stops_before_executor_and_result_write(self, execute):
        payload = {
            "schema_version": 1,
            "request_id": "openstrategist-portfolio-20261211-1742",
            "operation": "rest.installation.repositories.list",
            "target": {"repository": "mojtaba-arvin/openstrategist"},
            "params": {
                "owner_id": 6056661,
                "owner_login": "mojtaba-arvin",
                "observation_id": "2026-12-11T15-42-00+04-00",
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "request.json"
            output = Path(directory) / "result.json"
            body.write_text("gateway-request:v1\n" + json.dumps(payload), encoding="utf-8")
            with patch.dict(os.environ, {"GH_APP_TOKEN": "test-token"}, clear=True):
                with self.assertRaises(TaskError) as raised:
                    run_execute(argparse.Namespace(body_file=str(body), output_file=str(output)))
            self.assertEqual(raised.exception.field, "params.observation_id")
            execute.assert_not_called()
            self.assertFalse(output.exists())


class SafeTaskErrorTests(unittest.TestCase):
    def test_normalizes_control_characters(self):
        self.assertEqual(_safe_task_error(TaskError("invalid\nrequest\tshape")), "invalid request shape")

    def test_truncates_long_messages(self):
        self.assertEqual(len(_safe_task_error(TaskError("x" * 1000))), 240)

    def test_api_404_is_classified_as_non_retryable_not_found_without_body(self):
        error = GitHubAPIError(404, "private response body")
        error.stage = "branch_ref_lookup"
        message = _safe_execution_error(error)
        self.assertIn("category=NOT_FOUND", message)
        self.assertIn("HTTP 404", message)
        self.assertIn("stage=branch_ref_lookup", message)
        self.assertIn("retryable=false", message)
        self.assertNotIn("private response body", message)

    def test_only_pre_write_rate_limits_are_marked_retryable(self):
        safe_rate_limit = _safe_execution_error(GitHubAPIError(429, "limited", retry_safe=True))
        unsafe_rate_limit = _safe_execution_error(GitHubAPIError(429, "limited", retry_safe=False))
        server_error = _safe_execution_error(GitHubAPIError(503, "unavailable"))
        self.assertIn("category=RATE_LIMITED", safe_rate_limit)
        self.assertIn("retryable=true", safe_rate_limit)
        self.assertIn("category=RATE_LIMITED", unsafe_rate_limit)
        self.assertIn("retryable=false", unsafe_rate_limit)
        self.assertIn("category=UPSTREAM_ERROR", server_error)
        self.assertIn("retryable=false", server_error)

    def test_api_403_diagnostic_includes_stage_and_accepted_permissions_without_body(self):
        error = GitHubAPIError(403, "sensitive repository response body", {
            "X-Accepted-GitHub-Permissions": "administration=read, contents=write"
        })
        error.stage = "active_ruleset_inventory"
        message = _safe_execution_error(error)
        self.assertIn("HTTP 403", message)
        self.assertIn("stage=active_ruleset_inventory", message)
        self.assertIn("accepted_permissions=administration=read, contents=write", message)
        self.assertIn("category=FORBIDDEN", message)
        self.assertIn("retryable=false", message)
        self.assertNotIn("sensitive repository response body", message)



class RepositoryAdministrationAuditCliTests(unittest.TestCase):
    def test_validate_accepts_audit_without_source_commit_and_emits_admin_read(self):
        payload = {
            "schema_version": 1,
            "request_id": "gateway-admin-audit-cli-test-01",
            "operation": "bootstrap.adoption",
            "target": {"repository": "mojtaba-arvin/agent-native"},
            "params": {
                "contract_version": 1,
                "operation": "repository_admin_audit",
                "merged_pr_number": 979,
                "merge_sha": "a" * 40,
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "request.json"
            policy = Path(directory) / "api-policy.json"
            output = Path(directory) / "github-output"
            body.write_text("gateway-request:v1\n" + json.dumps(payload), encoding="utf-8")
            policy.write_text(json.dumps({"trusted_actor_ids": [6056661]}), encoding="utf-8")
            args = argparse.Namespace(
                body_file=str(body),
                policy_file=str(policy),
                actor_id=6056661,
                actor_login="mojtaba-arvin",
                expected_digest=None,
                expected_request_id=None,
                expected_repository=None,
            )
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
                result = validate(args)
            values = output.read_text(encoding="utf-8")
        self.assertEqual(result, 0)
        self.assertIn("permission_administration=read", values)
        self.assertIn("permission_contents=write", values)
        self.assertIn("permission_pull_requests=read", values)
        self.assertIn("source_commit=", values)

if __name__ == "__main__":
    unittest.main()


class ValidationSuccessContractTests(unittest.TestCase):
    def test_high_risk_ref_delete_validation_emits_status_expected_by_apply_workflow(self):
        branch = "feat/issue-70-compressed-evidence-ledger"
        expected_sha = "a" * 40
        payload = {
            "schema_version": 1,
            "request_id": "branch-delete-cli-test-01",
            "operation": "rest.refs.delete",
            "target": {"repository": "mojtaba-arvin/openstrategist"},
            "params": {
                "ref": "heads/" + branch,
                "expected_sha": expected_sha,
                "expected_default_branch_sha": "b" * 40,
                "lifecycle_disposition": "DELETE",
                "confirm_no_linked_issue_work": True,
                "lifecycle_evidence": f"Delete {branch} at {expected_sha}; replacement PR preserves all changes.",
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            body = root / "request.json"
            policy = root / "api-policy.json"
            output = root / "github-output"
            body.write_text("gateway-request:v1\n" + json.dumps(payload), encoding="utf-8")
            policy.write_text(json.dumps({"trusted_actor_ids": [6056661]}), encoding="utf-8")
            args = argparse.Namespace(
                body_file=str(body), policy_file=str(policy), actor_id=6056661,
                actor_login="mojtaba-arvin", expected_digest=None,
                expected_request_id=None, expected_repository=None,
            )
            stdout = io.StringIO()
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True), redirect_stdout(stdout):
                result = validate(args)
        self.assertEqual(result, 0)
        validation = json.loads(stdout.getvalue())
        self.assertEqual(validation["status"], "VALIDATED")
        self.assertEqual(validation["operation"], "rest.refs.delete")
        self.assertEqual(validation["request_id"], "branch-delete-cli-test-01")


class GatewayBatchCliValidationTests(unittest.TestCase):
    def _files(self, directory: str, *, public_repositories=None, actor_id=6056661):
        root = Path(directory)
        batch_id = "gateway-batch-20261227-abcd1234"
        body = root / "batch.txt"
        policy = root / "policy.json"
        public = root / "public-repositories.json"
        output = root / "github-output"
        payload = {
            "schema_version": 1,
            "batch_id": batch_id,
            "created_at": "2026-12-27T06:00:00Z",
            "subrequests": [{
                "request": {
                    "schema_version": 1,
                    "request_id": batch_id + "-001",
                    "operation": "rest.repository.metadata.get",
                    "target": {"repository": "owner/public-repo"},
                    "params": {},
                },
                "idempotency_key": batch_id + ":001",
            }],
        }
        body.write_text(build_batch_body(payload), encoding="utf-8")
        policy.write_text(json.dumps({"trusted_actor_ids": [6056661]}), encoding="utf-8")
        public.write_text(json.dumps(
            ["owner/public-repo"] if public_repositories is None else public_repositories
        ), encoding="utf-8")
        return body, policy, public, output, batch_id

    def test_validate_batch_exports_digest_counts_and_actor_authorization(self):
        with tempfile.TemporaryDirectory() as directory:
            body, policy, public, output, batch_id = self._files(directory)
            batch = parse_batch_body(body.read_text(encoding="utf-8"))
            args = argparse.Namespace(
                body_file=str(body), policy_file=str(policy), actor_id=6056661,
                expected_digest=batch.manifest_digest, public_repositories_file=str(public),
            )
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
                result = validate_batch(args)
            values = output.read_text(encoding="utf-8")
        self.assertEqual(result, 0)
        self.assertIn("batch_id=" + batch_id, values)
        self.assertIn("manifest_digest=" + batch.manifest_digest, values)
        self.assertIn("subrequest_count=1", values)
        self.assertIn("target_group_count=1", values)

    def test_validate_batch_rejects_untrusted_actor(self):
        with tempfile.TemporaryDirectory() as directory:
            body, policy, public, output, _ = self._files(directory, actor_id=999)
            args = argparse.Namespace(
                body_file=str(body), policy_file=str(policy), actor_id=999,
                expected_digest=None, public_repositories_file=str(public),
            )
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
                with self.assertRaisesRegex(TaskError, "not trusted"):
                    validate_batch(args)

    def test_validate_batch_requires_every_target_in_verified_public_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            body, policy, public, output, _ = self._files(directory, public_repositories=[])
            args = argparse.Namespace(
                body_file=str(body), policy_file=str(policy), actor_id=6056661,
                expected_digest=None, public_repositories_file=str(public),
            )
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
                with self.assertRaisesRegex(TaskError, "batch envelope is invalid"):
                    validate_batch(args)

    def test_validate_batch_rejects_changed_manifest_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            body, policy, public, output, _ = self._files(directory)
            args = argparse.Namespace(
                body_file=str(body), policy_file=str(policy), actor_id=6056661,
                expected_digest="sha256:" + "0" * 64, public_repositories_file=str(public),
            )
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
                with self.assertRaisesRegex(TaskError, "changed after"):
                    validate_batch(args)


class TargetBranchPolicyPreviewEvidenceTests(unittest.TestCase):
    def test_validate_emits_verified_source_and_exact_rule(self):
        import base64
        from gateway.api_contract import MARKER, request_digest
        from gateway.branch_policy import AI_SERVICE_MARKETPLACE_POLICY

        target = "mojtaba-arvin/ai-service-marketplace"
        fixture = Path(__file__).parent / "fixtures" / "ai-service-marketplace-validate_branch_name.py"
        encoded = base64.b64encode(fixture.read_bytes()).decode("ascii")
        request_body = MARKER + "\\n" + json.dumps({
            "schema_version": 1,
            "request_id": "gateway-20261230-issue19336-001",
            "operation": "rest.request",
            "target": {"repository": target},
            "params": {
                "method": "POST",
                "path": "/git/refs",
                "body": {
                    "ref": "refs/heads/docs/issue-19336-acceptance",
                    "sha": "a" * 40,
                },
                "expected_policy_blob_sha": AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha,
            },
        })
        calls = []

        def github_json(path, *, token=None):
            calls.append((path, token))
            if path == f"/repos/{target}":
                return {"full_name": target, "default_branch": "main", "private": False}
            if path == f"/repos/{target}/contents/scripts/validate_branch_name.py?ref=main":
                return {
                    "type": "file",
                    "encoding": "base64",
                    "sha": AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha,
                    "content": encoded,
                }
            raise AssertionError(f"unexpected source lookup: {path}")

        with tempfile.TemporaryDirectory() as directory:
            body_file = Path(directory) / "request.json"
            policy_file = Path(directory) / "policy.json"
            output_file = Path(directory) / "github-output.txt"
            body_file.write_text(request_body, encoding="utf-8")
            policy_file.write_text(json.dumps({"trusted_actor_ids": [6056661]}), encoding="utf-8")
            args = argparse.Namespace(
                body_file=str(body_file),
                policy_file=str(policy_file),
                actor_id=6056661,
                actor_login="mojtaba-arvin",
                expected_digest=request_digest(request_body),
            )
            stdout = io.StringIO()
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output_file), "GH_TOKEN": "test-token"}):
                with patch("gateway.api_cli.github_api_json", side_effect=github_json):
                    with redirect_stdout(stdout):
                        self.assertEqual(validate(args), 0)

            printed = json.loads(stdout.getvalue())
            evidence = printed["branch_policy_evidence"]
            self.assertTrue(evidence["verified"])
            self.assertEqual(evidence["matched_rule_id"], "documentation-acceptance")
            self.assertEqual(evidence["source_blob_sha"], AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha)
            outputs = dict(line.split("=", 1) for line in output_file.read_text().splitlines())
            self.assertEqual(json.loads(outputs["branch_policy_evidence"]), evidence)
            self.assertEqual([path for path, _ in calls], [
                f"/repos/{target}",
                f"/repos/{target}/contents/scripts/validate_branch_name.py?ref=main",
            ])
            self.assertTrue(all(token == "test-token" for _, token in calls))
