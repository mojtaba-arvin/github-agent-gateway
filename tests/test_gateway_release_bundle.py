from __future__ import annotations

import base64
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway.api_contract import MARKER, parse_request, release_bundle_idempotency_key, required_permissions_for_request
from gateway.api_executor import execute, _release_bundle_artifact_files, _verify_release_bundle_provenance, _verify_release_bundle_workflow_binding
from gateway.task import TaskError
from scripts.acquire_gateway_claim import should_claim_idempotency

REPO = "example-org/example-repo"
SHA = "a" * 40
TAG_OBJECT = "b" * 40
VERSION = "1.2.3"
BODY = "# Release v1.2.3\n\n## [1.2.3] - 2026-12-19\n\n### Fixed\n- Fix release publishing.\n"
ASSET_BYTES = b"release payload"
ASSET_SHA = hashlib.sha256(ASSET_BYTES).hexdigest()
WORKFLOW_SHA = "c" * 40
WORKFLOW_PATH = ".github/workflows/standalone-release.yml"
BOUND_TAG_NAME = "v" + VERSION + "-code.6"
PROVENANCE_DOCUMENT = {
    "schemaVersion": "android.standalone-debug-release/v1",
    "sourceCommit": SHA,
    "workflowRunId": "123",
    "releaseTag": BOUND_TAG_NAME,
}
MANIFEST_DOCUMENT = {
    "schemaVersion": "android.release-manifest/v1",
    "source": {"androidSha": SHA, "repository": REPO},
    "provenance": {"workflowRunId": 123},
    "releaseTag": BOUND_TAG_NAME,
    "productVersion": VERSION,
    "compatibility": {"appVersionCode": 6},
}
PROVENANCE_BYTES = json.dumps(PROVENANCE_DOCUMENT, separators=(",", ":")).encode("utf-8")
MANIFEST_BYTES = json.dumps(MANIFEST_DOCUMENT, separators=(",", ":")).encode("utf-8")


def workflow_binding(**overrides):
    binding = {
        "sha": WORKFLOW_SHA,
        "path": WORKFLOW_PATH,
        "provenance": {
            "asset_name": "provenance.json",
            "schema_version": "android.standalone-debug-release/v1",
            "source_sha_field": "sourceCommit",
            "workflow_run_id_field": "workflowRunId",
            "release_tag_field": "releaseTag",
        },
        "manifest": {
            "asset_name": "release-manifest.json",
            "schema_version": "android.release-manifest/v1",
            "source_sha_field": "source.androidSha",
            "workflow_run_id_field": "provenance.workflowRunId",
            "release_tag_field": "releaseTag",
            "repository_field": "source.repository",
            "version_field": "productVersion",
            "version_code_field": "compatibility.appVersionCode",
        },
    }
    binding.update(overrides)
    return binding


def bound_assets(provenance_bytes=PROVENANCE_BYTES, manifest_bytes=MANIFEST_BYTES):
    return [
        {"name": "distribution.zip", "content_type": "application/zip",
         "artifact_path": "dist/distribution.zip", "sha256": ASSET_SHA},
        {"name": "provenance.json", "content_type": "application/json",
         "artifact_path": "provenance.json", "sha256": hashlib.sha256(provenance_bytes).hexdigest()},
        {"name": "release-manifest.json", "content_type": "application/json",
         "artifact_path": "release-manifest.json", "sha256": hashlib.sha256(manifest_bytes).hexdigest()},
    ]


def make_bound_request(binding=None, **overrides):
    params = {
        "tag_name": BOUND_TAG_NAME,
        "tag_suffix": "-code.6",
        "version_code_file": "VERSION_CODE",
        "workflow_binding": binding or workflow_binding(),
    }
    params.update(overrides)
    return make_request(assets=bound_assets(), **params)


