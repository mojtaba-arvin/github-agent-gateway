from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gateway import projects_v2_executor as executor


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class ProjectsV2ExecutorTests(unittest.TestCase):
    def write_request(self, payload):
        handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False)
        try:
            json.dump(payload, handle)
            handle.close()
            self.addCleanup(Path(handle.name).unlink, missing_ok=True)
            return handle.name
        except Exception:
            handle.close()
            raise

    def valid_payload(self):
        return {
            "target_repository": executor.TARGET_REPOSITORY,
            "request_id": "project-20261207-bootstrap-01",
            "title": "Repository Engineering Lifecycle Manager",
            "description": "Plan and deliver the repository engineering lifecycle roadmap.",
            "issue_numbers": [19, 20, 21, 22, 23, 24, 25, 26, 27],
        }

    def test_request_is_strictly_bound_to_bootstrap_and_issue_allowlist(self):
        payload = self.valid_payload()
        path = self.write_request(payload)
        self.assertEqual(executor.load_request(path)["issue_numbers"], list(range(19, 28)))
        payload["target_repository"] = "attacker/other"
        path = self.write_request(payload)
        with self.assertRaisesRegex(SystemExit, "not allowlisted"):
            executor.load_request(path)

    def test_request_rejects_duplicate_and_invalid_issue_numbers(self):
        payload = self.valid_payload()
        payload["issue_numbers"] = [19, 19]
        with self.assertRaisesRegex(SystemExit, "unique positive"):
            executor.load_request(self.write_request(payload))
        payload["issue_numbers"] = [True]
        with self.assertRaisesRegex(SystemExit, "unique positive"):
            executor.load_request(self.write_request(payload))

    def test_request_rejects_unknown_fields(self):
        payload = self.valid_payload()
        payload["graphql"] = "mutation { deleteProjectV2Item }"
        with self.assertRaisesRegex(SystemExit, "exactly"):
            executor.load_request(self.write_request(payload))

    def test_executor_requires_separate_project_credential(self):
        with self.assertRaisesRegex(SystemExit, "Project-scoped credential is missing"):
            executor.run(self.valid_payload(), "app-installation-token", "")

    def test_graphql_errors_fail_closed_with_authorization_diagnostic(self):
        with patch.object(executor, "request_json", return_value={"errors": [{"message": "Resource not accessible"}]}):
            with self.assertRaisesRegex(SystemExit, "authorization/operation failed"):
                executor.graphql("token", "query { viewer { login } }")

    def test_project_provisioner_mutation_and_graphql_readback_share_evidence(self):
        executor.MUTATION_EVIDENCE.clear()
        responses = [
            FakeResponse({"data": {"createProjectV2": {"projectV2": {"id": "P1"}}}}),
            FakeResponse({"data": {"node": {"id": "P1"}}}),
        ]
        with patch("gateway.projects_v2_executor.urllib.request.urlopen", side_effect=responses):
            executor.request_json(
                "https://api.github.com/graphql", "token", method="POST",
                payload={"query": "mutation($owner:ID!){createProjectV2(input:{ownerId:$owner,title:\"P\"}){projectV2{id}}}", "variables": {"owner": "U1"}},
            )
            executor.request_json(
                "https://api.github.com/graphql", "token", method="POST",
                payload={"query": "query($id:ID!){node(id:$id){id}}", "variables": {"id": "P1"}},
            )
        self.assertEqual(len(executor.MUTATION_EVIDENCE), 1)
        evidence = executor.MUTATION_EVIDENCE[0]
        self.assertEqual(evidence["client"], "projects_v2_provisioner")
        self.assertEqual(evidence["outcome"], "accepted")
        self.assertEqual(evidence["readbacks"][0]["observation"], "found")

    def test_project_provisioner_graphql_errors_mark_mutation_unconfirmed(self):
        executor.MUTATION_EVIDENCE.clear()
        response = FakeResponse({"errors": [{"message": "partial failure", "extensions": {"code": "FORBIDDEN"}}]})
        with patch("gateway.projects_v2_executor.urllib.request.urlopen", return_value=response):
            with self.assertRaisesRegex(SystemExit, "authorization/operation failed"):
                executor.graphql(
                    "token", "mutation($id:ID!){updateProjectV2(input:{projectId:$id,title:\"X\"}){projectV2{id}}}",
                    id="P1",
                )
        self.assertEqual(len(executor.MUTATION_EVIDENCE), 1)
        evidence = executor.MUTATION_EVIDENCE[0]
        self.assertEqual(evidence["outcome"], "unconfirmed_graphql_errors")
        self.assertEqual(evidence["error_codes"], ["FORBIDDEN"])

    def test_full_executor_creates_project_items_fields_and_reads_back(self):
        payload = self.valid_payload()
        issue_counter = iter(range(100, 109))
        calls = []
        state_reads = 0

        def fake_request(url, token, method="GET", payload=None):
            self.assertEqual(token, "short-lived-installation-token")
            calls.append((url, method, payload))
            if "/issues/" in url:
                n = int(url.rsplit("/", 1)[1])
                return {"number": n, "node_id": f"ISSUE_NODE_{n}", "state": "open"}
            return {}

        def fake_graphql(token, query, **variables):
            nonlocal state_reads
            self.assertEqual(token, "project-only-token")
            calls.append(("graphql", query, variables))
            if "user(login" in query:
                return {"user": {"id": "USER_NODE", "projectsV2": {"nodes": []}}}
            if "createProjectV2(input" in query:
                return {"createProjectV2": {"projectV2": {"id": "PROJECT_NODE", "url": "https://github.com/users/mojtaba-arvin/projects/9"}}}
            if "items(first:100)" in query and "fields(first:100)" in query:
                state_reads += 1
                if state_reads == 1:
                    # Non-single-select ProjectV2 union members have no selected name.
                    return {"node": {"items": {"nodes": []}, "fields": {"nodes": [{}, {"name": "Status", "options": []}]}}}
                return {"node": {
                    "items": {"nodes": [{"content": {"number": n}} for n in range(19, 28)]},
                    "fields": {"nodes": [
                        {"name": "Priority", "options": [{"name": x} for x in ["P0", "P1", "P2", "P3"]]},
                        {"name": "Workstream", "options": [{"name": x} for x in ["Program", "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8"]]},
                        {}, {"name": "Status", "options": []},
                    ]},
                    "id": "PROJECT_NODE", "number": 9, "title": payload["title"],
                    "url": "https://github.com/users/mojtaba-arvin/projects/9",
                }}
            return {}

        with patch.object(executor, "request_json", side_effect=fake_request), patch.object(executor, "graphql", side_effect=fake_graphql):
            result = executor.run(payload, "short-lived-installation-token", "project-only-token")
        self.assertEqual(result["issues"], list(range(19, 28)))
        self.assertEqual(result["url"], "https://github.com/users/mojtaba-arvin/projects/9")
        self.assertTrue(any("createProjectV2(input" in c[1] for c in calls if c[0] == "graphql"))
        self.assertTrue(any("addProjectV2ItemById" in c[1] for c in calls if c[0] == "graphql"))
        self.assertTrue(any("createProjectV2Field" in c[1] for c in calls if c[0] == "graphql"))
        field_mutations = [call[1] for call in calls if call[0] == "graphql" and "createProjectV2Field(input" in call[1]]
        self.assertEqual(len(field_mutations), 2)
        for mutation in field_mutations:
            self.assertIn("projectV2Field{... on ProjectV2SingleSelectField{id name options{name}}}", mutation)
        field_queries = [call[1] for call in calls if call[0] == "graphql" and "fields(first:100)" in call[1]]
        self.assertEqual(len(field_queries), 2)
        for query in field_queries:
            self.assertIn("... on ProjectV2Field{name}", query)
            self.assertIn("... on ProjectV2IterationField{name}", query)
            self.assertIn("... on ProjectV2MultiSelectField{name}", query)
            self.assertIn("... on ProjectV2SingleSelectField{name options{name}}", query)


if __name__ == "__main__":
    unittest.main()
