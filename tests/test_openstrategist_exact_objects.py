from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.openstrategist_exact_objects import (
    _evidence,
    _labels,
    _linked_prs_from_timeline,
    _milestone,
    _safe_error,
    collect_exact_objects,
    parse_exact_ids,
    _exact_failure_details,
)


class ExactIdParsingTests(unittest.TestCase):
    def test_accepts_exact_positive_integer_arrays(self):
        self.assertEqual(parse_exact_ids("[69,70,171]", field="objects"), [69, 70, 171])
        self.assertEqual(parse_exact_ids("", field="objects"), [])

    def test_rejects_non_arrays_non_integer_values_and_duplicates(self):
        for raw in ('{"id":69}', '[69,"70"]', "[true]", "[69,69]", "[-1]", "null"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_exact_ids(raw, field="objects")


class MinimizedMetadataTests(unittest.TestCase):
    def test_milestone_contains_only_structured_identity_and_dates(self):
        value = _milestone({
            "milestone": {
                "id": 123,
                "number": 4,
                "title": "private free text",
                "state": "open",
                "due_on": "2026-12-20T00:00:00Z",
            }
        })
        self.assertEqual(value, {
            "id": 123,
            "number": 4,
            "state": "open",
            "due_on": "2026-12-20T00:00:00Z",
        })
        self.assertNotIn("title", value)

    def test_labels_are_sorted_and_only_label_names_are_retained(self):
        self.assertEqual(
            _labels({"labels": [{"name": "zeta", "description": "free text"}, {"name": "alpha"}]}),
            ["alpha", "zeta"],
        )

    def test_timeline_extracts_only_linked_pull_request_identifiers(self):
        linked = _linked_prs_from_timeline([
            {
                "event": "cross-referenced",
                "source": {
                    "issue": {
                        "id": 991,
                        "number": 42,
                        "state": "closed",
                        "title": "must not be copied",
                        "body": "must not be copied",
                        "pull_request": {"merged_at": "2026-12-16T00:00:00Z"},
                        "repository": {"id": 777},
                    }
                },
            },
            {"event": "commented", "body": "ignored"},
        ])
        self.assertEqual(linked, [{
            "id": 991,
            "number": 42,
            "repository_id": 777,
            "state": "closed",
            "created_at": None,
            "updated_at": None,
            "closed_at": None,
            "merged_at": "2026-12-16T00:00:00Z",
        }])
        self.assertNotIn("title", json.dumps(linked))
        self.assertNotIn("body", json.dumps(linked))

    def test_errors_are_sanitized_without_echoing_api_payloads(self):
        self.assertEqual(
            _safe_error(RuntimeError("HTTP 404 with private payload")),
            "exact source object is not available to the installed App",
        )
        self.assertNotIn("private payload", _safe_error(RuntimeError("private payload")))


class WorkflowContractTests(unittest.TestCase):
    def test_gateway_workflow_exposes_only_exact_read_only_authorized_collection(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/openstrategist-evidence-ingestion.yml").read_text(encoding="utf-8")
        self.assertIn("ref: 13ce41432c60bb15a1a7170b7fa38fa6ed2c6b44", workflow)
        self.assertIn("gateway_request_id:", workflow)
        self.assertIn("gateway_source_issue_number:", workflow)
        self.assertIn("gateway_requester_id:", workflow)
        self.assertIn("gateway_requester_login:", workflow)
        self.assertIn("exact_source_repository_ids:", workflow)
        self.assertIn("mojtaba-repository-automation[bot]", workflow)
        self.assertIn("requested.issubset(allowed)", workflow)
        self.assertIn("expected_owner_id=requester_id", workflow)
        self.assertIn("expected_owner_login=os.environ.get(\"GATEWAY_REQUESTER_LOGIN\", \"\"),", workflow)
        self.assertIn("limited to 5 repositories per run", workflow)
        self.assertIn('OPENSTRATEGIST_MAX_PAGES: "1"', workflow)
        self.assertIn('--max-pages-per-endpoint "1"', workflow)
        self.assertIn("permission-contents: read", workflow)
        self.assertNotIn("\n  schedule:", workflow)
        self.assertNotIn("Persist accepted bundles", workflow)
        self.assertNotIn("gh pr merge", workflow)
        self.assertNotIn("permission-contents: write", workflow)
        self.assertNotIn("permission-pull-requests: write", workflow)



class DeterministicEvidenceTests(unittest.TestCase):
    class FakeCollector:
        NORMALIZER_VERSION = "1"

        @staticmethod
        def make_evidence(repository_id, kind, item, **kwargs):
            return {
                "evidence_id": "temporary",
                "source": {"object_id": str(item["id"])},
                "occurred_at": item.get("updated_at"),
                "provenance": {"payload_digest": "temporary", "capture_method": kwargs["capture_method"]},
                "payload": {"state": item.get("state")},
            }

        @staticmethod
        def canonical_json(value):
            return json.dumps(value, sort_keys=True, separators=(",", ":"))

        @staticmethod
        def sha256_text(value):
            return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def test_evidence_id_is_deterministic_and_missing_source_time_stays_missing(self):
        collector = self.FakeCollector()
        item = {"id": 6916813665, "state": "open"}
        first = _evidence(
            collector, 1484734686, "issue", item,
            project_id="github-repository-1484734686",
            observed_at="2026-12-17T04:00:00Z",
            coverage_status="complete_for_declared_scope",
            coverage_reason=None,
        )
        second = _evidence(
            collector, 1484734686, "issue", item,
            project_id="github-repository-1484734686",
            observed_at="2026-12-17T04:01:00Z",
            coverage_status="complete_for_declared_scope",
            coverage_reason=None,
        )
        self.assertEqual(first["evidence_id"], second["evidence_id"])
        self.assertIsNone(first["occurred_at"])
        self.assertEqual(first["source"]["object_id"], "6916813665")
        self.assertEqual(first["provenance"]["capture_method"], "github_actions")


    def test_exact_collection_failure_preserves_sanitized_coverage_reason(self):
        unavailable = _exact_failure_details(
            [{"status": "unavailable", "reason": "HTTP 404 (not found or not authorized)"}],
            primary_collected=0,
            expected_count=1,
        )
        self.assertEqual(unavailable["failure_code"], "exact_object_unavailable")
        self.assertEqual(unavailable["failure_reason"], "HTTP 404 (not found or not authorized)")

        partial = _exact_failure_details(
            [{"status": "partial", "reason": "check-run pagination is capped at one exact response page"}],
            primary_collected=1,
            expected_count=2,
        )
        self.assertEqual(partial["failure_code"], "exact_collection_partial")
        self.assertIn("one exact response page", partial["failure_reason"])

class ExactPullRequestCollectionRegressionTests(unittest.TestCase):
    def test_pull_request_base_metadata_does_not_overwrite_repository_api_path(self):
        repository_id = 1484734686
        full_name = "mojtaba-arvin/openstrategist"
        head_sha = "a" * 40

        class FakeSourceClient:
            def __init__(self):
                self.paths = []

            def request(self, method, path, payload=None):
                self.paths.append((method, path, payload))
                if path == f"/repositories/{repository_id}":
                    return ({
                        "id": repository_id,
                        "full_name": full_name,
                        "private": False,
                        "visibility": "public",
                        "fork": False,
                        "archived": False,
                        "pushed_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                    }, {})
                if path == f"/repos/{full_name}/issues/226":
                    return ({"id": 1234, "node_id": "PR_kwDOWH9A3s8AAAABXXh3qA", "number": 226, "pull_request": {}}, {})
                if path == f"/repos/{full_name}/pulls/226":
                    return ({
                        "id": 5678,
                        "node_id": "PR_kwDOWH9A3s8AAAABXXh3qA",
                        "number": 226,
                        "base": {"ref": "main", "repo": {"id": repository_id}},
                        "head": {"sha": head_sha},
                    }, {})
                if path == f"/repos/{full_name}/actions/runs?head_sha={head_sha}&per_page=100":
                    return ({"workflow_runs": []}, {})
                if path == f"/repos/{full_name}/commits/{head_sha}/check-runs?per_page=100":
                    return ({"check_runs": [{
                        "id": 77, "name": "policy-gate", "status": "completed",
                        "conclusion": "success", "head_sha": head_sha,
                        "app": {"slug": "github-actions"},
                    }]}, {})
                if path == "/graphql":
                    return ({"data": {"repository": {"object": {
                        "oid": head_sha,
                        "statusCheckRollup": {
                            "state": "SUCCESS",
                            "contexts": {"totalCount": 1, "nodes": [{
                                "__typename": "StatusContext",
                                "id": "MDQ6U3RhdHVzQ29udGV4dDox",
                                "context": "legacy-policy-gate",
                                "state": "SUCCESS",
                                "createdAt": "2026-12-17T06:00:00Z",
                            }], "pageInfo": {"hasNextPage": False, "endCursor": None}},
                        },
                    }}}}, {})
                raise AssertionError(f"unexpected GitHub API path: {path}")

        class FakeAppClient:
            def create_installation_token(self, installation_id, *, repository_ids=None):
                self.asserted_scope = repository_ids
                return "short-lived-token"

        fake_source = FakeSourceClient()
        fake_app = FakeAppClient()
        collector_source = """import hashlib, json
NORMALIZER_VERSION = "1"
def utc_now():
    return "2026-12-17T07:00:00Z"
def source_ref(repository_name, repository_id):
    return {"provider": "github", "repository": repository_name, "repository_id": repository_id}
def query_provenance(repository_id, scope, request_url, **kwargs):
    return {"repository_id": repository_id, "scope": scope, "request_url": request_url, **kwargs}
def make_evidence(repository_id, kind, item, **kwargs):
    return {"evidence_id": "placeholder", "source": {"object_id": str(item["id"])}, "provenance": {"payload_digest": "placeholder"}, "payload": {"kind": kind}}
def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))
def sha256_text(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
def deduplicate_evidence(items):
    return items
"""
        schema = {
            "type": "object",
            "required": ["bundle_id", "schema_version", "project_id", "created_at", "collector", "coverage", "evidence"],
            "properties": {
                "bundle_id": {"type": "string"},
                "schema_version": {"type": "string"},
                "project_id": {"type": "string"},
                "created_at": {"type": "string"},
                "collector": {"type": "object"},
                "coverage": {"type": "array"},
                "evidence": {"type": "array"},
            },
            "additionalProperties": True,
        }
        class FakeValidator:
            def __init__(self, schema_value):
                self.schema = schema_value
            def iter_errors(self, payload_value):
                return []

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "scripts").mkdir()
            (root / "schemas").mkdir()
            (root / "scripts" / "github_collector.py").write_text(collector_source, encoding="utf-8")
            (root / "schemas" / "evidence-bundle.schema.json").write_text(json.dumps(schema), encoding="utf-8")
            output = root / "output"
            with patch("scripts.openstrategist_exact_objects.GitHubAppClient", return_value=fake_source), patch.dict(
                "sys.modules", {"jsonschema": type("FakeJsonSchema", (), {"Draft202012Validator": FakeValidator})}
            ):
                summary = collect_exact_objects(
                    app_client=fake_app,
                    inventory={"installations": [{
                        "installation_id": 88,
                        "repositories": [{"repository_id": repository_id, "full_name": full_name}],
                    }]},
                    collector_root=root,
                    output_dir=output,
                    repository_ids=[repository_id],
                    object_numbers=[226],
                    workflow_run_ids=[],
                    existing_checkpoints_dir=None,
                    run_id="49993311625",
                    run_attempt="1",
                )

        self.assertEqual(summary["succeeded"], 1)
        self.assertEqual(summary["evidence_count"], 4)
        paths = [path for _, path, _ in fake_source.paths]
        self.assertIn(f"/repos/{full_name}/commits/{head_sha}/check-runs?per_page=100", paths)
        graphql_call = next(call for call in fake_source.paths if call[1] == "/graphql")
        self.assertEqual(graphql_call[0], "POST")
        self.assertEqual(graphql_call[2]["variables"], {
            "owner": "mojtaba-arvin", "name": "openstrategist", "sha": head_sha,
        })

    def test_empty_status_rollup_is_explicit_not_unavailable(self):
        from scripts.openstrategist_exact_objects import _status_contexts

        class FakeClient:
            def request(self, method, path, payload=None):
                assert method == "POST"
                assert path == "/graphql"
                return ({"data": {"repository": {"object": {
                    "oid": "b" * 40,
                    "statusCheckRollup": {
                        "state": "SUCCESS",
                        "contexts": {"totalCount": 5, "nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}},
                    },
                }}}}, {})

        class FakeCollector:
            @staticmethod
            def utc_now():
                return "2026-12-17T07:00:00Z"
            @staticmethod
            def source_ref(repository_name, repository_id):
                return {"repository": repository_name, "repository_id": repository_id}
            @staticmethod
            def query_provenance(repository_id, scope, request_url, **kwargs):
                return {"repository_id": repository_id, "scope": scope, "request_url": request_url, **kwargs}
            NORMALIZER_VERSION = "test"
            @staticmethod
            def make_evidence(repository_id, kind, item, **kwargs):
                return {
                    "evidence_id": "placeholder",
                    "source": {"object_id": str(item["id"])},
                    "provenance": {"payload_digest": "placeholder"},
                    "payload": {
                        "context": item.get("context"),
                        "state": item.get("state"),
                        "created_at": item.get("created_at"),
                        "updated_at": item.get("updated_at"),
                        "sha": item.get("sha"),
                    },
                }
            @staticmethod
            def canonical_json(value):
                return json.dumps(value, sort_keys=True, separators=(",", ":"))
            @staticmethod
            def sha256_text(value):
                return hashlib.sha256(value.encode("utf-8")).hexdigest()

        coverage, evidence = [], []
        count = _status_contexts(
            FakeClient(), FakeCollector(), "mojtaba-arvin/openstrategist",
            1484734686, "github-repository-1484734686",
            "2026-12-17T07:00:00Z", "b" * 40, coverage, evidence,
        )
        self.assertEqual(count, 0)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(coverage[0]["status"], "complete_for_declared_scope")
        self.assertIn("explicit empty-context result", coverage[0]["reason"])
        self.assertEqual(evidence[0]["payload"]["snapshot_type"], "status_check_rollup")
        self.assertEqual(evidence[0]["payload"]["rollup_state"], "SUCCESS")
        self.assertEqual(evidence[0]["payload"]["total_rollup_context_count"], 5)
        self.assertEqual(evidence[0]["payload"]["status_context_count_on_page"], 0)
        self.assertTrue(evidence[0]["payload"]["status_contexts_complete"])
        self.assertTrue(evidence[0]["payload"]["status_contexts_empty"])
        self.assertEqual(evidence[0]["payload"]["exact_head_sha"], "b" * 40)


if __name__ == "__main__":
    unittest.main()
