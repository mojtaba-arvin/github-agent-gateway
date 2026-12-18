from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gateway.bootstrap_adoption import (
    BootstrapAdapterError,
    _child_cli_diagnostic,
    _run_pinned_gateway_child_cli,
    _validate_bootstrap_child_cli_result,
)
from gateway.instance import (
    build_bootstrap_child_result,
    qualify_gateway_instance,
)
from gateway.instance_cli import main as instance_cli_main

GATEWAY_REPOSITORY = "mojtaba-arvin/github-agent-gateway"
GATEWAY_SHA = "a" * 40
TARGET_REPOSITORY = "owner/target"
TARGET_ID = 98765
APP_ID = 6081322
INSTALLATION_ID = 189590100

CONTENTS = {
    ".github/agent-gateway.json": '{"schema_version":1,"gateway_repository":"mojtaba-arvin/github-agent-gateway"}\n',
    ".github/agent-gateway-skill.json": '{"schema_version":1,"version":"1.0.0"}\n',
    ".github/agent-capabilities.md": "# Gateway capabilities\n",
}
SOURCE_PATHS = {
    ".github/agent-gateway.json": "templates/target-agent-gateway.json",
    ".github/agent-gateway-skill.json": "templates/target-agent-skill.json",
    ".github/agent-capabilities.md": ".github/agent-capabilities.md",
}


def qualification():
    config = {
        "schema_version": 1,
        "gateway_repository": GATEWAY_REPOSITORY,
        "gateway_repository_id": 1485549376,
        "gateway_app_id": APP_ID,
        "gateway_ref": GATEWAY_SHA,
        "gateway_visibility": "public",
        "gateway_skill_version": "1.0.0",
    }
    evidence = {
        "gateway_repository": {
            "id": 1485549376,
            "full_name": GATEWAY_REPOSITORY,
            "visibility": "public",
        },
        "gateway_locator_resolution": {"id": 1485549376},
        "gateway_commit": {"sha": GATEWAY_SHA},
        "gateway_skill_version": "1.0.0",
        "target_repository": {
            "id": TARGET_ID,
            "full_name": TARGET_REPOSITORY,
            "visibility": "public",
        },
        "target_installation": {
            "installed": True,
            "repository_id": TARGET_ID,
            "app_id": APP_ID,
            "installation_id": INSTALLATION_ID,
            "permissions": {"contents": "read"},
        },
        "source_evidence": {
            "skill_sha256": "1" * 64,
            "capability_catalog_sha256": "2" * 64,
            "routing_document_sha256": "3" * 64,
        },
    }
    return config, qualify_gateway_instance(
        config, evidence, required_permissions={"contents": "read"}
    )


def child_files():
    import hashlib
    return [
        {
            "path": path,
            "mode": "100644",
            "content": value,
            "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
        }
        for path, value in sorted(CONTENTS.items())
    ]


def source_file_metadata():
    import hashlib
    return [
        {
            "path": path,
            "source_path": SOURCE_PATHS[path],
            "owner": "externally-managed",
            "mode": "100644",
            "content": value.encode("utf-8"),
            "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
        }
        for path, value in sorted(CONTENTS.items())
    ]


def child_request(config):
    return {
        "contract": {"name": "BOOTSTRAP_CHILD", "version": 1},
        "mode": "BOOTSTRAP_CHILD",
        "target": {"repository": TARGET_REPOSITORY, "repository_id": TARGET_ID},
        "instance_config": config,
        "required_permissions": {"contents": "read"},
    }


