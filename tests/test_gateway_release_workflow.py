from __future__ import annotations

import base64
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from gateway.api_contract import MARKER, parse_request, release_workflow_idempotency_key, required_permissions_for_request
from gateway.api_executor import GitHubAPIError, execute
from gateway.task import TaskError
from scripts.acquire_gateway_claim import should_claim_idempotency

REPO = "example-org/example-repo"
SHA = "a" * 40
TAG_OBJECT = "b" * 40
BODY = "## [1.2.3] - 2026-12-19\n\n### Fixed\n- Fix release publishing.\n"


def make_request(**overrides):
    params = {
        "tag_name": "v1.2.3",
        "target_sha": SHA,
        "tag_message": "Release v1.2.3",
        "body": BODY,
        "workflow_path": ".github/workflows/release-distribution.yml",
        "artifact_name": "release-distribution",
        "poll_timeout_seconds": 60,
    }
    params.update(overrides)
    params["idempotency_key"] = release_workflow_idempotency_key(REPO, params)
    payload = {
        "schema_version": 1,
        "request_id": "release-workflow-test-0001",
        "operation": "rest.releases.publish_from_workflow",
        "target": {"repository": REPO},
        "params": params,
    }
    return parse_request(MARKER + "\n" + json.dumps(payload))


class ReleaseWorkflowContractTests(unittest.TestCase):
    def test_exact_release_workflow_request_and_permissions(self):
        request = make_request()
        self.assertEqual(required_permissions_for_request(request), {
            "actions": "write", "contents": "write",
        })
        self.assertTrue(should_claim_idempotency({"operation": request.operation, "params": request.params}))

    def test_derives_idempotency_key_when_caller_omits_it(self):
        request = make_request()
        payload = {"schema_version": 1, "request_id": "release-workflow-test-0003",
                   "operation": "rest.releases.publish_from_workflow",
                   "target": {"repository": REPO},
                   "params": {key: value for key, value in request.params.items() if key != "idempotency_key"}}
        parsed = parse_request(MARKER + "\n" + json.dumps(payload))
        self.assertEqual(parsed.params["idempotency_key"], release_workflow_idempotency_key(REPO, parsed.params))

    def test_rejects_untrusted_workflow_path(self):
        with self.assertRaisesRegex(TaskError, "exact workflow file"):
            make_request(workflow_path="../release.yml")

    def test_retry_predecessor_does_not_change_semantic_release_idempotency(self):
        original = make_request(tag_input="release_tag")
        retry = make_request(tag_input="release_tag", retry_of_issue_number=14368)
        self.assertEqual(original.params["idempotency_key"], retry.params["idempotency_key"])
        self.assertEqual(retry.params["retry_of_issue_number"], 14368)

    def test_explicit_tag_input_is_validated_and_bound_to_idempotency(self):
        request = make_request(tag_input="release_tag")
        self.assertEqual(request.params["tag_input"], "release_tag")
        default_key = release_workflow_idempotency_key(REPO, {
            key: value for key, value in request.params.items() if key != "tag_input"
        })
        self.assertNotEqual(request.params["idempotency_key"], default_key)
        with self.assertRaisesRegex(TaskError, "tag_input must be one safe declared workflow input"):
            make_request(tag_input="release-tag")

    def test_rejects_key_not_bound_to_exact_release_intent(self):
        params = {
            "tag_name": "v1.2.3", "target_sha": SHA, "tag_message": "Release v1.2.3",
            "body": BODY, "workflow_path": ".github/workflows/release-distribution.yml",
            "artifact_name": "release-distribution", "idempotency_key": "release-workflow-v1:wrong",
        }
        payload = {"schema_version": 1, "request_id": "release-workflow-test-0002",
                   "operation": "rest.releases.publish_from_workflow",
                   "target": {"repository": REPO}, "params": params}
        with self.assertRaisesRegex(TaskError, "idempotency_key must bind"):
            parse_request(MARKER + "\n" + json.dumps(payload))


class ReleaseWorkflowClient:
    def __init__(self, conflicting_tag=False, tag_ref_visibility_404s=0, tag_object_visibility_404s=0):
        self.tag_exists = False
        self.conflicting_tag = conflicting_tag
        self.tag_ref_visibility_404s = tag_ref_visibility_404s
        self.tag_object_visibility_404s = tag_object_visibility_404s
        self.tag_ref_reads = 0
        self.tag_object_reads = 0
        self.calls = []

    def get(self, path):
        if path == "/repos/" + REPO:
            return {"full_name": REPO, "id": 42}
        if path.endswith("/git/ref/tags/v1.2.3"):
            if not self.tag_exists:
                raise GitHubAPIError(404, "not found")
            self.tag_ref_reads += 1
            if self.tag_ref_reads <= self.tag_ref_visibility_404s:
                raise GitHubAPIError(404, "tag ref not visible yet")
            return {"ref": "refs/tags/v1.2.3", "object": {"sha": TAG_OBJECT, "type": "tag"}}
        if path.endswith("/git/tags/" + TAG_OBJECT):
            self.tag_object_reads += 1
            if self.tag_object_reads <= self.tag_object_visibility_404s:
                raise GitHubAPIError(404, "tag object not visible yet")
            return {
                "tag": "v1.2.3", "message": "Release v1.2.3",
                "object": {"sha": ("c" * 40) if self.conflicting_tag else SHA, "type": "commit"},
            }
        if path.endswith("/commits/" + SHA):
            return {"sha": SHA}
        if path.endswith("/commits/" + ("c" * 40)):
            return {"sha": "c" * 40}
        if path.endswith("/contents/VERSION?ref=" + SHA):
            return {"encoding": "base64", "content": base64.b64encode(b"1.2.3").decode()}
        if path.endswith("/contents/CHANGELOG.md?ref=" + SHA):
            return {"encoding": "base64", "content": base64.b64encode(BODY.encode()).decode()}
        raise AssertionError("unexpected GET " + path)

    def paginate(self, path):
        if path.endswith("/releases?per_page=100"):
            return []
        if path.endswith("/actions/workflows"):
            return [{"id": 55, "path": ".github/workflows/release-distribution.yml", "state": "active"}]
        raise AssertionError("unexpected PAGINATE " + path)

    def request(self, method, path, payload=None, **kwargs):
        self.calls.append((method, path, payload, kwargs))
        if method == "POST" and path.endswith("/git/tags"):
            return {"sha": TAG_OBJECT}, {}
        if method == "POST" and path.endswith("/git/refs"):
            self.tag_exists = True
            return {}, {}
        raise AssertionError("unexpected REQUEST " + method + " " + path)


