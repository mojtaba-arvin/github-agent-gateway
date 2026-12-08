from __future__ import annotations

import json
import unittest
from pathlib import Path

from examples.consumer_policy import validate_consumer_request
from gateway.task import TaskError

POLICY = json.loads((Path(__file__).parents[1] / "examples" / "consumer-policy.json").read_text(encoding="utf-8"))
QUERY = POLICY["graphql_documents"][0]


def payload(operation: str, params: dict, repository: str = "example-org/example-repo") -> str:
    return json.dumps({
        "schema_version": 1,
        "request_id": "consumer-policy-test-0001",
        "operation": operation,
        "target": {"repository": repository},
        "params": params,
    })


class ConsumerPolicyExampleTests(unittest.TestCase):
    def test_local_policy_accepts_explicitly_allowed_rest_route(self):
        validate_consumer_request(payload("rest.request", {"method": "GET", "path": "/issues"}), POLICY)

    def test_local_policy_rejects_unlisted_rest_route(self):
        with self.assertRaisesRegex(TaskError, "REST route"):
            validate_consumer_request(payload("rest.request", {"method": "POST", "path": "/issues", "body": {"title": "x"}}), POLICY)

    def test_local_policy_rejects_other_repository(self):
        with self.assertRaisesRegex(TaskError, "target"):
            validate_consumer_request(payload("rest.request", {"method": "GET", "path": "/issues"},
                repository="other-org/other-repo"), POLICY)

    def test_local_policy_accepts_exact_approved_graphql_document(self):
        validate_consumer_request(payload("graphql.request", {
            "query": QUERY,
            "variables": {"owner": "example-org", "name": "example-repo"},
            "permissions": {"issues": "read"},
        }), POLICY)

    def test_local_policy_rejects_unapproved_graphql_document(self):
        changed = QUERY.replace("first: 20", "first: 21")
        with self.assertRaisesRegex(TaskError, "GraphQL document"):
            validate_consumer_request(payload("graphql.request", {
                "query": changed,
                "variables": {"owner": "example-org", "name": "example-repo"},
                "permissions": {"issues": "read"},
            }), POLICY)


if __name__ == "__main__":
    unittest.main()