def make_request(assets=None, **overrides):
    params = {
        "tag_name": "v" + VERSION,
        "target_sha": SHA,
        "body": BODY,
        "artifact_run_id": 123,
        "artifact_name": "bootstrap-distribution",
        "assets": assets if assets is not None else [{
            "name": "distribution.zip",
            "content_type": "application/zip",
            "artifact_path": "dist/distribution.zip",
            "sha256": ASSET_SHA,
        }],
    }
    params.update(overrides)
    params["idempotency_key"] = release_bundle_idempotency_key(REPO, params)
    payload = {
        "schema_version": 1,
        "request_id": "release-bundle-test-0001",
        "operation": "rest.releases.publish_bundle",
        "target": {"repository": REPO},
        "params": params,
    }
    return parse_request(MARKER + "\n" + __import__("json").dumps(payload))


class BundleContractTests(unittest.TestCase):
    def test_release_bundle_uses_durable_idempotency_claim(self):
        request = make_request()
        payload = {"operation": request.operation, "params": request.params}
        self.assertTrue(should_claim_idempotency(payload))

    def test_accepts_exact_manifest_and_least_privilege(self):
        request = make_request()
        self.assertEqual(required_permissions_for_request(request), {"actions": "read", "contents": "write"})

    def test_rejects_traversal_asset_path(self):
        with self.assertRaisesRegex(TaskError, "safe relative POSIX path"):
            make_request(assets=[{
                "name": "bad.zip", "content_type": "application/zip",
                "artifact_path": "../bad.zip", "sha256": ASSET_SHA,
            }])

    def test_rejects_duplicate_asset_names(self):
        asset = {"name": "same.zip", "content_type": "application/zip",
                 "artifact_path": "one.zip", "sha256": ASSET_SHA}
        second = {**asset, "artifact_path": "two.zip"}
        with self.assertRaisesRegex(TaskError, "names must be safe and unique"):
            make_request(assets=[asset, second])

    def test_rejects_duplicate_asset_paths(self):
        asset = {"name": "one.zip", "content_type": "application/zip",
                 "artifact_path": "same.zip", "sha256": ASSET_SHA}
        second = {**asset, "name": "two.zip"}
        with self.assertRaisesRegex(TaskError, "paths must be unique"):
            make_request(assets=[asset, second])

    def test_rejects_idempotency_key_not_bound_to_manifest(self):
        params = {
            "tag_name": "v" + VERSION, "target_sha": SHA, "body": BODY,
            "artifact_run_id": 123, "artifact_name": "bootstrap-distribution",
            "assets": [{"name": "distribution.zip", "content_type": "application/zip",
                        "artifact_path": "dist/distribution.zip", "sha256": ASSET_SHA}],
            "idempotency_key": "release-bundle-v1:wrong",
        }
        import json
        payload = {"schema_version": 1, "request_id": "release-bundle-test-0002",
                   "operation": "rest.releases.publish_bundle", "target": {"repository": REPO},
                   "params": params}
        with self.assertRaisesRegex(TaskError, "idempotency_key must bind"):
            parse_request(MARKER + "\n" + json.dumps(payload))

    def test_rejects_more_than_twenty_assets(self):
        assets = [{"name": f"asset-{i}.zip", "content_type": "application/zip",
                   "artifact_path": f"asset-{i}.zip", "sha256": ASSET_SHA} for i in range(21)]
        with self.assertRaisesRegex(TaskError, "between 1 and 20"):
            make_request(assets=assets)


class BundleWorkflowBindingContractTests(unittest.TestCase):
    def test_accepts_split_workflow_and_source_binding_with_declared_assets(self):
        request = make_bound_request()
        self.assertEqual(request.params["workflow_binding"]["sha"], WORKFLOW_SHA)
        self.assertEqual(required_permissions_for_request(request), {"actions": "read", "contents": "write"})

    def test_workflow_binding_changes_idempotency_key(self):
        first = make_bound_request()
        second_binding = workflow_binding()
        second_binding["sha"] = "d" * 40
        second = make_bound_request(binding=second_binding)
        self.assertNotEqual(first.params["idempotency_key"], second.params["idempotency_key"])

    def test_rejects_provenance_asset_not_in_manifest(self):
        binding = workflow_binding()
        binding["provenance"]["asset_name"] = "missing.json"
        with self.assertRaisesRegex(TaskError, "must name one declared release asset"):
            make_bound_request(binding=binding)

    def test_rejects_unsafe_json_field_path(self):
        binding = workflow_binding()
        binding["manifest"]["source_sha_field"] = "source..androidSha"
        with self.assertRaisesRegex(TaskError, "safe dotted JSON field path"):
            make_bound_request(binding=binding)

    def test_rejects_missing_version_code_file(self):
        with self.assertRaisesRegex(TaskError, "requires version_code_file"):
            make_request(assets=bound_assets(), workflow_binding=workflow_binding(),
                         tag_name=BOUND_TAG_NAME, tag_suffix="-code.6")