class ArtifactInventoryClient:
    def paginate(self, path):
        if path.endswith("/actions/workflows"):
            return [{"id": 55, "path": ".github/workflows/release-distribution.yml", "state": "active"}]
        if "/actions/workflows/55/runs?" in path:
            return [{
                "id": 123, "workflow_id": 55, "event": "push", "status": "completed",
                "conclusion": "success", "run_attempt": 1,
                "head_branch": "v1.2.3", "head_sha": SHA,
                "path": ".github/workflows/release-distribution.yml",
            }]
        if path.endswith("/actions/runs/123/artifacts"):
            return [{"id": 88, "name": "release-distribution", "expired": False, "size_in_bytes": 100}]
        raise AssertionError("unexpected PAGINATE " + path)

    def get(self, path):
        if path.endswith("/actions/runs/123"):
            return {
                "id": 123, "workflow_id": 55, "event": "push", "status": "completed",
                "conclusion": "success", "run_attempt": 1,
                "head_branch": "v1.2.3", "head_sha": SHA,
                "path": ".github/workflows/release-distribution.yml",
            }
        raise AssertionError("unexpected GET " + path)

    def request(self, method, path, payload=None, **kwargs):
        raise AssertionError("release inventory must not manually dispatch a replacement workflow")


class ExactRunDispatchClient(ArtifactInventoryClient):
    def __init__(self, *, visibility_404s=0, incomplete_reads=0, readback_status=200):
        self.visibility_404s = visibility_404s
        self.incomplete_reads = incomplete_reads
        self.readback_status = readback_status
        self.run_id_reads = 0
        self.run_list_reads = 0
        self.dispatch_calls = []

    def paginate(self, path):
        if path.endswith("/actions/workflows"):
            return [{"id": 55, "path": ".github/workflows/release-distribution.yml", "state": "active"}]
        if "/actions/workflows/55/runs?" in path:
            self.run_list_reads += 1
            return []
        if path.endswith("/actions/runs/123/artifacts"):
            return [{"id": 88, "name": "release-distribution", "expired": False, "size_in_bytes": 100}]
        raise AssertionError("unexpected PAGINATE " + path)

    def get(self, path):
        if path.endswith("/actions/runs/123"):
            self.run_id_reads += 1
            if self.run_id_reads <= self.visibility_404s:
                raise GitHubAPIError(404, "run not visible yet")
            if self.readback_status != 200:
                raise GitHubAPIError(self.readback_status, "run read-back failed")
            if self.run_id_reads <= self.visibility_404s + self.incomplete_reads:
                return {
                    "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                    "status": "completed", "conclusion": "success", "head_branch": "v1.2.3",
                    "head_sha": SHA, "path": ".github/workflows/release-distribution.yml",
                    "run_attempt": 1,
                }
            return {
                "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                "status": "completed", "conclusion": "success", "head_branch": "v1.2.3",
                "head_sha": SHA, "path": ".github/workflows/release-distribution.yml",
                "repository": {"full_name": REPO},
                "html_url": f"https://github.com/{REPO}/actions/runs/123",
                "display_title": "Release workflow / release-workflow-test-0001",
                "run_attempt": 1,
            }
        raise AssertionError("unexpected GET " + path)

    def request(self, method, path, payload=None, **kwargs):
        self.dispatch_calls.append((method, path, payload, kwargs))
        return {
            "workflow_run_id": 123,
            "run_url": f"https://api.github.com/repos/{REPO}/actions/runs/123",
            "html_url": f"https://github.com/{REPO}/actions/runs/123",
        }, {}


class RetryArtifactInventoryClient:
    def __init__(self, *, dispatch_already_exists=False, extra_tag_push=False,
                 unrelated_dispatch=False, predecessor_artifacts=False, ambiguous_dispatch=False):
        self.dispatched = dispatch_already_exists
        self.extra_tag_push = extra_tag_push
        self.unrelated_dispatch = unrelated_dispatch
        self.predecessor_artifacts = predecessor_artifacts
        self.ambiguous_dispatch = ambiguous_dispatch
        self.dispatch_calls = []

    def paginate(self, path):
        if path.endswith("/actions/workflows"):
            return [{"id": 55, "path": ".github/workflows/release-distribution.yml", "state": "active"}]
        if "/actions/workflows/55/runs?" in path:
            runs = [{
                "id": 517, "workflow_id": 55, "event": "push", "status": "completed",
                "conclusion": "failure", "head_branch": "v1.2.3", "head_sha": SHA,
                "path": ".github/workflows/release-distribution.yml",
            }]
            if self.extra_tag_push:
                runs.append({
                    "id": 518, "workflow_id": 55, "event": "push", "status": "completed",
                    "conclusion": "failure", "head_branch": "v1.2.3", "head_sha": SHA,
                    "path": ".github/workflows/release-distribution.yml",
                })
            if self.dispatched:
                runs.append({
                    "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                    "status": "completed", "conclusion": "success",
                    "head_branch": "v1.2.3", "head_sha": SHA,
                    "path": ".github/workflows/release-distribution.yml",
                    "display_title": "Release workflow / release-workflow-test-0001",
                })
            if self.unrelated_dispatch:
                runs.append({
                    "id": 124, "workflow_id": 55, "event": "workflow_dispatch",
                    "status": "completed", "conclusion": "success",
                    "head_branch": "v1.2.3", "head_sha": SHA,
                    "path": ".github/workflows/release-distribution.yml",
                    "display_title": "Manual release / other-request",
                })
            return runs
        if path.endswith("/actions/runs/517/artifacts"):
            artifacts = [{"id": 90, "name": "unexpected"}] if self.predecessor_artifacts else []
            return artifacts
        if path.endswith("/actions/runs/123/artifacts"):
            return [
                {"id": 88, "name": "release-distribution", "expired": False, "size_in_bytes": 100}
            ]
        raise AssertionError("unexpected PAGINATE " + path)

    def get(self, path):
        if path.endswith("/actions/runs/517"):
            return {
                "id": 517, "workflow_id": 55, "event": "push", "status": "completed",
                "conclusion": "failure", "head_branch": "v1.2.3", "head_sha": SHA,
                "ref": "refs/tags/v1.2.3", "run_attempt": 1,
                "path": ".github/workflows/release-distribution.yml",
            }
        if path.endswith("/actions/runs/123"):
            return {
                "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                "status": "completed", "conclusion": "success",
                "ref": "refs/tags/v1.2.3", "run_attempt": 1,
                "head_branch": "v1.2.3", "head_sha": SHA,
                "path": ".github/workflows/release-distribution.yml",
                "repository": {"full_name": REPO},
                "html_url": f"https://github.com/{REPO}/actions/runs/123",
                "display_title": "Release workflow / release-workflow-test-0001",
            }
        raise AssertionError("unexpected GET " + path)

    def request(self, method, path, payload=None, **kwargs):
        self.dispatch_calls.append((method, path, payload))
        if self.ambiguous_dispatch:
            raise GitHubAPIError(503, "upstream unavailable")
        self.dispatched = True
        return {}, {}




