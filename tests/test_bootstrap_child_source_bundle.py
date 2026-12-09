from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway.bootstrap_adoption import _gateway_child_files

GATEWAY_SOURCE = {
    "repository": "mojtaba-arvin/github-agent-gateway",
    "commit": "b" * 40,
    "repository_id": 1485549376,
    "app_id": 6081322,
    "visibility": "public",
    "version": "0.1.0-dev.9",
}

MANIFEST = {
    "schema_version": 1,
    "document_type": "gateway_target_installation_bundle",
    "owner": "github-agent-gateway",
    "bootstrap_child_files": [
        {"source": "templates/target-agent-gateway.json", "destination": ".github/agent-gateway.json", "kind": "central_gateway_locator"},
        {"source": "templates/target-agent-skill.json", "destination": ".github/agent-gateway-skill.json", "kind": "generated_skill_lock", "generated_fields": ["source.ref", "version"]},
        {"source": "templates/agent-capabilities.md", "destination": ".github/agent-capabilities.md", "kind": "capability_documentation"},
    ],
    "bootstrap_child_invariants": {
        "parent_owned_destinations": [
            ".github/agent-policy.json",
            ".github/workflows/agent-task.yml",
            ".github/agent-tasks/inspect.sh",
            ".github/agent-tasks/test.sh",
            ".github/agent-tasks/build.sh",
        ],
        "creates_issue": False,
        "creates_branch": False,
        "creates_commit": False,
        "creates_pull_request": False,
        "starts_workflow": False,
        "merges": False,
    },
}

LOCATOR_TEMPLATE = json.dumps({
    "schema_version": 1,
    "gateway_repository": None,
    "gateway_ref": "REPLACE_WITH_REVIEWED_40_CHARACTER_GATEWAY_COMMIT_SHA",
    "gateway_repository_id": None,
    "gateway_app_id": None,
    "gateway_visibility": None,
    "gateway_skill_version": None,
})
SKILL_TEMPLATE = json.dumps({
    "schema_version": 1,
    "document_type": "gateway_agent_skill_lock",
    "skill": "github-agent-gateway",
    "source": {
        "repository_config": ".github/agent-gateway.json",
        "repository_field": "gateway_repository",
        "ref_field": "gateway_ref",
        "ref": "REPLACE_WITH_REVIEWED_40_CHARACTER_GATEWAY_COMMIT_SHA",
        "path": "skills/github-agent-gateway/SKILL.md",
        "version_file": "VERSION",
    },
    "version": "0.1.0-dev.9",
})
CAPABILITIES = "# canonical capability routing\n"