class BootstrapChildCliExecutionTests(unittest.TestCase):
    def test_child_cli_diagnostic_preserves_safe_message_and_redacts_credentials(self):
        safe_message = "BOOTSTRAP_CHILD instance_config must contain exactly the versioned non-secret identity fields"
        self.assertEqual(
            _child_cli_diagnostic({"error": {"message": safe_message}}),
            safe_message,
        )
        self.assertEqual(
            _child_cli_diagnostic({"error": {"message": "GH_APP_TOKEN=not-a-real-secret"}}),
            "[redacted credential-bearing exception detail]",
        )
        self.assertIsNone(_child_cli_diagnostic({"error": {}}))

    def test_actual_cli_entrypoint_emits_ready_contract_without_parent_reconstruction(self):
        config, qualified = qualification()
        request_path = Path(self.enterContext(__import__("tempfile").TemporaryDirectory())) / "request.json"
        files_path = request_path.parent / "files.json"
        request_path.write_text(json.dumps(child_request(config)), encoding="utf-8")
        files_path.write_text(json.dumps(child_files()), encoding="utf-8")
        output = io.StringIO()
        with patch.dict(os.environ, {
            "GATEWAY_APP_ID": str(APP_ID),
            "GATEWAY_INSTALLATION_ID": str(INSTALLATION_ID),
        }), patch("gateway.instance_cli.discover_gateway_instance", return_value=qualified), contextlib.redirect_stdout(output):
            exit_code = instance_cli_main([
                "--bootstrap-child-request-json", str(request_path),
                "--bootstrap-child-files-json", str(files_path),
            ])
        result = json.loads(output.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertEqual(result["status"], "PREVIEW_PLAN_READY")
        self.assertTrue(result["qualified"])
        self.assertEqual(len(result["files"]), 3)
        self.assertEqual(result["execution"]["creates_pull_request"], False)

    def test_python_module_subprocess_executes_the_real_cli_successfully(self):
        config, qualified = qualification()
        repository_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request_path = root / "request.json"
            files_path = root / "files.json"
            qualification_path = root / "qualification.json"
            request_path.write_text(json.dumps(child_request(config)), encoding="utf-8")
            files_path.write_text(json.dumps(child_files()), encoding="utf-8")
            qualification_path.write_text(json.dumps(qualified), encoding="utf-8")
            (root / "sitecustomize.py").write_text(
                "import json, os\n"
                "from pathlib import Path\n"
                "import gateway.instance\n"
                "gateway.instance.discover_gateway_instance = lambda *args, **kwargs: "
                "json.loads(Path(os.environ['BOOTSTRAP_CHILD_TEST_QUALIFICATION']).read_text())\n",
                encoding="utf-8",
            )
            environment = os.environ.copy()
            environment.update({
                "GATEWAY_APP_ID": str(APP_ID),
                "GATEWAY_INSTALLATION_ID": str(INSTALLATION_ID),
                "GATEWAY_DISCOVERY_TOKEN": "test-discovery-token",
                "GH_APP_TOKEN": "test-target-installation-token",
                "GH_TOKEN": "test-target-installation-token",
                "BOOTSTRAP_CHILD_TEST_QUALIFICATION": str(qualification_path),
            })
            previous_pythonpath = environment.get("PYTHONPATH")
            environment["PYTHONPATH"] = os.pathsep.join(
                item for item in (str(root), str(repository_root), previous_pythonpath) if item
            )
            completed = subprocess.run(
                [
                    sys.executable, "-m", "gateway.instance_cli",
                    "--bootstrap-child-request-json", str(request_path),
                    "--bootstrap-child-files-json", str(files_path),
                ],
                cwd=repository_root,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "PREVIEW_PLAN_READY")
        self.assertTrue(result["qualified"])
        self.assertEqual(len(result["files"]), 3)

    def test_actual_cli_fails_closed_when_protected_token_identity_is_unavailable(self):
        config, _ = qualification()
        with __import__("tempfile").TemporaryDirectory() as directory:
            request_path = Path(directory) / "request.json"
            files_path = Path(directory) / "files.json"
            request_path.write_text(json.dumps(child_request(config)), encoding="utf-8")
            files_path.write_text(json.dumps(child_files()), encoding="utf-8")
            output = io.StringIO()
            with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(output):
                exit_code = instance_cli_main([
                    "--bootstrap-child-request-json", str(request_path),
                    "--bootstrap-child-files-json", str(files_path),
                ])
        result = json.loads(output.getvalue())
        self.assertEqual(exit_code, 2)
        self.assertFalse(result["qualified"])
        self.assertEqual(result["status"], "GATEWAY_INSTALLATION_NOT_VERIFIED")

    def test_parent_recomputes_each_file_digest_and_aggregate_manifest_digest(self):
        _, qualified = qualification()
        result = build_bootstrap_child_result(qualified, child_files())
        _validate_bootstrap_child_cli_result(result, qualified, source_file_metadata())

        changed = json.loads(json.dumps(result))
        changed["files"][0]["content"] += "tampered"
        with self.assertRaises(BootstrapAdapterError) as caught:
            _validate_bootstrap_child_cli_result(changed, qualified, source_file_metadata())
        self.assertEqual(caught.exception.error_code, "BOOTSTRAP_CHILD_FILES_INVALID")

    def test_parent_accepts_consumer_template_source_for_capabilities_document(self):
        _, qualified = qualification()
        result = build_bootstrap_child_result(qualified, child_files())
        metadata = source_file_metadata()
        capabilities = next(
            item for item in metadata if item["path"] == ".github/agent-capabilities.md"
        )
        capabilities["source_path"] = "templates/agent-capabilities.md"
        _validate_bootstrap_child_cli_result(result, qualified, metadata)

        invalid_metadata = [dict(item) for item in metadata]
        invalid_capabilities = next(
            item for item in invalid_metadata if item["path"] == ".github/agent-capabilities.md"
        )
        invalid_capabilities["source_path"] = "templates/unapproved-capabilities.md"
        with self.assertRaises(BootstrapAdapterError) as caught:
            _validate_bootstrap_child_cli_result(result, qualified, invalid_metadata)
        self.assertEqual(caught.exception.error_code, "BOOTSTRAP_CHILD_FILES_INVALID")
        self.assertEqual(caught.exception.stage, "gateway_child_source_readback")

    def test_parent_rejects_mismatched_aggregate_digest(self):
        _, qualified = qualification()
        result = build_bootstrap_child_result(qualified, child_files())
        result["files_digest"]["value"] = "0" * 64
        with self.assertRaises(BootstrapAdapterError) as caught:
            _validate_bootstrap_child_cli_result(result, qualified, source_file_metadata())
        self.assertEqual(caught.exception.error_code, "BOOTSTRAP_CHILD_FILES_INVALID")

    def test_parent_rejects_incomplete_or_extra_cli_schema(self):
        _, qualified = qualification()
        result = build_bootstrap_child_result(qualified, child_files())
        del result["attestation"]
        with self.assertRaises(BootstrapAdapterError) as caught:
            _validate_bootstrap_child_cli_result(result, qualified, source_file_metadata())
        self.assertEqual(caught.exception.error_code, "BOOTSTRAP_CHILD_SCHEMA_INVALID")

        result = build_bootstrap_child_result(qualified, child_files())
        result["parent_invented"] = True
        with self.assertRaises(BootstrapAdapterError):
            _validate_bootstrap_child_cli_result(result, qualified, source_file_metadata())

    def test_runner_executes_cli_from_exact_detached_source_commit_and_returns_json_unchanged(self):
        raw_result = {
            "contract": {"name": "BOOTSTRAP_CHILD", "version": 1},
            "status": "PREVIEW_PLAN_READY",
            "qualified": True,
            "marker": "raw-cli-output",
        }
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[-2:] == ["rev-parse", "HEAD"]:
                return SimpleNamespace(returncode=0, stdout=GATEWAY_SHA + "\n", stderr="")
            if command[-3:] == ["remote", "get-url", "origin"]:
                return SimpleNamespace(returncode=0, stdout=f"https://github.com/{GATEWAY_REPOSITORY}.git\n", stderr="")
            if "gateway.instance_cli" in command:
                return SimpleNamespace(returncode=0, stdout=json.dumps(raw_result), stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("gateway.bootstrap_adoption.subprocess.run", side_effect=run):
            actual = _run_pinned_gateway_child_cli(
                {"repository": GATEWAY_REPOSITORY, "commit": GATEWAY_SHA, "visibility": "public"},
                child_request(qualification()[0]),
                child_files(),
                child_app_token="read-only-child-token",
            )
        self.assertEqual(actual, raw_result)
        fetch = next(command for command, _ in calls if "fetch" in command)
        self.assertEqual(fetch[-1], GATEWAY_SHA)
        cli_command, cli_kwargs = next((command, kwargs) for command, kwargs in calls if "gateway.instance_cli" in command)
        self.assertEqual(cli_command[1:3], ["-m", "gateway.instance_cli"])
        self.assertIn("--bootstrap-child-request-json", cli_command)
        self.assertIn("--bootstrap-child-files-json", cli_command)
        self.assertTrue(str(cli_kwargs["cwd"]).endswith("/gateway"))
        self.assertEqual(cli_kwargs["env"]["GATEWAY_TARGET_APP_TOKEN"], "read-only-child-token")

    def test_runner_rejects_checkout_at_a_different_sha(self):
        def run(command, **kwargs):
            if command[-2:] == ["rev-parse", "HEAD"]:
                return SimpleNamespace(returncode=0, stdout="b" * 40 + "\n", stderr="")
            if command[-3:] == ["remote", "get-url", "origin"]:
                return SimpleNamespace(returncode=0, stdout=f"https://github.com/{GATEWAY_REPOSITORY}.git\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("gateway.bootstrap_adoption.subprocess.run", side_effect=run):
            with self.assertRaises(BootstrapAdapterError) as caught:
                _run_pinned_gateway_child_cli(
                    {"repository": GATEWAY_REPOSITORY, "commit": GATEWAY_SHA, "visibility": "public"},
                    child_request(qualification()[0]),
                    child_files(),
                    child_app_token="read-only-child-token",
                )
        self.assertEqual(caught.exception.error_code, "GATEWAY_CHILD_SOURCE_SHA_MISMATCH")

    def test_runner_rejects_invalid_cli_json(self):
        def run(command, **kwargs):
            if command[-2:] == ["rev-parse", "HEAD"]:
                return SimpleNamespace(returncode=0, stdout=GATEWAY_SHA + "\n", stderr="")
            if command[-3:] == ["remote", "get-url", "origin"]:
                return SimpleNamespace(returncode=0, stdout=f"https://github.com/{GATEWAY_REPOSITORY}.git\n", stderr="")
            if "gateway.instance_cli" in command:
                return SimpleNamespace(returncode=0, stdout="{incomplete", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("gateway.bootstrap_adoption.subprocess.run", side_effect=run):
            with self.assertRaises(BootstrapAdapterError) as caught:
                _run_pinned_gateway_child_cli(
                    {"repository": GATEWAY_REPOSITORY, "commit": GATEWAY_SHA, "visibility": "public"},
                    child_request(qualification()[0]),
                    child_files(),
                    child_app_token="read-only-child-token",
                )
        self.assertEqual(caught.exception.error_code, "BOOTSTRAP_CHILD_CLI_OUTPUT_INVALID")


if __name__ == "__main__":
    unittest.main()