class ReusableSuccessfulArtifactClient(RetryArtifactInventoryClient):
    def paginate(self, path):
        if path.endswith("/actions/workflows"):
            return [{"id": 55, "path": ".github/workflows/release-distribution.yml", "state": "active"}]
        if "/actions/workflows/55/runs?" in path:
            return [{
                "id": 517, "workflow_id": 55, "event": "push", "status": "completed",
                "conclusion": "success", "head_branch": "v1.2.3", "head_sha": SHA,
                "path": ".github/workflows/release-distribution.yml",
            }]
        if path.endswith("/actions/runs/517/artifacts"):
            return [{"id": 90, "name": "release-distribution", "expired": False, "size_in_bytes": 100}]
        raise AssertionError("unexpected PAGINATE " + path)

    def get(self, path):
        if path.endswith("/actions/runs/517"):
            return {
                "id": 517, "workflow_id": 55, "event": "push", "status": "completed",
                "conclusion": "success", "head_branch": "v1.2.3", "head_sha": SHA,
                "run_attempt": 1, "path": ".github/workflows/release-distribution.yml",
            }
        raise AssertionError("unexpected GET " + path)


class MismatchedWorkflowPathClient(ArtifactInventoryClient):
    def paginate(self, path):
        if "/actions/workflows/55/runs?" in path:
            return [{
                "id": 123, "workflow_id": 55, "event": "push", "status": "completed",
                "conclusion": "success", "head_branch": "v1.2.3", "head_sha": SHA,
                "path": ".github/workflows/other-release.yml",
            }]
        return super().paginate(path)


