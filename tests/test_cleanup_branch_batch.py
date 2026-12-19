import json
import unittest

from scripts.cleanup_branch_batch import (
    CleanupError,
    body_digest,
    build_delete_mutation,
    build_delete_mutation_batches,
    summarize_postflight,
    _run_gh,
    parse_authorization,
    parse_comment_digest,
    validate_inventory,
    _normalize_ref_name,
)

REPO = "mojtaba-arvin/github-agent-gateway"
DEFAULT_SHA = "a" * 40
BRANCH_SHA = "b" * 40


def make_record(disposition="DISCARD", **overrides):
    entry = {
        "ref": "heads/old-branch",
        "expected_sha": BRANCH_SHA,
        "disposition": disposition,
        "lifecycle_evidence": "Closed PR and issue; all accepted work is already on main.",
        "confirm_no_linked_issue_work": True,
    }
    if disposition == "DISCARD":
        entry["confirm_unique_content_discard"] = True
    entry.update(overrides)
    return {
        "schema_version": 1,
        "batch_id": "test-batch",
        "target_repository": REPO,
        "default_branch": "main",
        "expected_default_branch_sha": DEFAULT_SHA,
        "non_atomic_sha_preflight_acknowledged": True,
        "refs": [entry],
    }


def make_inventory(**overrides):
    inventory = {
        "default_branch": {"name": "main", "sha": DEFAULT_SHA},
        "refs": {"heads/old-branch": {"id": "REF_123", "sha": BRANCH_SHA}},
        "branches": {"old-branch": {"sha": BRANCH_SHA, "protected": False}},
        "open_prs": [],
        "open_issues": [],
        "active_runs": [],
        "merged_prs_by_sha": {},
    }
    inventory.update(overrides)
    return inventory


class BatchAuthorizationTests(unittest.TestCase):
    def test_parse_authorization_accepts_explicit_discard(self):
        body = "gateway-authorization:v1\n" + json.dumps(make_record())
        parsed = parse_authorization(body, REPO)
        self.assertEqual(parsed["batch_id"], "test-batch")
        self.assertEqual(parsed["refs"][0]["disposition"], "DISCARD")

    def test_body_digest_and_comment_digest_match(self):
        body = "gateway-authorization:v1\n" + json.dumps(make_record())
        digest = body_digest(body)
        self.assertEqual(parse_comment_digest(f"gateway-branch-cleanup-batch:v1\nsha256={digest}"), digest)

    def test_rejects_duplicate_refs(self):
        record = make_record()
        record["refs"].append(dict(record["refs"][0]))
        body = "gateway-authorization:v1\n" + json.dumps(record)
        with self.assertRaisesRegex(CleanupError, "duplicate"):
            parse_authorization(body, REPO)

    def test_rejects_discard_without_explicit_confirmation(self):
        record = make_record()
        record["refs"][0].pop("confirm_unique_content_discard")
        body = "gateway-authorization:v1\n" + json.dumps(record)
        with self.assertRaisesRegex(CleanupError, "confirm_unique_content_discard"):
            parse_authorization(body, REPO)

    def test_rejects_wrong_repository(self):
        body = "gateway-authorization:v1\n" + json.dumps(make_record())
        with self.assertRaisesRegex(CleanupError, "target repository"):
            parse_authorization(body, "other/repo")