class BundleClient:
    def __init__(self, tag_name=None):
        self.tag_name = tag_name or ("v" + VERSION)
        self.release = None
        self.calls = []
        self.release_creates = 0

    def get(self, path):
        if path == "/repos/" + REPO:
            return {"full_name": REPO, "id": 42}
        if path.endswith("/git/ref/tags/" + self.tag_name):
            return {"object": {"sha": TAG_OBJECT, "type": "tag"}}
        if path.endswith("/git/tags/" + TAG_OBJECT):
            return {"object": {"sha": SHA, "type": "commit"}}
        if path.endswith("/commits/" + SHA):
            return {"sha": SHA}
        if path.endswith("/contents/VERSION?ref=" + SHA):
            return {"encoding": "base64", "content": base64.b64encode(VERSION.encode()).decode()}
        if path.endswith("/contents/VERSION_CODE?ref=" + SHA):
            return {"encoding": "base64", "content": base64.b64encode(b"6").decode()}
        if path.endswith("/contents/CHANGELOG.md?ref=" + SHA):
            changelog = BODY
            return {"encoding": "base64", "content": base64.b64encode(changelog.encode()).decode()}
        if path.endswith("/releases/7") and self.release is not None:
            return dict(self.release, assets=list(self.release["assets"]))
        raise AssertionError("unexpected GET " + path)

    def paginate(self, path):
        if path.endswith("/releases"):
            return [self.release] if self.release is not None else []
        raise AssertionError("unexpected PAGINATE " + path)

    def request(self, method, path, payload=None, **kwargs):
        self.calls.append((method, path, payload, kwargs))
        if method == "POST" and path.endswith("/releases"):
            self.release_creates += 1
            self.release = {"id": 7, "tag_name": self.tag_name, "name": self.tag_name,
                            "body": BODY, "draft": True, "prerelease": False,
                            "target_commitish": SHA, "html_url": "https://github.com/" + REPO + "/releases/tag/" + self.tag_name,
                            "assets": []}
            return dict(self.release), {}
        if method == "POST" and "/assets?" in path:
            name = __import__("urllib.parse", fromlist=["parse_qs"]).parse_qs(path.split("?", 1)[1])["name"][0]
            raw = kwargs["raw"]
            digest = hashlib.sha256(raw).hexdigest()
            self.release["assets"].append({"id": len(self.release["assets"]) + 10, "name": name,
                                           "size": len(raw), "digest": "sha256:" + digest})
            return {}, {}
        if method == "PATCH" and path.endswith("/releases/7"):
            self.release.update(payload)
            return dict(self.release), {}
        raise AssertionError("unexpected REQUEST " + method + " " + path)


class BundleExecutionTests(unittest.TestCase):
    def test_single_execution_creates_uploads_verifies_and_publishes(self):
        request = make_request()
        client = BundleClient()
        with patch("gateway.api_executor._release_bundle_artifact_files",
                   return_value=({"distribution.zip": ASSET_BYTES},
                                 {"artifact_id": 99, "workflow_run_id": 123, "source_sha": SHA})):
            result = execute(request, "token", client=client)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertFalse(result["data"]["draft"])
        self.assertEqual(len(result["data"]["assets"]), 1)
        self.assertEqual(client.release_creates, 1)
        self.assertEqual([call[0] for call in client.calls].count("PATCH"), 1)

    def test_published_replay_is_idempotent_and_does_not_duplicate_release(self):
        request = make_request()
        client = BundleClient()
        with patch("gateway.api_executor._release_bundle_artifact_files",
                   return_value=({"distribution.zip": ASSET_BYTES},
                                 {"artifact_id": 99, "workflow_run_id": 123, "source_sha": SHA})):
            execute(request, "token", client=client)
            client.calls.clear()
            result = execute(request, "token", client=client)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(client.release_creates, 1)
        self.assertFalse(any("/assets?" in call[1] for call in client.calls))
        self.assertFalse(any(call[0] == "PATCH" for call in client.calls))