class ArtifactInventoryTests(unittest.TestCase):

    def test_safe_retry_reuses_exact_successful_tag_push_artifact_without_a_ref_field(self):
        from gateway.api_executor import _release_workflow_artifact_inventory
        request = make_request(retry_of_issue_number=15167)
        predecessor = {
            "issue_number": 15167, "failed_run_id": 517, "workflow_id": 55,
            "tag_name": "v1.2.3", "target_sha": SHA,
            "workflow_path": request.params["workflow_path"],
            "reuse_successful_artifact": True, "artifact_id": 90,
            "artifact_size_in_bytes": 100, "artifact_count": 1,
            "expired_artifact_count": 0, "usable_artifact_count": 1,
        }
        client = ReusableSuccessfulArtifactClient()

        def download(command, **kwargs):
            root = __import__("pathlib").Path(command[command.index("--dir") + 1])
            (root / "distribution.zip").write_bytes(b"archive")

        with patch("gateway.api_executor.subprocess.run", side_effect=download):
            run_id, _, _, source = _release_workflow_artifact_inventory(
                client, request, "token", 55, "v1.2.3", SHA, "release-distribution", 60,
                retry_predecessor=predecessor,
            )
        self.assertEqual(run_id, 517)
        self.assertEqual(client.dispatch_calls, [])
        self.assertTrue(source["reused_successful_tag_push_run"])
        self.assertFalse(source["dispatch_requested"])

    def test_retry_ignores_only_the_predecessor_failed_tag_push_and_dispatches_once(self):
        from gateway.api_executor import _release_workflow_artifact_inventory
        request = make_request(retry_of_issue_number=15167)
        predecessor = {"issue_number": 15167, "failed_run_id": 517, "workflow_id": 55,
                       "tag_name": "v1.2.3", "target_sha": SHA, "workflow_path": request.params["workflow_path"], "artifact_count": 0}
        client = RetryArtifactInventoryClient()
        def download(command, **kwargs):
            root = __import__("pathlib").Path(command[command.index("--dir") + 1])
            (root / "distribution.zip").write_bytes(b"archive")
        with patch("gateway.api_executor.subprocess.run", side_effect=download):
            run_id, _, _, source = _release_workflow_artifact_inventory(
                client, request, "token", 55, "v1.2.3", SHA, "release-distribution", 60,
                retry_predecessor=predecessor,
            )
        self.assertEqual(run_id, 123)
        self.assertEqual(len(client.dispatch_calls), 1)
        self.assertTrue(source["dispatch_requested"])
        self.assertEqual(source["ignored_failed_tag_push_run_id"], 517)
        self.assertTrue(source["idempotency_claim_reused"])

    def test_retry_reuses_an_existing_exact_successful_dispatch(self):
        from gateway.api_executor import _release_workflow_artifact_inventory
        request = make_request(retry_of_issue_number=15167)
        predecessor = {"issue_number": 15167, "failed_run_id": 517, "workflow_id": 55,
                       "tag_name": "v1.2.3", "target_sha": SHA, "workflow_path": request.params["workflow_path"], "artifact_count": 0}
        client = RetryArtifactInventoryClient(dispatch_already_exists=True)
        def download(command, **kwargs):
            root = __import__("pathlib").Path(command[command.index("--dir") + 1])
            (root / "distribution.zip").write_bytes(b"archive")
        with patch("gateway.api_executor.subprocess.run", side_effect=download):
            run_id, _, _, source = _release_workflow_artifact_inventory(
                client, request, "token", 55, "v1.2.3", SHA, "release-distribution", 60,
                retry_predecessor=predecessor,
            )
        self.assertEqual(run_id, 123)
        self.assertEqual(client.dispatch_calls, [])
        self.assertFalse(source["dispatch_requested"])

    def test_retry_fails_closed_on_multiple_tag_push_runs_or_unrelated_dispatch(self):
        from gateway.api_executor import _release_workflow_artifact_inventory
        request = make_request(retry_of_issue_number=15167)
        predecessor = {"issue_number": 15167, "failed_run_id": 517, "workflow_id": 55,
                       "tag_name": "v1.2.3", "target_sha": SHA, "workflow_path": request.params["workflow_path"], "artifact_count": 0}
        for client in (
            RetryArtifactInventoryClient(extra_tag_push=True),
            RetryArtifactInventoryClient(unrelated_dispatch=True),
        ):
            with self.assertRaises(TaskError):
                _release_workflow_artifact_inventory(
                    client, request, "token", 55, "v1.2.3", SHA, "release-distribution", 60,
                    retry_predecessor=predecessor,
                )
            self.assertEqual(client.dispatch_calls, [])

    def test_retry_fails_closed_if_predecessor_artifact_appears(self):
        from gateway.api_executor import _release_workflow_artifact_inventory
        request = make_request(retry_of_issue_number=15167)
        predecessor = {"issue_number": 15167, "failed_run_id": 517, "workflow_id": 55,
                       "tag_name": "v1.2.3", "target_sha": SHA, "workflow_path": request.params["workflow_path"], "artifact_count": 0}
        client = RetryArtifactInventoryClient(predecessor_artifacts=True)
        with self.assertRaisesRegex(TaskError, "artifact inventory changed after reconciliation"):
            _release_workflow_artifact_inventory(
                client, request, "token", 55, "v1.2.3", SHA, "release-distribution", 60,
                retry_predecessor=predecessor,
            )
        self.assertEqual(client.dispatch_calls, [])

    def test_ambiguous_dispatch_is_read_back_without_a_second_dispatch(self):
        from gateway.api_executor import _release_workflow_artifact_inventory
        request = make_request(retry_of_issue_number=15167)
        predecessor = {"issue_number": 15167, "failed_run_id": 517, "workflow_id": 55,
                       "tag_name": "v1.2.3", "target_sha": SHA, "workflow_path": request.params["workflow_path"], "artifact_count": 0}
        client = RetryArtifactInventoryClient(ambiguous_dispatch=True)
        with patch("gateway.api_executor.time.sleep"):
            with self.assertRaisesRegex(TaskError, "no second dispatch"):
                _release_workflow_artifact_inventory(
                    client, request, "token", 55, "v1.2.3", SHA, "release-distribution", 60,
                    retry_predecessor=predecessor,
                )
        self.assertEqual(len(client.dispatch_calls), 1)

    def test_inventory_rejects_mismatched_workflow_path(self):
        from gateway.api_executor import _release_workflow_artifact_inventory
        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 1]):
            with self.assertRaisesRegex(TaskError, "exact active workflow path"):
                _release_workflow_artifact_inventory(
                    MismatchedWorkflowPathClient(), make_request(), "token", 55,
                    "v1.2.3", SHA, "release-distribution", 60,
                )

    def test_inventory_verifies_exact_run_and_hashes_each_artifact_file(self):
        from gateway.api_executor import _release_workflow_artifact_inventory
        request = make_request()
        def download(command, **kwargs):
            root = __import__("pathlib").Path(command[command.index("--dir") + 1])
            (root / "distribution.zip").write_bytes(b"archive")
            (root / "release-manifest.json").write_text('{"version":"1.2.3"}', encoding="utf-8")
        with patch("gateway.api_executor.subprocess.run", side_effect=download):
            run_id, files, assets, source = _release_workflow_artifact_inventory(
                ArtifactInventoryClient(), request, "token", 55, "v1.2.3", SHA,
                "release-distribution", 60,
            )
        self.assertEqual(run_id, 123)
        self.assertEqual(set(files), {"distribution.zip", "release-manifest.json"})
        self.assertEqual(len(assets), 2)
        self.assertEqual(source["artifact_id"], 88)
        self.assertEqual(source["source_sha"], SHA)
        self.assertEqual(source["event"], "push")
        self.assertFalse(source["dispatch_requested"])
        self.assertEqual(assets[0]["sha256"], __import__("hashlib").sha256(files[assets[0]["name"]]).hexdigest())

    def test_inventory_reuses_existing_correlated_dispatch_without_dispatching_again(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        class ExistingDispatchClient(ArtifactInventoryClient):
            def paginate(self, path):
                if path.endswith("/actions/workflows"):
                    return super().paginate(path)
                if "/actions/workflows/55/runs?" in path:
                    return [{
                        "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                        "ref": "refs/tags/v1.2.3", "run_attempt": 1, "status": "completed", "conclusion": "success",
                        "ref": "refs/tags/v1.2.3", "run_attempt": 1,
                        "head_branch": "v1.2.3", "head_sha": SHA,
                        "path": ".github/workflows/release-distribution.yml",
                        "repository": {"full_name": REPO},
                        "html_url": f"https://github.com/{REPO}/actions/runs/123",
                        "display_title": "Release workflow / release-workflow-test-0001",
                    }]
                return super().paginate(path)

            def get(self, path):
                if path.endswith("/actions/runs/123"):
                    return {
                        "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                        "ref": "refs/tags/v1.2.3", "run_attempt": 1, "status": "completed", "conclusion": "success",
                        "head_branch": "v1.2.3", "head_sha": SHA,
                        "path": ".github/workflows/release-distribution.yml",
                        "repository": {"full_name": REPO},
                        "html_url": f"https://github.com/{REPO}/actions/runs/123",
                        "display_title": "Release workflow / release-workflow-test-0001",
                    }
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                raise AssertionError("an existing exact correlated run must be reconciled, not redispatched")

        def download(command, **kwargs):
            root = __import__("pathlib").Path(command[command.index("--dir") + 1])
            (root / "distribution.zip").write_bytes(b"archive")
        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 1, 2]), \
             patch("gateway.api_executor.subprocess.run", side_effect=download):
            run_id, _, _, source = _release_workflow_artifact_inventory(
                ExistingDispatchClient(), make_request(), "token", 55,
                "v1.2.3", SHA, "release-distribution", 60,
            )
        self.assertEqual(run_id, 123)
        self.assertFalse(source["dispatch_requested"])
        self.assertEqual(source["event"], "workflow_dispatch")

    def test_inventory_dispatches_and_accepts_exact_correlated_workflow_dispatch(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        class ManualDispatchClient(ArtifactInventoryClient):
            def __init__(self):
                self.dispatched = False
                self.dispatch_calls = []

            def paginate(self, path):
                if path.endswith("/actions/workflows"):
                    return super().paginate(path)
                if "/actions/workflows/55/runs?" in path:
                    if not self.dispatched:
                        return []
                    return [{
                        "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                        "ref": "refs/tags/v1.2.3", "run_attempt": 1, "status": "completed", "conclusion": "success",
                        "head_branch": "v1.2.3", "head_sha": SHA,
                        "path": ".github/workflows/release-distribution.yml",
                        "display_title": "Release workflow / release-workflow-test-0001",
                    }]
                return super().paginate(path)

            def get(self, path):
                if path.endswith("/actions/runs/123"):
                    return {
                        "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                        "ref": "refs/tags/v1.2.3", "run_attempt": 1, "status": "completed", "conclusion": "success",
                        "head_branch": "v1.2.3", "head_sha": SHA,
                        "path": ".github/workflows/release-distribution.yml",
                        "repository": {"full_name": REPO},
                        "html_url": "https://github.com/example-org/example-repo/actions/runs/123",
                        "display_title": "Release workflow / release-workflow-test-0001",
                    }
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                self.dispatch_calls.append((method, path, payload))
                self.asserted = (
                    method == "POST"
                    and path.endswith("/actions/workflows/55/dispatches")
                    and payload == {
                        "ref": "v1.2.3",
                        "inputs": {
                            "gateway_request_id": "release-workflow-test-0001",
                            "tag": "v1.2.3",
                        },
                        "return_run_details": True,
                    }
                    and kwargs.get("api_version") == "2026-03-10"
                )
                self.dispatched = True
                return {
                    "workflow_run_id": 123,
                    "run_url": "https://api.github.com/repos/example-org/example-repo/actions/runs/123",
                    "html_url": "https://github.com/example-org/example-repo/actions/runs/123",
                }, {}

        request = make_request()
        client = ManualDispatchClient()

        def download(command, **kwargs):
            root = __import__("pathlib").Path(command[command.index("--dir") + 1])
            (root / "distribution.zip").write_bytes(b"archive")
            (root / "release-manifest.json").write_text('{"version":"1.2.3"}', encoding="utf-8")

        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 5, 11, 12]), \
             patch("gateway.api_executor.time.sleep"), \
             patch("gateway.api_executor.subprocess.run", side_effect=download):
            run_id, files, assets, source = _release_workflow_artifact_inventory(
                client, request, "token", 55, "v1.2.3", SHA, "release-distribution", 60,
            )
        self.assertEqual(run_id, 123)
        self.assertTrue(client.asserted)
        self.assertEqual(len(client.dispatch_calls), 1)
        self.assertEqual(source["event"], "workflow_dispatch")
        self.assertTrue(source["dispatch_requested"])
        self.assertEqual(set(files), {"distribution.zip", "release-manifest.json"})
        self.assertEqual(len(assets), 2)

    def test_inventory_polls_exact_dispatch_run_id_after_visibility_404s(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        client = ExactRunDispatchClient(visibility_404s=2)

        def download(command, **kwargs):
            root = __import__("pathlib").Path(command[command.index("--dir") + 1])
            (root / "distribution.zip").write_bytes(b"archive")

        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 0, 11, 12]), \
             patch("gateway.api_executor.time.sleep") as sleep, \
             patch("gateway.api_executor.subprocess.run", side_effect=download):
            run_id, _, _, source = _release_workflow_artifact_inventory(
                client, make_request(), "token", 55, "v1.2.3", SHA, "release-distribution", 60,
            )

        self.assertEqual(run_id, 123)
        self.assertEqual(client.run_id_reads, 4)
        self.assertEqual(client.run_list_reads, 1)
        self.assertEqual(len(client.dispatch_calls), 1)
        self.assertEqual(client.dispatch_calls[0][2]["return_run_details"], True)
        self.assertEqual(client.dispatch_calls[0][3].get("api_version"), "2026-03-10")
        self.assertEqual(sum(call.args == (1,) for call in sleep.call_args_list), 2)
        self.assertEqual(source["event"], "workflow_dispatch")
        self.assertTrue(source["dispatch_requested"])

    def test_inventory_retries_incomplete_exact_dispatch_metadata_without_redispatch(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        client = ExactRunDispatchClient(incomplete_reads=2)

        def download(command, **kwargs):
            root = __import__("pathlib").Path(command[command.index("--dir") + 1])
            (root / "distribution.zip").write_bytes(b"archive")

        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 11, 12]), \
             patch("gateway.api_executor.time.sleep") as sleep, \
             patch("gateway.api_executor.subprocess.run", side_effect=download):
            run_id, _, _, source = _release_workflow_artifact_inventory(
                client, make_request(), "token", 55, "v1.2.3", SHA, "release-distribution", 60,
            )

        self.assertEqual(run_id, 123)
        self.assertEqual(client.run_id_reads, 4)
        self.assertEqual(len(client.dispatch_calls), 1)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(source["event"], "workflow_dispatch")

    def test_inventory_rejects_conflicting_exact_dispatch_identity_without_redispatch(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        class ConflictingRunClient(ExactRunDispatchClient):
            def get(self, path):
                candidate = super().get(path)
                if isinstance(candidate, dict) and self.run_id_reads == 1:
                    candidate["head_sha"] = "f" * 40
                return candidate

        client = ConflictingRunClient()
        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 11]), \
             patch("gateway.api_executor.time.sleep") as sleep:
            with self.assertRaisesRegex(TaskError, "conflicting exact-run identity"):
                _release_workflow_artifact_inventory(
                    client, make_request(), "token", 55, "v1.2.3", SHA, "release-distribution", 60,
                )

        self.assertEqual(client.run_id_reads, 1)
        self.assertEqual(len(client.dispatch_calls), 1)
        self.assertEqual(sleep.call_count, 0)

    def test_inventory_does_not_redispatch_when_exact_run_remains_404(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        client = ExactRunDispatchClient(visibility_404s=99, readback_status=404)
        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 11]), \
             patch("gateway.api_executor.time.sleep") as sleep:
            with self.assertRaisesRegex(TaskError, "five bounded reads"):
                _release_workflow_artifact_inventory(
                    client, make_request(), "token", 55, "v1.2.3", SHA, "release-distribution", 60,
                )

        self.assertEqual(client.run_id_reads, 5)
        self.assertEqual(len(client.dispatch_calls), 1)
        self.assertEqual(sum(call.args == (1,) for call in sleep.call_args_list), 4)

    def test_inventory_does_not_retry_non_404_exact_run_readback_errors(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        client = ExactRunDispatchClient(readback_status=403)
        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 11]), \
             patch("gateway.api_executor.time.sleep") as sleep:
            with self.assertRaisesRegex(TaskError, "exact run read-back failed"):
                _release_workflow_artifact_inventory(
                    client, make_request(), "token", 55, "v1.2.3", SHA, "release-distribution", 60,
                )

        self.assertEqual(client.run_id_reads, 1)
        self.assertEqual(len(client.dispatch_calls), 1)
        self.assertEqual(sum(call.args == (1,) for call in sleep.call_args_list), 0)

    def test_inventory_dispatches_explicit_release_tag_input(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        request = make_request(tag_input="release_tag")

        class ExplicitInputClient(ArtifactInventoryClient):
            def __init__(self):
                self.dispatched = False
                self.dispatch_payload = None

            def paginate(self, path):
                if path.endswith("/actions/workflows"):
                    return super().paginate(path)
                if "/actions/workflows/55/runs?" in path:
                    if not self.dispatched:
                        return []
                    return [{
                        "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                        "ref": "refs/tags/v1.2.3", "run_attempt": 1, "status": "completed", "conclusion": "success",
                        "head_branch": "v1.2.3", "head_sha": SHA,
                        "path": ".github/workflows/release-distribution.yml",
                        "display_title": "Release workflow / release-workflow-test-0001",
                    }]
                return super().paginate(path)

            def get(self, path):
                if path.endswith("/actions/runs/123"):
                    return {
                        "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                        "ref": "refs/tags/v1.2.3", "run_attempt": 1, "status": "completed", "conclusion": "success",
                        "head_branch": "v1.2.3", "head_sha": SHA,
                        "path": ".github/workflows/release-distribution.yml",
                        "repository": {"full_name": REPO},
                        "html_url": "https://github.com/example-org/example-repo/actions/runs/123",
                        "display_title": "Release workflow / release-workflow-test-0001",
                    }
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                self.dispatch_payload = payload
                self.dispatch_kwargs = kwargs
                self.dispatched = True
                return {
                    "workflow_run_id": 123,
                    "run_url": "https://api.github.com/repos/example-org/example-repo/actions/runs/123",
                    "html_url": "https://github.com/example-org/example-repo/actions/runs/123",
                }, {}

        client = ExplicitInputClient()
        def download(command, **kwargs):
            root = __import__("pathlib").Path(command[command.index("--dir") + 1])
            (root / "distribution.zip").write_bytes(b"archive")
        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 5, 11, 12]), \
             patch("gateway.api_executor.time.sleep"), \
             patch("gateway.api_executor.subprocess.run", side_effect=download):
            run_id, _, _, source = _release_workflow_artifact_inventory(
                client, request, "token", 55, "v1.2.3", SHA, "release-distribution", 60,
            )
        self.assertEqual(run_id, 123)
        self.assertEqual(client.dispatch_payload, {
            "ref": "v1.2.3",
            "inputs": {
                "gateway_request_id": request.request_id,
                "release_tag": "v1.2.3",
            },
            "return_run_details": True,
        })
        self.assertEqual(client.dispatch_kwargs.get("api_version"), "2026-03-10")
        self.assertEqual(source["tag_input"], "release_tag")

    def test_inventory_ignores_unrelated_historical_dispatch_and_starts_exact_request(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        class UncorrelatedManualDispatchClient(ArtifactInventoryClient):
            def __init__(self):
                self.dispatch_payload = None

            def paginate(self, path):
                if path.endswith("/actions/workflows"):
                    return super().paginate(path)
                if "/actions/workflows/55/runs?" in path:
                    return [{
                        "id": 123, "workflow_id": 55, "event": "workflow_dispatch",
                        "ref": "refs/tags/v1.2.3", "run_attempt": 1, "status": "completed", "conclusion": "failure",
                        "head_branch": "v1.2.3", "head_sha": SHA,
                        "path": ".github/workflows/release-distribution.yml",
                        "display_title": "Manual release / unrelated-request",
                    }]
                raise AssertionError("unexpected PAGINATE " + path)

            def request(self, method, path, payload=None, **kwargs):
                self.dispatch_payload = {"method": method, "path": path, "payload": payload}
                return {}, {}

        client = UncorrelatedManualDispatchClient()
        request = make_request()
        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 1, 11, 61]), \
             patch("gateway.api_executor.time.sleep"):
            with self.assertRaisesRegex(TaskError, "did not complete successfully before timeout"):
                _release_workflow_artifact_inventory(
                    client, request, "token", 55,
                    "v1.2.3", SHA, "release-distribution", 60,
                )
        self.assertEqual(client.dispatch_payload["method"], "POST")
        self.assertEqual(client.dispatch_payload["payload"]["inputs"]["gateway_request_id"], request.request_id)
        self.assertEqual(client.dispatch_payload["payload"]["inputs"]["tag"], "v1.2.3")

    def test_inventory_fails_closed_on_failed_tag_run_without_retry(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        class FailedTagRunClient(ArtifactInventoryClient):
            def paginate(self, path):
                if path.endswith("/actions/workflows"):
                    return super().paginate(path)
                if "/actions/workflows/55/runs?" in path:
                    return [{
                        "id": 123, "workflow_id": 55, "event": "push",
                        "status": "completed", "conclusion": "failure",
                        "head_branch": "v1.2.3", "head_sha": SHA,
                        "path": ".github/workflows/release-distribution.yml",
                    }]
                raise AssertionError("unexpected PAGINATE " + path)

        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 1, 2]):
            with self.assertRaisesRegex(TaskError, "workflow failed"):
                _release_workflow_artifact_inventory(
                    FailedTagRunClient(), make_request(), "token", 55,
                    "v1.2.3", SHA, "release-distribution", 60,
                )

    def test_inventory_rejects_multiple_runs_for_the_same_tag_and_source(self):
        from gateway.api_executor import _release_workflow_artifact_inventory

        class AmbiguousTagRunClient(ArtifactInventoryClient):
            def paginate(self, path):
                if path.endswith("/actions/workflows"):
                    return super().paginate(path)
                if "/actions/workflows/55/runs?" in path:
                    return [
                        {
                            "id": 123, "workflow_id": 55, "event": "push",
                            "status": "completed", "conclusion": "success",
                            "head_branch": "v1.2.3", "head_sha": SHA,
                            "path": ".github/workflows/release-distribution.yml",
                        },
                        {
                            "id": 124, "workflow_id": 55, "event": "push",
                            "status": "completed", "conclusion": "success",
                            "head_branch": "v1.2.3", "head_sha": SHA,
                            "path": ".github/workflows/release-distribution.yml",
                        },
                    ]
                raise AssertionError("unexpected PAGINATE " + path)

        with patch("gateway.api_executor.time.monotonic", side_effect=[0, 1]):
            with self.assertRaisesRegex(TaskError, "multiple .* workflow runs"):
                _release_workflow_artifact_inventory(
                    AmbiguousTagRunClient(), make_request(), "token", 55,
                    "v1.2.3", SHA, "release-distribution", 60,
                )


