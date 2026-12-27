from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.run_gateway_batch_target import canonical_digest, execute_target_group


class Request:
    def __init__(self, request_id, repository, params=None):
        self.request_id = request_id
        self.repository = repository
        self.operation = "rest.repository.metadata.get"
        self.params = params or {}


class BatchItem:
    def __init__(self, request):
        self.request = request


class Batch:
    batch_id = "gateway-batch-20261227-abcd1234"
    manifest_digest = "sha256:" + "a" * 64

    def __init__(self, requests):
        self.subrequests = [BatchItem(item) for item in requests]


class BatchWorkerShardExecutionTests(unittest.TestCase):
    def make_state(self, requests, worker_id="worker-1", run_attempt=1):
        entries = []
        for request in requests:
            payload = {
                "schema_version": 1,
                "request_id": request.request_id,
                "operation": request.operation,
                "target": {"repository": request.repository},
                "params": request.params,
            }
            entries.append({
                "request_id": request.request_id,
                "request_digest": canonical_digest(payload),
                "repository": request.repository,
                "operation": request.operation,
                "status": "leased",
                "worker_id": worker_id,
                "dispatch_run_id": "12345",
                "dispatch_run_attempt": run_attempt,
            })
        return {"subrequests": entries}

    def test_executes_same_target_requests_sequentially_and_writes_one_target_artifact(self):
        requests = [
            Request("request-1", "octo/repo-a", {"fields": ["name"]}),
            Request("request-2", "octo/repo-a", {"fields": ["visibility"]}),
        ]
        batch = Batch(requests)
        state = self.make_state(requests)
        group = {
            "repository": "octo/repo-a",
            "owner": "octo",
            "repository_name": "repo-a",
            "worker_id": "worker-1",
            "target_index": 1,
            "request_ids": ["request-1", "request-2"],
        }

        def execute(command, **kwargs):
            body_file = Path(command[command.index("--body-file") + 1])
            output_file = Path(command[command.index("--output-file") + 1])
            body = body_file.read_text(encoding="utf-8").split("\\n", 1)[1]
            request_id = json.loads(body)["request_id"]
            output_file.write_text(json.dumps({"request_id": request_id, "status": "ok"}), encoding="utf-8")
            return SimpleNamespace(returncode=0)

        with patch("scripts.run_gateway_batch_target.subprocess.run", side_effect=execute) as run:
            with __import__("tempfile").TemporaryDirectory() as directory:
                output = Path(directory) / "target-results-1.json"
                summary = execute_target_group(
                    batch=batch,
                    state=state,
                    target_token="scoped-token",
                    issue_number=17702,
                    actor_id=1,
                    actor_login="trusted",
                    run_id=12345,
                    run_attempt=1,
                    group=group,
                    output_path=output,
                )
                artifact = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(run.call_count, 2)
        self.assertEqual(summary["subrequest_count"], 2)
        self.assertEqual(summary["unresolved_count"], 0)
        self.assertEqual([item["status"] for item in artifact["results"]], ["succeeded", "succeeded"])
        self.assertEqual([item["request_id"] for item in artifact["results"]], ["request-1", "request-2"])
        self.assertEqual(artifact["repository"], "octo/repo-a")

    def test_rejects_manifest_target_that_differs_from_leased_target(self):
        request = Request("request-1", "octo/repo-b")
        state = self.make_state([Request("request-1", "octo/repo-a")])
        group = {
            "repository": "octo/repo-a",
            "owner": "octo",
            "repository_name": "repo-a",
            "worker_id": "worker-1",
            "target_index": 1,
            "request_ids": ["request-1"],
        }
        with self.assertRaisesRegex(SystemExit, "exact worker identity"):
            execute_target_group(
                batch=Batch([request]),
                state=state,
                target_token="scoped-token",
                issue_number=17702,
                actor_id=1,
                actor_login="trusted",
                run_id=12345,
                run_attempt=1,
                group=group,
                output_path=Path("unused.json"),
            )

    def test_rejects_different_workflow_attempt(self):
        request = Request("request-1", "octo/repo-a")
        state = self.make_state([request], run_attempt=2)
        group = {
            "repository": "octo/repo-a",
            "owner": "octo",
            "repository_name": "repo-a",
            "worker_id": "worker-1",
            "target_index": 1,
            "request_ids": ["request-1"],
        }
        with self.assertRaisesRegex(SystemExit, "request set does not match"):
            execute_target_group(
                batch=Batch([request]),
                state=state,
                target_token="scoped-token",
                issue_number=17702,
                actor_id=1,
                actor_login="trusted",
                run_id=12345,
                run_attempt=1,
                group=group,
                output_path=Path("unused.json"),
            )


if __name__ == "__main__":
    unittest.main()