class WorkflowBindingClient:
    def __init__(self, default_sha=WORKFLOW_SHA, comparison=None):
        self.default_sha = default_sha
        self.comparison = comparison or {"status": "identical", "behind_by": 0}
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        if path == "/repos/" + REPO:
            return {"default_branch": "main"}
        if path == "/repos/" + REPO + "/branches/main":
            return {"commit": {"sha": self.default_sha}}
        if path == "/repos/" + REPO + "/compare/" + WORKFLOW_SHA + "..." + self.default_sha:
            return self.comparison
        raise AssertionError("unexpected GET " + path)


class BundleWorkflowBindingExecutionTests(unittest.TestCase):
    def test_accepts_workflow_from_live_default_branch_and_distinct_source_tag(self):
        client = WorkflowBindingClient()
        run = {"head_sha": WORKFLOW_SHA, "head_branch": "main", "event": "workflow_dispatch",
               "path": WORKFLOW_PATH}
        evidence = _verify_release_bundle_workflow_binding(
            client, "/repos/" + REPO, run, {"target_sha": SHA, "workflow_binding": workflow_binding()})
        self.assertEqual(evidence["workflow_sha"], WORKFLOW_SHA)
        self.assertEqual(evidence["default_branch_sha"], WORKFLOW_SHA)

    def test_rejects_workflow_sha_mismatch(self):
        run = {"head_sha": "d" * 40, "head_branch": "main", "event": "workflow_dispatch", "path": WORKFLOW_PATH}
        with self.assertRaisesRegex(TaskError, "does not match workflow_binding.sha"):
            _verify_release_bundle_workflow_binding(WorkflowBindingClient(), "/repos/" + REPO, run,
                                                    {"target_sha": SHA, "workflow_binding": workflow_binding()})

    def test_rejects_non_dispatch_event(self):
        run = {"head_sha": WORKFLOW_SHA, "head_branch": "main", "event": "push", "path": WORKFLOW_PATH}
        with self.assertRaisesRegex(TaskError, "must use a workflow_dispatch run"):
            _verify_release_bundle_workflow_binding(WorkflowBindingClient(), "/repos/" + REPO, run,
                                                    {"target_sha": SHA, "workflow_binding": workflow_binding()})

    def test_rejects_wrong_workflow_path(self):
        run = {"head_sha": WORKFLOW_SHA, "head_branch": "main", "event": "workflow_dispatch",
               "path": ".github/workflows/other.yml"}
        with self.assertRaisesRegex(TaskError, "workflow path does not match"):
            _verify_release_bundle_workflow_binding(WorkflowBindingClient(), "/repos/" + REPO, run,
                                                    {"target_sha": SHA, "workflow_binding": workflow_binding()})

    def test_rejects_run_not_from_default_branch(self):
        run = {"head_sha": WORKFLOW_SHA, "head_branch": "feature/test", "event": "workflow_dispatch",
               "path": WORKFLOW_PATH}
        with self.assertRaisesRegex(TaskError, "exact current default branch"):
            _verify_release_bundle_workflow_binding(WorkflowBindingClient(), "/repos/" + REPO, run,
                                                    {"target_sha": SHA, "workflow_binding": workflow_binding()})

    def test_rejects_workflow_sha_not_reachable_from_default_branch(self):
        client = WorkflowBindingClient(default_sha="d" * 40, comparison={"status": "behind", "behind_by": 1})
        run = {"head_sha": WORKFLOW_SHA, "head_branch": "main", "event": "workflow_dispatch",
               "path": WORKFLOW_PATH}
        with self.assertRaisesRegex(TaskError, "must remain reachable"):
            _verify_release_bundle_workflow_binding(client, "/repos/" + REPO, run,
                                                    {"target_sha": SHA, "workflow_binding": workflow_binding()})

    def test_provenance_and_manifest_bind_source_run_tag_repository_version(self):
        request = make_bound_request()
        files = {"provenance.json": PROVENANCE_BYTES, "release-manifest.json": MANIFEST_BYTES}
        _verify_release_bundle_provenance(files, request.params, REPO, VERSION, "6")

    def test_provenance_rejects_wrong_source_sha(self):
        request = make_bound_request()
        bad = dict(PROVENANCE_DOCUMENT, sourceCommit="f" * 40)
        files = {"provenance.json": json.dumps(bad).encode(),
                 "release-manifest.json": MANIFEST_BYTES}
        with self.assertRaisesRegex(TaskError, "provenance source_sha"):
            _verify_release_bundle_provenance(files, request.params, REPO, VERSION, "6")

    def test_provenance_rejects_wrong_workflow_run_id_and_release_tag(self):
        request = make_bound_request()
        bad_run = dict(PROVENANCE_DOCUMENT, workflowRunId="999")
        files = {"provenance.json": json.dumps(bad_run).encode(),
                 "release-manifest.json": MANIFEST_BYTES}
        with self.assertRaisesRegex(TaskError, "provenance workflow_run_id"):
            _verify_release_bundle_provenance(files, request.params, REPO, VERSION, "6")
        bad_tag = dict(PROVENANCE_DOCUMENT, releaseTag="v1.2.3-code.7")
        files = {"provenance.json": json.dumps(bad_tag).encode(),
                 "release-manifest.json": MANIFEST_BYTES}
        with self.assertRaisesRegex(TaskError, "provenance release_tag"):
            _verify_release_bundle_provenance(files, request.params, REPO, VERSION, "6")

    def test_manifest_rejects_wrong_repository_and_version_code(self):
        request = make_bound_request()
        bad = dict(MANIFEST_DOCUMENT)
        bad["source"] = {"androidSha": SHA, "repository": "other/repo"}
        bad["compatibility"] = {"appVersionCode": 7}
        files = {"provenance.json": PROVENANCE_BYTES,
                 "release-manifest.json": json.dumps(bad).encode()}
        with self.assertRaisesRegex(TaskError, "manifest repository"):
            _verify_release_bundle_provenance(files, request.params, REPO, VERSION, "6")

    def test_manifest_rejects_wrong_version_and_version_code(self):
        request = make_bound_request()
        bad = dict(MANIFEST_DOCUMENT)
        bad["productVersion"] = "9.9.9"
        files = {"provenance.json": PROVENANCE_BYTES,
                 "release-manifest.json": json.dumps(bad).encode()}
        with self.assertRaisesRegex(TaskError, "manifest version does not match"):
            _verify_release_bundle_provenance(files, request.params, REPO, VERSION, "6")
        bad = dict(MANIFEST_DOCUMENT)
        bad["compatibility"] = {"appVersionCode": 7}
        files = {"provenance.json": PROVENANCE_BYTES,
                 "release-manifest.json": json.dumps(bad).encode()}
        with self.assertRaisesRegex(TaskError, "manifest versionCode"):
            _verify_release_bundle_provenance(files, request.params, REPO, VERSION, "6")

    def test_malformed_provenance_json_is_rejected(self):
        request = make_bound_request()
        files = {"provenance.json": b"{not-json",
                 "release-manifest.json": MANIFEST_BYTES}
        with self.assertRaisesRegex(TaskError, "not valid UTF-8 JSON"):
            _verify_release_bundle_provenance(files, request.params, REPO, VERSION, "6")

    def test_split_binding_publishes_only_after_both_provenance_documents_verify(self):
        request = make_bound_request()
        client = BundleClient(tag_name=BOUND_TAG_NAME)
        files = {"distribution.zip": ASSET_BYTES, "provenance.json": PROVENANCE_BYTES,
                 "release-manifest.json": MANIFEST_BYTES}
        artifact_source = {"artifact_id": 99, "workflow_run_id": 123, "source_sha": SHA,
                           "workflow_sha": WORKFLOW_SHA, "workflow_path": WORKFLOW_PATH,
                           "workflow_branch": "main"}
        with patch("gateway.api_executor._release_bundle_artifact_files",
                   return_value=(files, artifact_source)):
            result = execute(request, "token", client=client)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["artifact"]["source_sha"], SHA)
        self.assertEqual(result["data"]["artifact"]["workflow_sha"], WORKFLOW_SHA)
        self.assertEqual(len(result["data"]["assets"]), 3)
        self.assertEqual(client.release_creates, 1)

    def test_bad_manifest_is_rejected_before_any_release_mutation(self):
        request = make_bound_request()
        client = BundleClient(tag_name=BOUND_TAG_NAME)
        bad = dict(MANIFEST_DOCUMENT)
        bad["provenance"] = {"workflowRunId": 999}
        files = {"distribution.zip": ASSET_BYTES, "provenance.json": PROVENANCE_BYTES,
                 "release-manifest.json": json.dumps(bad).encode()}
        with patch("gateway.api_executor._release_bundle_artifact_files",
                   return_value=(files, {"artifact_id": 99, "workflow_run_id": 123, "source_sha": SHA,
                                         "workflow_sha": WORKFLOW_SHA, "workflow_path": WORKFLOW_PATH,
                                         "workflow_branch": "main"})):
            with self.assertRaisesRegex(TaskError, "manifest workflow_run_id"):
                execute(request, "token", client=client)
        self.assertEqual(client.release_creates, 0)


