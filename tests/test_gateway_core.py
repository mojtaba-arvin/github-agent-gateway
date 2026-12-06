from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gateway.task import Task, TaskError, validate_policy

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
GATEWAY_SHA = "b" * 40

def body(task_type="test", ref=SHA, request_id="task-00000001", extra=""):
    payload = {
        "schema_version": 1,
        "request_id": request_id,
        "task_type": task_type,
        "ref": ref,
    }
    return "agent-task:v1\n" + json.dumps(payload) + extra

def policy(**changes):
    value = {
        "schema_version": 1,
        "gateway_ref": GATEWAY_SHA,
        "trusted_actor_ids": [12345678],
        "enabled_task_types": ["test", "build", "inspect", "cleanup-branches"],
    }
    value.update(changes)
    return value

class TaskParsingTests(unittest.TestCase):
    def test_valid_task(self):
        task = Task.parse(body())
        self.assertEqual(task.request_id, "task-00000001")
        self.assertEqual(task.task_type, "test")
        cleanup = Task.parse(body(task_type="cleanup-branches"))
        self.assertEqual(cleanup.task_type, "cleanup-branches")
        self.assertEqual(task.ref, SHA)

    def test_rejects_missing_marker_and_non_json(self):
        for value in ("{}", "agent-task:v2\n{}", "agent-task:v1\nnot-json"):
            with self.subTest(value=value), self.assertRaises(TaskError):
                Task.parse(value)

    def test_rejects_unknown_or_missing_fields(self):
        payload = json.loads(body().split("\n", 1)[1])
        payload["shell"] = "echo unsafe"
        with self.assertRaises(TaskError):
            Task.parse("agent-task:v1\n" + json.dumps(payload))
        del payload["shell"]
        del payload["ref"]
        with self.assertRaises(TaskError):
            Task.parse("agent-task:v1\n" + json.dumps(payload))

    def test_rejects_duplicate_json_fields(self):
        value = '{"schema_version":1,"request_id":"task-00000001","task_type":"test","ref":"' + SHA + '","task_type":"build"}'
        with self.assertRaises(TaskError):
            Task.parse("agent-task:v1\n" + value)

    def test_rejects_non_allowlisted_task_type_and_non_immutable_ref(self):
        for task_type, ref in (("deploy", SHA), ("test", "main"), ("test", "A" * 40), ("test", SHA[:39])):
            with self.subTest(task_type=task_type, ref=ref), self.assertRaises(TaskError):
                Task.parse(body(task_type=task_type, ref=ref))

    def test_rejects_oversized_body_and_invalid_request_id(self):
        with self.assertRaises(TaskError):
            Task.parse(body() + (" " * 9000))
        with self.assertRaises(TaskError):
            Task.parse(body(request_id="short"))

class PolicyTests(unittest.TestCase):
    def test_authorizes_numeric_event_actor_and_enabled_task_type(self):
        task = Task.parse(body())
        self.assertEqual(validate_policy(policy(), actor_id=12345678, task=task), GATEWAY_SHA)

    def test_rejects_untrusted_or_non_numeric_actor_ids(self):
        task = Task.parse(body())
        for actor_ids, actor in (([123], 12345678), ([True], 1), ([], 12345678), ([12345678, 12345678], 12345678)):
            with self.subTest(actor_ids=actor_ids), self.assertRaises(TaskError):
                validate_policy(policy(trusted_actor_ids=actor_ids), actor_id=actor, task=task)

    def test_rejects_disabled_task_type_and_invalid_gateway_ref(self):
        task = Task.parse(body(task_type="build"))
        with self.assertRaises(TaskError):
            validate_policy(policy(enabled_task_types=["test"]), actor_id=12345678, task=task)
        with self.assertRaises(TaskError):
            validate_policy(policy(gateway_ref="main"), actor_id=12345678, task=task)

    def test_rejects_unknown_policy_fields(self):
        task = Task.parse(body())
        value = policy()
        value["allowed_repositories"] = ["owner/repo"]
        with self.assertRaises(TaskError):
            validate_policy(value, actor_id=12345678, task=task)

class CliTests(unittest.TestCase):
    def test_cli_validates_and_emits_only_safe_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            policy_path = Path(directory) / "policy.json"
            policy_path.write_text(json.dumps(policy()), encoding="utf-8")
            env = dict(os.environ)
            env.update({
                "GATEWAY_TASK_BODY_JSON": json.dumps(body()),
                "GATEWAY_ACTOR_ID": "12345678",
                "GATEWAY_POLICY_PATH": str(policy_path),
            })
            result = subprocess.run(
                [sys.executable, "-m", "gateway.cli"],
                cwd=ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(output["task_type"], "test")
            self.assertEqual(output["ref"], SHA)
            self.assertEqual(output["gateway_ref"], GATEWAY_SHA)

    def test_cli_fails_closed_for_unauthorized_actor(self):
        with tempfile.TemporaryDirectory() as directory:
            policy_path = Path(directory) / "policy.json"
            policy_path.write_text(json.dumps(policy()), encoding="utf-8")
            env = dict(os.environ)
            env.update({
                "GATEWAY_TASK_BODY_JSON": json.dumps(body()),
                "GATEWAY_ACTOR_ID": "42",
                "GATEWAY_POLICY_PATH": str(policy_path),
            })
            result = subprocess.run(
                [sys.executable, "-m", "gateway.cli"],
                cwd=ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("not authorized", result.stderr)

if __name__ == "__main__":
    unittest.main()
