from __future__ import annotations

import json
import unittest

from gateway.api_contract import CAPABILITY_TRANSPORTS, MARKER, OPERATIONS, parse_request
from gateway.api_executor import GitHubClient, TaskError, _run_name_contains_request_input, _validate_ruleset_strength

REPOSITORY = "example-org/example-repo"
SHA = "a" * 40

def body(operation: str, params: dict, *, repository: str = REPOSITORY, request_id: str = "gateway-20261207-0001") -> str:
    payload = {
        "schema_version": 1,
        "request_id": request_id,
        "operation": operation,
        "target": {"repository": repository},
        "params": params,
    }
    return MARKER + "\n" + json.dumps(payload)

class GatewayRequestContractTests(unittest.TestCase):
    def test_all_eighteen_capabilities_have_registered_operations(self):
        self.assertEqual(set(CAPABILITY_TRANSPORTS), {f"GH-{i:03d}" for i in range(1, 19)})
        for capability_id, operations in CAPABILITY_TRANSPORTS.items():
            self.assertTrue(operations, capability_id)
            self.assertTrue(all(operation in OPERATIONS for operation in operations), capability_id)

    def test_workflow_dispatch_requires_exact_correlation_input(self):
        parsed = parse_request(body("workflow.dispatch", {
            "workflow": "ci.yml",
            "ref": "main",
            "inputs": {"mode": "verify"},
            "request_id_input": "gateway_request_id",
        }))
        self.assertEqual(parsed.permissions, {"actions": "write", "contents": "read"})
        self.assertTrue(parsed.spec.high_risk is False)
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {}
            }))

    def test_workflow_dispatch_rejects_urls_and_credential_inputs(self):
        valid = {"ref": "main", "inputs": {}, "request_id_input": "gateway_request_id"}
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", {**valid, "workflow": "https://evil.invalid/ci.yml"}))
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {"deploy_token": "do-not-send"},
                "request_id_input": "gateway_request_id",
            }))

    def test_request_rejects_unknown_fields_duplicate_keys_and_arbitrary_transport(self):
        payload = {
            "schema_version": 1, "request_id": "gateway-20261207-0001",
            "operation": "rest.labels.list", "target": {"repository": REPOSITORY},
            "params": {"method": "DELETE", "url": "https://evil.invalid"},
        }
        with self.assertRaises(TaskError):
            parse_request(MARKER + "\n" + json.dumps(payload))
        duplicate = MARKER + '\n{"schema_version":1,"schema_version":1,"request_id":"gateway-20261207-0001","operation":"rest.labels.list","target":{"repository":"example-org/example-repo"},"params":{}}'
        with self.assertRaises(TaskError):
            parse_request(duplicate)

    def test_ref_delete_requires_exact_sha_and_branch_ref(self):
        with self.assertRaises(TaskError):
            parse_request(body("rest.refs.delete", {"ref": "heads/main", "expected_sha": "short"}))
        with self.assertRaises(TaskError):
            parse_request(body("rest.refs.delete", {"ref": "tags/v1.0", "expected_sha": SHA}))
        parsed = parse_request(body("rest.refs.delete", {"ref": "heads/fix/old", "expected_sha": SHA}))
        self.assertEqual(parsed.permissions, {"contents": "write", "administration": "read"})
        self.assertTrue(parsed.spec.high_risk)

    def test_secret_value_write_is_not_registered_on_persistent_issue_transport(self):
        self.assertNotIn("rest.actions.secrets.put", OPERATIONS)
        self.assertIn("rest.actions.secrets.delete", OPERATIONS)
        self.assertIn("rest.actions.secrets.list", OPERATIONS)

    def test_graphql_projects_must_match_repository_organization(self):
        with self.assertRaises(TaskError):
            parse_request(body("graphql.projects.list", {"organization": "other-org"}))
        parsed = parse_request(body("graphql.projects.list", {"organization": "example-org", "first": 20}))
        self.assertEqual(parsed.permissions, {"organization_projects": "read"})

    def test_permission_selection_is_minimal_per_operation(self):
        self.assertEqual(parse_request(body("rest.labels.list", {})).permissions, {"issues": "read"})
        self.assertEqual(parse_request(body("rest.labels.create", {"name":"bug","color":"ff0000"})).permissions, {"issues":"write"})
        self.assertEqual(parse_request(body("rest.check_runs.list", {"sha":SHA})).permissions, {"checks":"read"})
        self.assertEqual(parse_request(body("rest.environments.list", {})).permissions, {"environments":"read"})

class GatewayTransportSafetyTests(unittest.TestCase):
    def test_client_rejects_untrusted_hosts_and_path_traversal(self):
        client = GitHubClient("test-token")
        with self.assertRaises(TaskError):
            client.request("GET", "/repos/a/b", host="https://evil.invalid")
        with self.assertRaises(TaskError):
            client.request("GET", "/repos/a/../b")

    def test_workflow_run_name_correlation_requires_the_exact_input(self):
        yaml_text = "run-name: maintenance / ${{ inputs.gateway_request_id }}\\non:\\n  workflow_dispatch:\\n"
        self.assertTrue(_run_name_contains_request_input(yaml_text, "gateway_request_id"))
        self.assertFalse(_run_name_contains_request_input(yaml_text, "other_request_id"))
        self.assertFalse(_run_name_contains_request_input("on:\\n  workflow_dispatch:\\n", "gateway_request_id"))
    def test_ruleset_update_cannot_weaken_existing_rules(self):
        before = {
            "enforcement": "active", "target": "branch", "source": "refs/heads/main",
            "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
            "bypass_actors": [],
            "rules": [{"type": "required_signatures"}],
        }
        after = {**before, "rules": before["rules"] + [{"type": "required_linear_history"}]}
        _validate_ruleset_strength(before, after)
        weakened = {**before, "rules": []}
        with self.assertRaises(TaskError):
            _validate_ruleset_strength(before, weakened)
        with self.assertRaises(TaskError):
            _validate_ruleset_strength(before, {**before, "enforcement": "evaluate"})
        with self.assertRaises(TaskError):
            _validate_ruleset_strength(None, {"enforcement":"active","bypass_actors":[{"actor_id":1}]})

if __name__ == "__main__":
    unittest.main()