class ReleaseWorkflowExecutionTests(unittest.TestCase):
    def test_missing_changelog_heading_fails_before_any_tag_mutation(self):
        request = make_request(body='Release v1.2.3 without the required changelog heading')
        client = ReleaseWorkflowClient()
        with self.assertRaisesRegex(TaskError, 'exact matching CHANGELOG.md section heading'):
            execute(request, 'token', client=client)
        self.assertEqual(client.calls, [])

    def test_missing_release_workflow_fails_before_any_tag_mutation(self):
        class MissingWorkflowClient(ReleaseWorkflowClient):
            def paginate(self, path):
                if path.endswith('/actions/workflows'): return []
                return super().paginate(path)
        client = MissingWorkflowClient()
        with self.assertRaisesRegex(TaskError, 'exact release workflow must exist once and be active'):
            execute(make_request(), 'token', client=client)
        self.assertEqual(client.calls, [])

    def test_mismatched_version_tag_fails_before_any_tag_mutation(self):
        client = ReleaseWorkflowClient()
        with self.assertRaisesRegex(TaskError, 'configured version marker and tag template'):
            execute(make_request(tag_name='v1.2.4'), 'token', client=client)
        self.assertEqual(client.calls, [])
    def test_one_execution_creates_tag_waits_for_artifact_and_publishes_bundle(self):
        request = make_request()
        client = ReleaseWorkflowClient()
        inventory = (
            123,
            {"distribution.zip": b"archive"},
            [{"name": "distribution.zip", "content_type": "application/zip",
              "artifact_path": "distribution.zip", "sha256": "c" * 64}],
            {"workflow_id": 55, "workflow_path": request.params["workflow_path"],
             "workflow_run_id": 123, "artifact_id": 88, "artifact_name": "release-distribution",
             "source_sha": SHA, "asset_count": 1, "total_size": 7},
        )
        with patch("gateway.api_executor._release_workflow_artifact_inventory", return_value=inventory), \
             patch("gateway.api_executor._publish_release_bundle",
                   return_value={"status": "ok", "data": {"release_id": 99, "verified": True}}) as publish:
            result = execute(request, "token", client=client)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["tag_created"])
        self.assertTrue(result["data"]["release"]["verified"])
        self.assertEqual(result["data"]["workflow"]["workflow_run_id"], 123)
        self.assertEqual(len([call for call in client.calls if call[1].endswith("/git/tags")]), 1)
        self.assertEqual(len([call for call in client.calls if call[1].endswith("/git/refs")]), 1)
        publish.assert_called_once()


    def test_created_tag_readback_polls_transient_404s_without_duplicate_writes(self):
        from gateway.api_executor import _publish_release_from_workflow

        request = make_request()
        client = ReleaseWorkflowClient(tag_ref_visibility_404s=2, tag_object_visibility_404s=1)
        inventory = (
            123, {"distribution.zip": b"archive"},
            [{"name": "distribution.zip", "content_type": "application/zip",
              "artifact_path": "distribution.zip", "sha256": "c" * 64}],
            {"workflow_id": 55, "workflow_path": request.params["workflow_path"],
             "workflow_run_id": 123, "artifact_id": 88, "artifact_name": "release-distribution",
             "source_sha": SHA, "asset_count": 1, "total_size": 7},
        )
        with patch("gateway.api_executor._release_workflow_artifact_inventory", return_value=inventory), \
             patch("gateway.api_executor._publish_release_bundle",
                   return_value={"status": "ok", "data": {"release_id": 99, "verified": True}}), \
             patch("gateway.api_executor.time.sleep") as sleep:
            result = _publish_release_from_workflow(client, request, "token")

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["tag_created"])
        self.assertEqual(client.tag_ref_reads, 3)
        self.assertEqual(client.tag_object_reads, 2)
        self.assertEqual(len([call for call in client.calls if call[1].endswith("/git/tags")]), 1)
        self.assertEqual(len([call for call in client.calls if call[1].endswith("/git/refs")]), 1)
        self.assertEqual(sleep.call_count, 3)

    def test_created_tag_readback_persistent_404_fails_without_redispatch_or_duplicate_writes(self):
        from gateway.api_executor import _publish_release_from_workflow

        request = make_request()
        client = ReleaseWorkflowClient(tag_ref_visibility_404s=99)
        with patch("gateway.api_executor._release_workflow_artifact_inventory") as inventory, \
             patch("gateway.api_executor.time.sleep") as sleep:
            with self.assertRaisesRegex(GitHubAPIError, "404"):
                _publish_release_from_workflow(client, request, "token")

        inventory.assert_not_called()
        self.assertEqual(client.tag_ref_reads, 5)
        self.assertEqual(len([call for call in client.calls if call[1].endswith("/git/tags")]), 1)
        self.assertEqual(len([call for call in client.calls if call[1].endswith("/git/refs")]), 1)
        self.assertEqual(sleep.call_count, 4)

    def test_retry_reuses_existing_annotated_tag_without_retagging(self):
        from gateway.api_executor import _publish_release_from_workflow
        request = make_request(retry_of_issue_number=15167)
        client = ReleaseWorkflowClient()
        client.tag_exists = True
        predecessor = {
            "issue_number": 15167,
            "idempotency_key": request.params["idempotency_key"],
            "tag_name": "v1.2.3",
            "target_sha": SHA,
            "workflow_path": request.params["workflow_path"],
            "workflow_id": 55,
            "tag_ref_sha": TAG_OBJECT,
            "failed_run_id": 517,
        }
        inventory = (
            123, {"distribution.zip": b"archive"},
            [{"name": "distribution.zip", "content_type": "application/zip",
              "artifact_path": "distribution.zip", "sha256": "c" * 64}],
            {"workflow_id": 55, "workflow_path": request.params["workflow_path"],
             "workflow_run_id": 123, "artifact_id": 88, "artifact_name": "release-distribution",
             "source_sha": SHA, "asset_count": 1, "total_size": 7,
             "ignored_failed_tag_push_run_id": 517, "idempotency_claim_reused": True},
        )
        with patch("gateway.api_executor._release_workflow_artifact_inventory", return_value=inventory) as inventory_call, \
             patch("gateway.api_executor._publish_release_bundle",
                   return_value={"status": "ok", "data": {"release_id": 99, "verified": True}}):
            result = _publish_release_from_workflow(client, request, "token", retry_predecessor=predecessor)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data"]["tag_created"])
        self.assertEqual(result["data"]["retry_of_issue_number"], 15167)
        self.assertEqual(result["data"]["workflow"]["ignored_failed_tag_push_run_id"], 517)
        self.assertEqual(len([call for call in client.calls if call[1].endswith("/git/tags")]), 0)
        self.assertEqual(len([call for call in client.calls if call[1].endswith("/git/refs")]), 0)
        inventory_call.assert_called_once()

    def test_existing_draft_or_release_blocks_retry_before_dispatch(self):
        from gateway.api_executor import _publish_release_from_workflow
        class ExistingReleaseClient(ReleaseWorkflowClient):
            def paginate(self, path):
                if path.endswith("/releases?per_page=100"):
                    return [{"tag_name": "v1.2.3", "draft": True}]
                return super().paginate(path)
        request = make_request(retry_of_issue_number=15167)
        client = ExistingReleaseClient()
        client.tag_exists = True
        predecessor = {
            "issue_number": 15167, "idempotency_key": request.params["idempotency_key"],
            "tag_name": "v1.2.3", "target_sha": SHA,
            "workflow_path": request.params["workflow_path"], "workflow_id": 55,
            "tag_ref_sha": TAG_OBJECT, "failed_run_id": 517,
        }
        with patch("gateway.api_executor._release_workflow_artifact_inventory") as inventory:
            with self.assertRaisesRegex(TaskError, "draft or published release already exists"):
                _publish_release_from_workflow(client, request, "token", retry_predecessor=predecessor)
        inventory.assert_not_called()
        self.assertEqual(client.calls, [])

    def test_retry_fails_closed_if_immutable_tag_is_missing(self):
        from gateway.api_executor import _publish_release_from_workflow
        request = make_request(retry_of_issue_number=15167)
        client = ReleaseWorkflowClient()
        predecessor = {
            "issue_number": 15167, "idempotency_key": request.params["idempotency_key"],
            "tag_name": "v1.2.3", "target_sha": SHA,
            "workflow_path": request.params["workflow_path"], "workflow_id": 55,
            "tag_ref_sha": TAG_OBJECT, "failed_run_id": 517,
        }
        with patch("gateway.api_executor._release_workflow_artifact_inventory") as inventory:
            with self.assertRaisesRegex(TaskError, "will never retag"):
                _publish_release_from_workflow(client, request, "token", retry_predecessor=predecessor)
        inventory.assert_not_called()
        self.assertEqual(client.calls, [])

    def test_existing_tag_on_different_commit_fails_before_build(self):
        request = make_request()
        client = ReleaseWorkflowClient(conflicting_tag=True)
        client.tag_exists = True
        with patch("gateway.api_executor._release_workflow_artifact_inventory") as inventory:
            with self.assertRaisesRegex(TaskError, "annotated release tag metadata or target"):
                execute(request, "token", client=client)
        inventory.assert_not_called()