class BundleArtifactDownloadClient(WorkflowBindingClient):
    def get(self, path):
        if path == "/repos/" + REPO + "/actions/runs/123":
            return {
                "id": 123, "status": "completed", "conclusion": "success",
                "head_sha": WORKFLOW_SHA, "head_branch": "main",
                "event": "workflow_dispatch", "path": WORKFLOW_PATH,
                "repository": {"full_name": REPO},
            }
        return super().get(path)

    def paginate(self, path):
        if path.endswith("/actions/runs/123/artifacts"):
            return [{"id": 99, "name": "bootstrap-distribution", "expired": False, "size_in_bytes": 1000}]
        raise AssertionError("unexpected PAGINATE " + path)


class BundleArtifactDownloadBindingTests(unittest.TestCase):
    def test_artifact_download_rejects_digest_tampering_after_workflow_binding(self):
        request = make_bound_request()
        client = BundleArtifactDownloadClient()

        def write_artifact(command, **kwargs):
            root = Path(command[command.index("--dir") + 1])
            (root / "dist").mkdir(parents=True, exist_ok=True)
            (root / "dist" / "distribution.zip").write_bytes(b"tampered distribution")
            (root / "provenance.json").write_bytes(PROVENANCE_BYTES)
            (root / "release-manifest.json").write_bytes(MANIFEST_BYTES)

        with patch("gateway.api_executor.subprocess.run", side_effect=write_artifact):
            with self.assertRaisesRegex(TaskError, "SHA-256 does not match"):
                _release_bundle_artifact_files(client, request, "token")


