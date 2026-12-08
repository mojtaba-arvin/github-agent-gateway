from __future__ import annotations

import json
import unittest
from pathlib import Path

from gateway.projects_v2 import PROJECT_V2_MARKER, parse_project_v2_request, project_preview_digest
from gateway.task import TaskError

SHA = "0123456789abcdef0123456789abcdef01234567"


def body(payload):
    return PROJECT_V2_MARKER + "\n" + json.dumps(payload)


class ProjectV2RequestTests(unittest.TestCase):
    def payload(self, **overrides):
        value = {
            "schema_version": 1,
            "request_id": "project-20261207-001",
            "operation": "project.create_and_populate",
            "title": "Repository Engineering Lifecycle Manager",
            "description": "Manage the lifecycle.",
            "issue_numbers": [19, 20, 21],
        }
        value.update(overrides)
        return value

    def test_accepts_valid_request(self):
        request = parse_project_v2_request(body(self.payload()))
        self.assertEqual(request.title, "Repository Engineering Lifecycle Manager")
        self.assertEqual(request.issue_numbers, (19, 20, 21))

    def test_rejects_unknown_fields_and_operations(self):
        for payload in (self.payload(extra="no"), self.payload(operation="graphql.execute")):
            with self.subTest(payload=payload), self.assertRaises(TaskError):
                parse_project_v2_request(body(payload))

    def test_rejects_duplicate_json_keys(self):
        duplicate = PROJECT_V2_MARKER + '\n{"schema_version":1,"request_id":"project-20261207-001","operation":"project.create_and_populate","title":"A","description":"","issue_numbers":[1],"issue_numbers":[2]}'
        with self.assertRaises(TaskError):
            parse_project_v2_request(duplicate)

    def test_rejects_invalid_issue_lists(self):
        for numbers in ([], [0], [-1], [1, 1], ["1"], list(range(1, 52)), [True]):
            with self.subTest(numbers=numbers), self.assertRaises(TaskError):
                parse_project_v2_request(body(self.payload(issue_numbers=numbers)))

    def test_rejects_invalid_title_description_and_schema(self):
        cases = (
            {"title": ""}, {"title": " padded "}, {"title": "x" * 101},
            {"title": "bad\nname"}, {"description": "x" * 5001},
            {"schema_version": True}, {"request_id": "bad id"},
        )
        for override in cases:
            with self.subTest(override=override), self.assertRaises(TaskError):
                parse_project_v2_request(body(self.payload(**override)))

    def test_rejects_oversized_payload(self):
        with self.assertRaises(TaskError):
            parse_project_v2_request(PROJECT_V2_MARKER + "\n" + " " * 9000)


class ProjectV2DigestTests(unittest.TestCase):
    def request(self):
        return parse_project_v2_request(body({
            "schema_version": 1, "request_id": "project-20261207-001",
            "operation": "project.create_and_populate", "title": "Roadmap",
            "description": "Plan", "issue_numbers": [19, 20],
        }))

    def kwargs(self):
        return dict(repository="mojtaba-arvin/github-repository-bootstrap", default_branch="main",
                    default_branch_head=SHA, request=self.request(), event_id="123456789",
                    actor_id=6056661, policy_sha=SHA,
                    issue_nodes=[{"number": 19, "node_id": "I_19", "title": "Tracker"},
                                 {"number": 20, "node_id": "I_20", "title": "Architecture"}])

    def test_digest_is_deterministic_and_binds_identity_and_issue_nodes(self):
        kwargs = self.kwargs()
        digest = project_preview_digest(**kwargs)["digest"]
        self.assertEqual(digest, project_preview_digest(**kwargs)["digest"])
        self.assertNotEqual(digest, project_preview_digest(**{**kwargs, "actor_id": 6056662})["digest"])
        self.assertNotEqual(digest, project_preview_digest(**{**kwargs, "event_id": "987654321"})["digest"])
        changed = [dict(kwargs["issue_nodes"][0]), dict(kwargs["issue_nodes"][1])]
        changed[1]["node_id"] = "I_OTHER"
        self.assertNotEqual(digest, project_preview_digest(**{**kwargs, "issue_nodes": changed})["digest"])

    def test_digest_rejects_missing_or_extra_issue_nodes(self):
        kwargs = self.kwargs()
        with self.assertRaises(TaskError):
            project_preview_digest(**{**kwargs, "issue_nodes": kwargs["issue_nodes"][:1]})
        with self.assertRaises(TaskError):
            project_preview_digest(**{**kwargs, "issue_nodes": kwargs["issue_nodes"] + [{"number": 21, "node_id": "I_21"}]})