if __name__ == "__main__":
    unittest.main()

class ReleaseWorkflowProductNamespaceTests(unittest.TestCase):
    def test_sdk_style_version_and_changelog_paths_with_custom_tag_prefix(self):
        request = make_request(
            tag_name="sdk-v1.2.3-beta.1",
            tag_message="Release SDK 1.2.3 beta 1",
            body="## [1.2.3-beta.1] - 2026-12-22\n\n### Fixed\n- Correct SDK release metadata.\n",
            version_file="callrecorder-sdk/VERSION",
            changelog_file="callrecorder-sdk/CHANGELOG.md",
            tag_prefix="sdk-v",
        )
        self.assertEqual(request.params["version_file"], "callrecorder-sdk/VERSION")
        self.assertEqual(request.params["changelog_file"], "callrecorder-sdk/CHANGELOG.md")
        self.assertEqual(request.params["tag_prefix"], "sdk-v")
        self.assertEqual(request.params.get("tag_suffix", ""), "")
        self.assertEqual(required_permissions_for_request(request), {
            "actions": "write", "contents": "write",
        })


class ReleaseWorkflowArtifactContractTests(unittest.TestCase):
    def test_product_release_workflow_uploads_exact_gh008_manifest_artifact(self):
        workflow_path = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "gateway-product-release.yml"
        )
        workflow = workflow_path.read_text(encoding="utf-8")
        self.assertIn(
            "uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
            workflow,
        )
        self.assertIn("name: Gateway release provenance manifest", workflow)
        self.assertIn("path: ${{ runner.temp }}/gateway-release-manifest.json", workflow)
        self.assertIn("if-no-files-found: error", workflow)
        self.assertLess(
            workflow.index("Build release provenance manifest"),
            workflow.index("Upload release provenance artifact"),
        )
        self.assertLess(
            workflow.index("Upload release provenance artifact"),
            workflow.index("Create or verify GitHub Release"),
        )


    def test_previous_release_lookup_uses_authenticated_api_read(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github" / "workflows" / "gateway-product-release.yml").read_text(encoding="utf-8")
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", workflow)
        self.assertIn('Authorization: Bearer $GITHUB_TOKEN', workflow)
        self.assertIn('/releases?per_page=100', workflow)
        self.assertNotIn(
            "curl -fsSL -H 'Accept: application/vnd.github+json' \"https://api.github.com/repos/$GITHUB_REPOSITORY/releases",
            workflow,
        )

    def test_product_release_workflow_installs_pinned_test_dependency_before_full_suite(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github" / "workflows" / "gateway-product-release.yml").read_text(encoding="utf-8")
        requirements = (root / "requirements-target-execution.txt").read_text(encoding="utf-8")
        self.assertIn("jsonschema==4.23.0", requirements)
        self.assertIn(
            "python -m pip install --disable-pip-version-check -r requirements-target-execution.txt",
            workflow,
        )
        self.assertLess(
            workflow.index("Install pinned target-execution schema dependency"),
            workflow.index("Run complete test suite on the tagged commit"),
        )
