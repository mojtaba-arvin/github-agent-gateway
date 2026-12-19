from __future__ import annotations

import base64
import json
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
            "actions": "write", "administration": "write", "contents": "write",
        })
        self.assertTrue(should_claim_idempotency({"operation": request.operation, "params": request.params}))

    def test_derives_idempotency_key_when_caller_omits_it(self):
        request = make_request()
        payload = {"schema_version": 1, "request_id": "release-workflow-test-0003",
                   "operation": "rest.releases.publish_from_workflow",
                   "target": {"repository": REPO},
                   "params": {key: value for key, value in request.params.items() if key != "idempotency_key"}}
        parsed = parse_request(MARKER + "\\n" + json.dumps(payload))
        self.assertEqual(parsed.params["idempotency_key"], release_workflow_idempotency_key(REPO, parsed.params))

    def test_rejects_untrusted_workflow_path(self):
        with self.assertRaisesRegex(TaskError, "exact workflow file"):
            make_request(workflow_path="../release.yml")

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
    def __init__(self, conflicting_tag=False):
        self.tag_exists = False
        self.conflicting_tag = conflicting_tag
        self.calls = []

    def get(self, path):
        if path == "/repos/" + REPO:
            return {"full_name": REPO, "id": 42}
        if path.endswith("/git/ref/tags/v1.2.3"):
            if not self.tag_exists:
                raise GitHubAPIError(404, "not found")
            return {"object": {"sha": TAG_OBJECT, "type": "tag"}}
        if path.endswith("/git/tags/" + TAG_OBJECT):
            return {"object": {"sha": ("c" * 40) if self.conflicting_tag else SHA, "type": "commit"}}
        if path.endswith("/contents/VERSION?ref=" + SHA):
            return {"encoding": "base64", "content": base64.b64encode(b"1.2.3").decode()}
        if path.endswith("/contents/CHANGELOG.md?ref=" + SHA):
            return {"encoding": "base64", "content": base64.b64encode(BODY.encode()).decode()}
        raise AssertionError("unexpected GET " + path)

    def paginate(self, path):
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


class ReleaseWorkflowExecutionTests(unittest.TestCase):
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

    def test_existing_tag_on_different_commit_fails_before_build(self):
        request = make_request()
        client = ReleaseWorkflowClient(conflicting_tag=True)
        client.tag_exists = True
        with patch("gateway.api_executor._release_workflow_artifact_inventory") as inventory:
            with self.assertRaisesRegex(TaskError, "different source commit"):
                execute(request, "token", client=client)
        inventory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