class BatchPreflightTests(unittest.TestCase):
    def setUp(self):
        self.record = make_record()

    def test_allows_explicitly_authorized_discard(self):
        plan = validate_inventory(self.record, make_inventory())
        self.assertEqual(plan[0]["ref_id"], "REF_123")
        self.assertEqual(plan[0]["disposition"], "DISCARD")

    def test_rejects_stale_default_branch_sha(self):
        inventory = make_inventory(default_branch={"name": "main", "sha": "c" * 40})
        with self.assertRaisesRegex(CleanupError, "default branch SHA changed"):
            validate_inventory(self.record, inventory)

    def test_rejects_changed_branch_sha(self):
        inventory = make_inventory(refs={"heads/old-branch": {"id": "REF_123", "sha": "c" * 40}})
        with self.assertRaisesRegex(CleanupError, "branch SHA changed"):
            validate_inventory(self.record, inventory)

    def test_rejects_protected_branch(self):
        inventory = make_inventory(branches={"old-branch": {"sha": BRANCH_SHA, "protected": True}})
        with self.assertRaisesRegex(CleanupError, "protected"):
            validate_inventory(self.record, inventory)

    def test_rejects_open_pull_request(self):
        inventory = make_inventory(open_prs=[{"number": 12, "head": {"ref": "old-branch"}, "base": {"ref": "main"}}])
        with self.assertRaisesRegex(CleanupError, "open pull request"):
            validate_inventory(self.record, inventory)

    def test_rejects_open_issue_reference(self):
        inventory = make_inventory(open_issues=[{"number": 13, "title": "Keep old-branch", "body": "active work"}])
        with self.assertRaisesRegex(CleanupError, "open issue"):
            validate_inventory(self.record, inventory)

    def test_ignores_only_labeled_machine_maintained_pending_work_index(self):
        inventory = make_inventory(open_issues=[{
            "number": 5607,
            "title": "chore: bootstrap pending-work state",
            "body": "<!-- bootstrap-pending-work-state:v2 -->\nold-branch",
            "labels": [{"name": "bootstrap:state"}],
        }])
        self.assertEqual(len(validate_inventory(self.record, inventory)), 1)

    def test_machine_index_marker_without_exact_label_still_blocks(self):
        inventory = make_inventory(open_issues=[{
            "number": 5607,
            "title": "pending-work",
            "body": "<!-- bootstrap-pending-work-state:v2 -->\nold-branch",
            "labels": [{"name": "other"}],
        }])
        with self.assertRaisesRegex(CleanupError, "open issue"):
            validate_inventory(self.record, inventory)

    def test_allows_declared_open_issue_when_branch_work_is_discarded(self):
        record = make_record(linked_issue_number=99)
        inventory = make_inventory(open_issues=[{"number": 99, "title": "old-branch investigation", "body": "The rejected branch is no longer used."}])
        self.assertEqual(len(validate_inventory(record, inventory)), 1)

    def test_rejects_active_workflow_run(self):
        inventory = make_inventory(active_runs=[{"id": 55, "head_branch": "old-branch"}])
        with self.assertRaisesRegex(CleanupError, "active Actions run"):
            validate_inventory(self.record, inventory)

    def test_delete_requires_exact_merged_pr_proof(self):
        record = make_record("DELETE")
        inventory = make_inventory(merged_prs_by_sha={
            BRANCH_SHA: [{
                "merged_at": "2026-12-19T00:00:00Z",
                "base": {"ref": "main"},
                "head": {"sha": BRANCH_SHA},
            }]
        })
        self.assertEqual(validate_inventory(record, inventory)[0]["disposition"], "DELETE")

    def test_delete_rejects_missing_merged_pr_proof(self):
        record = make_record("DELETE")
        with self.assertRaisesRegex(CleanupError, "exact merged-PR content proof"):
            validate_inventory(record, make_inventory())


class RefNameNormalizationTests(unittest.TestCase):
    def test_normalizes_full_git_ref_name(self):
        self.assertEqual(_normalize_ref_name("refs/heads/feature/topic"), "heads/feature/topic")

    def test_accepts_heads_prefixed_name(self):
        self.assertEqual(_normalize_ref_name("heads/feature/topic"), "heads/feature/topic")

    def test_accepts_name_without_prefix(self):
        self.assertEqual(_normalize_ref_name("feature/topic"), "heads/feature/topic")

    def test_ignores_non_branch_refs(self):
        self.assertIsNone(_normalize_ref_name("refs/tags/v1.0.0"))


class MutationTests(unittest.TestCase):
    def test_builds_one_alias_per_ref(self):
        plan = [{"ref_id": "REF_A"}, {"ref_id": "REF_B"}]
        query = build_delete_mutation(plan)
        self.assertIn("delete_0: deleteRef", query)
        self.assertIn("delete_1: deleteRef", query)
        self.assertEqual(query.count("deleteRef(input:"), 2)

    def test_rejects_empty_plan(self):
        with self.assertRaisesRegex(CleanupError, "empty"):
            build_delete_mutation([])

    def test_chunks_mutations_at_bounded_size(self):
        plan = [{"ref": f"heads/branch-{i}", "ref_id": f"REF_{i}"} for i in range(21)]
        batches = build_delete_mutation_batches(plan, chunk_size=10)
        self.assertEqual(len(batches), 3)
        self.assertEqual([batch.count("deleteRef(input:") for batch in batches], [10, 10, 1])

    def test_postflight_reports_exact_partial_result(self):
        plan = [
            {"ref": "heads/a"},
            {"ref": "heads/b"},
            {"ref": "heads/c"},
        ]
        outcome = summarize_postflight(plan, {"heads/b": {"sha": "b"}}, True)
        self.assertEqual(outcome["deleted_refs"], ["heads/a", "heads/c"])
        self.assertEqual(outcome["remaining_refs"], ["heads/b"])
        self.assertTrue(outcome["graphql_mutation_errors"])

    def test_graphql_structured_partial_response_is_parsed_on_nonzero_exit(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import patch
        response = {"data": {"delete_0": {"clientMutationId": "branch-cleanup-0"}}, "errors": [{"message": "partial"}]}
        with patch("scripts.cleanup_branch_batch.subprocess.run", return_value=SimpleNamespace(
            returncode=1, stdout=json.dumps(response), stderr="sensitive raw output"
        )):
            parsed = _run_gh("token", "graphql", "-f", "query=mutation { ... }")
        self.assertEqual(parsed, response)

    def test_graphql_failure_does_not_echo_query_or_raw_stderr(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        with patch("scripts.cleanup_branch_batch.subprocess.run", return_value=SimpleNamespace(
            returncode=1, stdout="", stderr="secret and full query"
        )):
            with self.assertRaisesRegex(CleanupError, "GitHub GraphQL request failed") as caught:
                _run_gh("token", "graphql", "-f", "query=private-ref-query")
        self.assertNotIn("private-ref-query", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