class BundleTagTemplateValidationTests(unittest.TestCase):
    def test_rejects_tag_name_that_does_not_match_configured_prefix(self):
        with self.assertRaisesRegex(TaskError, "configured safe immutable release tag prefix and suffix"):
            make_request(tag_name="sdk-v1.2.3", tag_prefix="other-")

    def test_rejects_unsafe_tag_prefix(self):
        with self.assertRaisesRegex(TaskError, "tag_prefix and tag_suffix"):
            make_request(tag_prefix="../")


class BundleProductNamespaceContractTests(unittest.TestCase):
    def test_sdk_bundle_uses_independent_version_paths_and_tag_prefix(self):
        request = make_request(
            tag_name="sdk-v0.1.0-beta.1",
            body="# SDK release sdk-v0.1.0-beta.1\n\n## [0.1.0-beta.1] - 2026-12-22\n\n### Fixed\n- Publish SDK AARs.\n",
            version_file="callrecorder-sdk/VERSION",
            changelog_file="callrecorder-sdk/CHANGELOG.md",
            tag_prefix="sdk-v",
        )
        self.assertEqual(request.params["version_file"], "callrecorder-sdk/VERSION")
        self.assertEqual(request.params["changelog_file"], "callrecorder-sdk/CHANGELOG.md")
        self.assertEqual(request.params["tag_prefix"], "sdk-v")
        self.assertEqual(request.params.get("tag_suffix", ""), "")
        self.assertEqual(required_permissions_for_request(request), {"actions": "read", "contents": "write"})


if __name__ == "__main__":
    unittest.main()
