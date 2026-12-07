from __future__ import annotations

import json
import unittest

from gateway.repository_ops import (
    DISPATCH_MARKER, DELETE_MARKER, LABEL_CREATE_MARKER, parse_workflow_dispatch_request,
    parse_branch_delete_request, parse_label_create_request, operation_preview_digest,
)
from gateway.task import TaskError

SHA = "0123456789abcdef0123456789abcdef01234567"
POLICY = {
    "schema_version": 1,
    "workflows": {
        ".github/workflows/maintenance.yml": {
            "ref": "default_branch",
            "request_id_input": "gateway_request_id",
            "inputs": {
                "mode": {"required": True, "pattern": "^(check|repair)$", "max_length": 16},
                "ticket": {"required": False, "pattern": "^[A-Z]+-[0-9]+$", "max_length": 32},
                "gateway_request_id": {"required": True, "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$", "max_length": 128},
            },
        }
    },
}


def marked(marker: str, payload: dict) -> str:
    return marker + "\n" + json.dumps(payload)


class WorkflowDispatchRequestTests(unittest.TestCase):
    def body(self, **overrides):
        payload = {"schema_version": 1, "request_id": "dispatch-20261206-01",
                   "workflow": ".github/workflows/maintenance.yml", "inputs": {"mode": "check"}}
        payload.update(overrides)
        return marked(DISPATCH_MARKER, payload)

    def test_accepts_only_allowlisted_workflow_and_typed_inputs(self):
        request = parse_workflow_dispatch_request(self.body(), POLICY)
        self.assertEqual(request.workflow, ".github/workflows/maintenance.yml")
        self.assertEqual(request.inputs, {"mode": "check", "gateway_request_id": "dispatch-20261206-01"})

    def test_rejects_unknown_workflow_and_arbitrary_ref(self):
        for workflow in [".github/workflows/other.yml", "https://evil.invalid/workflow"]:
            with self.subTest(workflow=workflow), self.assertRaises(TaskError):
                parse_workflow_dispatch_request(self.body(workflow=workflow), POLICY)

    def test_rejects_policy_without_executor_correlation_input(self):
        policy = {"workflows": {".github/workflows/maintenance.yml": {"ref": "default_branch", "inputs": {"mode": {"required": True}}}}}
        with self.assertRaises(TaskError):
            parse_workflow_dispatch_request(self.body(), policy)

    def test_rejects_unknown_or_invalid_inputs(self):
        cases = [
            {"mode": "check", "shell": "echo pwned"},
            {"mode": "delete"},
            {"mode": 1},
            {},
        ]
        for inputs in cases:
            with self.subTest(inputs=inputs), self.assertRaises(TaskError):
                parse_workflow_dispatch_request(self.body(inputs=inputs), POLICY)

    def test_rejects_duplicate_and_unknown_json_fields(self):
        duplicate = DISPATCH_MARKER + '\n{"schema_version":1,"request_id":"dispatch-20261206-01","workflow":".github/workflows/maintenance.yml","inputs":{"mode":"check"},"inputs":{}}'
        with self.assertRaises(TaskError):
            parse_workflow_dispatch_request(duplicate, POLICY)
        with self.assertRaises(TaskError):
            parse_workflow_dispatch_request(self.body(extra="no"), POLICY)


class BranchDeleteRequestTests(unittest.TestCase):
    def test_accepts_exact_branch_and_sha(self):
        body = marked(DELETE_MARKER, {"schema_version": 1, "request_id": "delete-20261206-01",
                                     "branch": "fix/old-work", "expected_sha": SHA})
        request = parse_branch_delete_request(body)
        self.assertEqual(request.branch, "fix/old-work")
        self.assertEqual(request.expected_sha, SHA)

    def test_rejects_invalid_refs_and_sha(self):
        for branch in ["../main", "refs/heads/main", "foo//bar", "/leading"]:
            body = marked(DELETE_MARKER, {"schema_version": 1, "request_id": "delete-20261206-01",
                                         "branch": branch, "expected_sha": SHA})
            with self.subTest(branch=branch), self.assertRaises(TaskError):
                parse_branch_delete_request(body)
        body = marked(DELETE_MARKER, {"schema_version": 1, "request_id": "delete-20261206-01",
                                     "branch": "fix/old-work", "expected_sha": "not-a-sha"})
        with self.assertRaises(TaskError):
            parse_branch_delete_request(body)

    def test_rejects_unknown_fields(self):
        body = marked(DELETE_MARKER, {"schema_version": 1, "request_id": "delete-20261206-01",
                                     "branch": "fix/old-work", "expected_sha": SHA, "force": True})
        with self.assertRaises(TaskError):
            parse_branch_delete_request(body)



class LabelCreateRequestTests(unittest.TestCase):
    def body(self, **overrides):
        payload = {"schema_version": 1, "request_id": "label-20261207-01",
                   "name": "evidence-required", "color": "b60205",
                   "description": "Requires verifiable acceptance evidence"}
        payload.update(overrides)
        return marked(LABEL_CREATE_MARKER, payload)

    def test_accepts_and_normalizes_color(self):
        request = parse_label_create_request(self.body())
        self.assertEqual(request.name, "evidence-required")
        self.assertEqual(request.color, "B60205")
        self.assertEqual(request.description, "Requires verifiable acceptance evidence")

    def test_rejects_unknown_missing_and_duplicate_fields(self):
        with self.assertRaises(TaskError):
            parse_label_create_request(self.body(extra="no"))
        with self.assertRaises(TaskError):
            parse_label_create_request(self.body(description=None))
        duplicate = LABEL_CREATE_MARKER + '\n{"schema_version":1,"request_id":"label-20261207-01","name":"x","color":"FFFFFF","description":"","name":"y"}'
        with self.assertRaises(TaskError):
            parse_label_create_request(duplicate)

    def test_rejects_invalid_name_color_description_and_schema(self):
        cases = [
            {"name": ""}, {"name": " padded "}, {"name": "x" * 51},
            {"name": "bad\nname"}, {"color": "#B60205"}, {"color": "FFFFF"},
            {"color": "GGGGGG"}, {"description": "x" * 101},
            {"description": "bad\ndescription"}, {"schema_version": True},
            {"request_id": "bad id"},
        ]
        for override in cases:
            with self.subTest(override=override), self.assertRaises(TaskError):
                parse_label_create_request(self.body(**override))


class OperationDigestTests(unittest.TestCase):
    def test_digest_binds_policy_event_actor_and_before_state(self):
        kwargs = dict(repository="owner/repo", default_branch="main", default_branch_head=SHA,
                      operation="label.create", request_id="label-20261207-01",
                      event_id="12345678", actor_id=6056661, policy_sha=SHA,
                      operation_data={"name": "evidence-required", "color": "B60205", "description": "Requires evidence"},
                      before_state={"exists": False, "label": None})
        digest = operation_preview_digest(**kwargs)["digest"]
        self.assertNotEqual(digest, operation_preview_digest(**{**kwargs, "actor_id": 6056662})["digest"])
        self.assertNotEqual(digest, operation_preview_digest(**{**kwargs, "event_id": "87654321"})["digest"])
        self.assertNotEqual(digest, operation_preview_digest(**{**kwargs, "before_state": {"protected": True}})["digest"])


if __name__ == "__main__":
    unittest.main()