class ProjectV2SchemaTests(unittest.TestCase):
    def test_request_and_policy_schemas_are_valid_json_contracts(self):
        root = Path(__file__).resolve().parents[1]
        request_schema = json.loads((root / "schemas/projects-v2-request-v1.schema.json").read_text())
        policy_schema = json.loads((root / "schemas/project-v2-policy-v1.schema.json").read_text())
        policy_example = json.loads((root / ".github/project-v2-policy.example.json").read_text())
        self.assertFalse(request_schema["additionalProperties"])
        self.assertEqual(request_schema["properties"]["operation"]["const"], "project.create_and_populate")
        self.assertEqual(request_schema["properties"]["issue_numbers"]["maxItems"], 50)
        self.assertFalse(policy_schema["additionalProperties"])
        self.assertEqual(policy_example["schema_version"], 1)
        self.assertFalse(policy_example["enabled"])



class ProjectV2UserGuideTests(unittest.TestCase):
    def test_public_docs_explain_exact_remote_trigger_and_current_allowlist(self):
        root = Path(__file__).resolve().parents[1]
        docs = (root / "docs/maintainers/projects-v2.md").read_text(encoding="utf-8")
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("gateway-project-v2-remote:v1", docs)
        self.assertIn("Gateway Issue #109", docs)
        self.assertIn("6056661", docs)
        self.assertIn("mojtaba-arvin/github-repository-bootstrap", docs)
        self.assertIn("not a public, arbitrary-repository provisioning API", docs)
        self.assertIn("github-admin", docs)
        self.assertIn("docs/maintainers/projects-v2.md#owner-quick-start-create-a-project-from-issues", readme)
        self.assertNotIn("agent-project-v2:v1", readme)


class ProjectV2LeastPrivilegeTests(unittest.TestCase):
    def test_project_creation_does_not_require_repository_contents_scope(self):
        root = Path(__file__).resolve().parents[1]
        template = (root / "templates/projects-v2.yml").read_text(encoding="utf-8")
        docs = (root / "docs/maintainers/projects-v2.md").read_text(encoding="utf-8")
        self.assertIn("createProjectV2(input:{ownerId:$ownerId,title:$title})", template)
        self.assertNotIn("repositoryId", template)
        self.assertNotIn("public_repo", template)
        self.assertNotIn("with only the `project` and `public_repo` scopes", docs)
        self.assertIn("personal-account-owned Project v2", docs)
        self.assertIn("only the `project` scope", docs)
        self.assertIn("GATEWAY_PROJECTS_TOKEN", docs)
        self.assertIn("Issues: read", docs)



class ProjectV2SourcePinTests(unittest.TestCase):
    def test_only_the_environment_value_contains_the_sha_placeholder(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / "templates/projects-v2.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow.count("REPLACE_WITH_MERGED_GATEWAY_COMMIT_SHA"), 1)
        self.assertIn("GATEWAY_SOURCE_SHA: REPLACE_WITH_MERGED_GATEWAY_COMMIT_SHA", workflow)
        self.assertEqual(workflow.count("GATEWAY_SOURCE_SHA must be a full lowercase 40-character commit SHA"), 2)
        self.assertEqual(workflow.count('[[ ! "${GATEWAY_SOURCE_SHA}" =~ ^[0-9a-f]{40}$ ]]'), 2)
        self.assertEqual(workflow.count('rev-parse HEAD)" = "$GATEWAY_SOURCE_SHA"'), 2)
        self.assertNotIn('!= "REPLACE_WITH_MERGED_GATEWAY_COMMIT_SHA"', workflow)


class ProjectV2WorkflowTriggerTests(unittest.TestCase):
    def test_preview_requires_exact_marker_and_excludes_pull_request_comments(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / "templates/projects-v2.yml").read_text(encoding="utf-8")
        self.assertIn("contains(github.event.issue.body, 'agent-project-v2:v1')", workflow)
        self.assertIn("github.event.issue.pull_request == null", workflow)
        self.assertIn("contains(github.event.comment.body, 'agent-project-v2:v1')", workflow)


if __name__ == "__main__":
    unittest.main()