class BootstrapChildSourceBundleTests(unittest.TestCase):
    def _bootstrap_root(self, directory, *, owner="externally-managed"):
        root = Path(directory)
        managed_paths = {
            ".github/agent-gateway.json": {"owner": owner},
            ".github/agent-gateway-skill.json": {"owner": owner},
            ".github/agent-capabilities.md": {"owner": owner},
        }
        (root / "bootstrap-manifest.json").write_text(json.dumps({
            "schema_version": 2,
            "repository": "mojtaba-arvin/github-repository-bootstrap",
            "desired_state": {"managed_paths": managed_paths},
        }), encoding="utf-8")
        return root

    def _api(self, path, token):
        if path == f"/repos/mojtaba-arvin/github-agent-gateway/commits/{GATEWAY_SOURCE['commit']}":
            return ({"commit": {"tree": {"sha": "c" * 40}}}, {})
        if path == f"/repos/mojtaba-arvin/github-agent-gateway/git/trees/{'c' * 40}?recursive=1":
            return ({
                "truncated": False,
                "tree": [
                    {"path": "templates/target-agent-gateway.json", "type": "blob", "mode": "100644"},
                    {"path": "templates/target-agent-skill.json", "type": "blob", "mode": "100644"},
                    {"path": "templates/agent-capabilities.md", "type": "blob", "mode": "100644"},
                ],
            }, {})
        raise AssertionError(f"unexpected source API path: {path}")

    def test_reads_exact_manifest_files_and_only_fills_generated_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            bootstrap_root = self._bootstrap_root(directory)
            with patch("gateway.instance._api_get", side_effect=self._api), patch(
                "gateway.instance._read_text_file",
                side_effect=[json.dumps(MANIFEST), LOCATOR_TEMPLATE, SKILL_TEMPLATE, CAPABILITIES],
            ) as read_text:
                files = _gateway_child_files(GATEWAY_SOURCE, "gateway-read-token", bootstrap_root)

        self.assertEqual(len(files), 3)
        self.assertEqual({item["path"] for item in files}, {
            ".github/agent-gateway.json",
            ".github/agent-gateway-skill.json",
            ".github/agent-capabilities.md",
        })
        self.assertTrue(all(item["owner"] == "externally-managed" for item in files))
        self.assertTrue(all(item["mode"] == "100644" for item in files))
        by_path = {item["path"]: item for item in files}
        locator = json.loads(by_path[".github/agent-gateway.json"]["content"])
        self.assertEqual(locator["gateway_repository"], GATEWAY_SOURCE["repository"])
        self.assertEqual(locator["gateway_ref"], GATEWAY_SOURCE["commit"])
        self.assertEqual(locator["gateway_repository_id"], GATEWAY_SOURCE["repository_id"])
        self.assertEqual(locator["gateway_app_id"], GATEWAY_SOURCE["app_id"])
        self.assertEqual(locator["gateway_visibility"], GATEWAY_SOURCE["visibility"])
        self.assertEqual(locator["gateway_skill_version"], GATEWAY_SOURCE["version"])
        lock = json.loads(by_path[".github/agent-gateway-skill.json"]["content"])
        self.assertEqual(lock["source"]["ref"], GATEWAY_SOURCE["commit"])
        self.assertEqual(lock["version"], GATEWAY_SOURCE["version"])
        self.assertEqual(
            by_path[".github/agent-capabilities.md"]["content"].decode(),
            CAPABILITIES,
        )
        self.assertEqual(read_text.call_count, 4)
        self.assertTrue(all(len(item["sha256"]) == 64 for item in files))

    def test_rejects_unexpected_manifest_child_destination(self):
        bad = json.loads(json.dumps(MANIFEST))
        bad["bootstrap_child_files"][0]["destination"] = ".github/workflows/rogue.yml"
        with tempfile.TemporaryDirectory() as directory:
            bootstrap_root = self._bootstrap_root(directory)
            with patch("gateway.instance._api_get", side_effect=self._api), patch(
                "gateway.instance._read_text_file", return_value=json.dumps(bad)
            ):
                with self.assertRaises(ValueError):
                    _gateway_child_files(GATEWAY_SOURCE, "gateway-read-token", bootstrap_root)

    def test_rejects_child_ownership_not_declared_by_pinned_bootstrap_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            bootstrap_root = self._bootstrap_root(directory, owner="bootstrap-managed")
            with patch("gateway.instance._api_get", side_effect=self._api), patch(
                "gateway.instance._read_text_file", return_value=json.dumps(MANIFEST)
            ):
                with self.assertRaisesRegex(ValueError, "ownership as externally-managed"):
                    _gateway_child_files(GATEWAY_SOURCE, "gateway-read-token", bootstrap_root)

    def test_rejects_truncated_source_tree(self):
        def api(path, token):
            if "/commits/" in path:
                return ({"commit": {"tree": {"sha": "c" * 40}}}, {})
            return ({"truncated": True, "tree": []}, {})
        with tempfile.TemporaryDirectory() as directory:
            bootstrap_root = self._bootstrap_root(directory)
            with patch("gateway.instance._api_get", side_effect=api), patch(
                "gateway.instance._read_text_file", return_value=json.dumps(MANIFEST)
            ):
                with self.assertRaises(ValueError):
                    _gateway_child_files(GATEWAY_SOURCE, "gateway-read-token", bootstrap_root)


if __name__ == "__main__":
    unittest.main()
