import json
import unittest
from unittest.mock import patch

from scripts.cleanup_branch_batch import (
    CleanupError,
    body_digest,
    build_delete_mutation,
    build_delete_mutation_batches,
    summarize_postflight,
    _run_gh,
    parse_authorization,
    parse_comment_digest,
    validate_dispatch_context,
    validate_inventory,
    validate_inventory_partial,
    _ruleset_applies,
    _graphql_state,
    _merged_pr_proofs,
    _replacement_tree_proofs,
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
        "lifecycle_evidence": f"Exact target ref heads/old-branch at expected SHA {BRANCH_SHA}; closed PR and issue; accepted work is on main.",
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

    def test_rejects_invalid_batch_id_and_unsafe_git_refs(self):
        invalid_batch = make_record()
        invalid_batch["batch_id"] = "../bad"
        records = (
            invalid_batch,
            make_record(ref="heads/feature..oops"),
            make_record(ref="heads/feature\\\\name"),
        )
        for record in records:
            body = "gateway-authorization:v1\n" + json.dumps(record)
            with self.subTest(record=record), self.assertRaises(CleanupError):
                parse_authorization(body, REPO)

    def test_rejects_lifecycle_evidence_without_exact_ref_and_sha(self):
        record = make_record(lifecycle_evidence="The old branch has no active work; accepted changes exist elsewhere.")
        body = "gateway-authorization:v1\n" + json.dumps(record)
        with self.assertRaisesRegex(CleanupError, "exact branch name and expected SHA"):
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
        with self.assertRaisesRegex(CleanupError, "replacement-tree equivalence"):
            validate_inventory(record, make_inventory())


class PartialPreflightAndRulesetTests(unittest.TestCase):
    def test_partial_preflight_keeps_safe_refs_and_reports_only_blocked_ref(self):
        record = make_record()
        blocked = dict(record["refs"][0])
        blocked.update({"ref": "heads/protected-branch", "expected_sha": "c" * 40})
        record["refs"].append(blocked)
        inventory = make_inventory(
            refs={
                "heads/old-branch": {"id": "REF_123", "sha": BRANCH_SHA},
                "heads/protected-branch": {"id": "REF_456", "sha": "c" * 40},
            },
            branches={
                "old-branch": {"sha": BRANCH_SHA, "protected": False},
                "protected-branch": {"sha": "c" * 40, "protected": True},
            },
        )

        plan, rejected = validate_inventory_partial(record, inventory)

        self.assertEqual([item["ref"] for item in plan], ["heads/old-branch"])
        self.assertEqual(rejected[0]["ref"], "heads/protected-branch")
        self.assertEqual(rejected[0]["status"], "rejected_preflight")
        self.assertIn("protected", rejected[0]["reason"])

    def test_partial_preflight_rejects_stale_shared_default_before_any_candidate(self):
        record = make_record()
        inventory = make_inventory(default_branch={"name": "main", "sha": "c" * 40})
        with self.assertRaisesRegex(CleanupError, "default branch name or SHA"):
            validate_inventory_partial(record, inventory)

    def test_active_ruleset_matching_branch_blocks(self):
        ruleset = {
            "id": 42,
            "target": "branch",
            "enforcement": "active",
            "conditions": {"ref_name": {"include": ["refs/heads/release/*"], "exclude": []}},
        }
        self.assertTrue(_ruleset_applies(ruleset, "release/2026", "main"))
        self.assertFalse(_ruleset_applies(ruleset, "feature/work", "main"))

    def test_active_ruleset_exclusion_and_default_branch_selector(self):
        ruleset = {
            "target": "branch",
            "enforcement": "active",
            "conditions": {"ref_name": {"include": ["~ALL"], "exclude": ["refs/heads/release/*"]}},
        }
        self.assertFalse(_ruleset_applies(ruleset, "release/2026", "main"))
        self.assertTrue(_ruleset_applies(ruleset, "feature/work", "main"))
        default_only = {
            "target": "branch",
            "enforcement": "active",
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        }
        self.assertTrue(_ruleset_applies(default_only, "main", "main"))
        self.assertFalse(_ruleset_applies(default_only, "feature/work", "main"))

    def test_ambiguous_active_ruleset_fails_closed(self):
        ruleset = {"target": "branch", "enforcement": "active"}
        self.assertTrue(_ruleset_applies(ruleset, "feature/work", "main"))


class BatchedGraphQLInventoryTests(unittest.TestCase):
    def test_merged_pr_proof_limits_match_gateway_graphql_contract(self):
        ref = {"ref": "heads/branch", "expected_sha": "a" * 40, "disposition": "DELETE"}
        with patch("scripts.cleanup_branch_batch._graphql") as graphql:
            for kwargs, message in (
                ({"chunk_size": 4}, "one to three connections"),
                ({"page_size": 18}, "5,000-node budget"),
                ({"max_pages": 11}, "pagination policy"),
            ):
                with self.subTest(kwargs=kwargs), self.assertRaisesRegex(CleanupError, message):
                    _merged_pr_proofs("token", "owner", "repo", [ref], **kwargs)
            graphql.assert_not_called()

    def test_exact_ref_inventory_does_not_depend_on_first_hundred_branch_refs(self):
        from unittest.mock import patch
        response = {
            "repository": {
                "defaultBranchRef": {"name": "main", "target": {"oid": DEFAULT_SHA}},
                "ref_0": {"id": "REF_TARGET", "name": "feature/late", "target": {"oid": BRANCH_SHA}},
            },
            "rateLimit": {"remaining": 5000, "resetAt": "later", "cost": 1},
        }
        with patch("scripts.cleanup_branch_batch._graphql", return_value=response) as graphql:
            state, rate = _graphql_state("token", "owner", "repo", ["heads/feature/late"])
        self.assertEqual(state["refs"]["heads/feature/late"]["id"], "REF_TARGET")
        self.assertEqual(state["refs"]["heads/feature/late"]["sha"], BRANCH_SHA)
        self.assertEqual(rate["remaining"], 5000)
        query = graphql.call_args.args[1]
        self.assertIn('ref(qualifiedName: "refs/heads/feature/late")', query)

    def test_merged_pr_proof_queries_are_repository_bound_and_chunked(self):
        refs = [
            {"ref": f"heads/branch-{i}", "expected_sha": f"{i:040x}", "disposition": "DELETE"}
            for i in range(11)
        ]
        responses = []
        for offset in (0, 3, 6, 9):
            count = min(3, len(refs) - offset)
            responses.append({
                "repository": {
                    **{
                        f"proof_{i}": {
                            "associatedPullRequests": {
                                "nodes": [{
                                    "mergedAt": "2026-12-23T00:00:00Z",
                                    "baseRefName": "main",
                                    "headRefOid": refs[offset + i]["expected_sha"],
                                }],
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                            }
                        }
                        for i in range(count)
                    }
                },
                "rateLimit": {"remaining": 4000 - offset, "resetAt": "later", "cost": 10},
            })
        with patch("scripts.cleanup_branch_batch._graphql", side_effect=responses) as graphql:
            proofs, rate, query_count = _merged_pr_proofs("token", "owner", "repo", refs)
        self.assertEqual(graphql.call_count, 4)
        self.assertEqual(query_count, 4)
        self.assertEqual(len(proofs), 11)
        self.assertEqual(proofs[refs[0]["expected_sha"]][0]["baseRefName"], "main")
        self.assertEqual(rate["remaining"], 3991)
        for call in graphql.call_args_list:
            query = call.args[1]
            self.assertEqual(call.args[2:], ("owner", "repo"))
            self.assertIn("repository(owner: $owner, name: $name)", query)
            self.assertIn("object(expression:", query)
            self.assertNotIn("object(oid:", query)
            self.assertNotIn("query { proof_", query)
            self.assertLessEqual(query.count(": object(expression:"), 3)
            self.assertIn("associatedPullRequests(first: 17)", query)
            self.assertIn("pageInfo { hasNextPage endCursor }", query)

    def test_merged_pr_proofs_follow_all_pages_and_fail_closed_on_missing_cursor(self):
        ref = {"ref": "heads/branch", "expected_sha": "a" * 40, "disposition": "DELETE"}
        first = {
            "repository": {
                "proof_0": {
                    "associatedPullRequests": {
                        "nodes": [{"mergedAt": "2026-12-22T00:00:00Z", "baseRefName": "main", "headRefOid": "a" * 40}],
                        "pageInfo": {"hasNextPage": True, "endCursor": "cursor-1"},
                    }
                }
            },
            "rateLimit": {"remaining": 3900, "resetAt": "later", "cost": 5},
        }
        second = {
            "repository": {
                "proof_0": {
                    "associatedPullRequests": {
                        "nodes": [{"mergedAt": "2026-12-23T00:00:00Z", "baseRefName": "main", "headRefOid": "a" * 40}],
                        "pageInfo": {"hasNextPage": False, "endCursor": "cursor-2"},
                    }
                }
            },
            "rateLimit": {"remaining": 3895, "resetAt": "later", "cost": 5},
        }
        with patch("scripts.cleanup_branch_batch._graphql", side_effect=[first, second]) as graphql:
            proofs, rate, query_count = _merged_pr_proofs("token", "owner", "repo", [ref])
        self.assertEqual(len(proofs[ref["expected_sha"]]), 2)
        self.assertEqual(query_count, 2)
        self.assertEqual(rate["remaining"], 3895)
        self.assertIn('after: "cursor-1"', graphql.call_args_list[1].args[1])

        incomplete = {
            "repository": {
                "proof_0": {
                    "associatedPullRequests": {
                        "nodes": [],
                        "pageInfo": {"hasNextPage": True, "endCursor": None},
                    }
                }
            }
        }
        with patch("scripts.cleanup_branch_batch._graphql", return_value=incomplete):
            with self.assertRaisesRegex(CleanupError, "no usable cursor"):
                _merged_pr_proofs("token", "owner", "repo", [ref])




class ReplacementTreeEquivalenceTests(unittest.TestCase):
    def _tree(self, path, sha, mode="100644", kind="blob"):
        return {"truncated": False, "tree": [{"path": path, "type": kind, "mode": mode, "sha": sha}]}

    def test_accepts_candidate_when_every_changed_path_matches_default_tree(self):
        changed = "d" * 40
        base = "e" * 40
        candidate = "f" * 40
        default = "a" * 40
        responses = [
            self._tree("docs/guide.md", changed),
            {"merge_base_commit": {"sha": base}, "files": [{"filename": "docs/guide.md", "status": "modified"}]},
            self._tree("docs/guide.md", changed),
            self._tree("docs/guide.md", changed),
        ]
        with patch("scripts.cleanup_branch_batch._run_gh", side_effect=responses):
            proofs = _replacement_tree_proofs("token", REPO, [
                {"disposition": "DELETE", "expected_sha": candidate}
            ], default)
        self.assertTrue(proofs[candidate]["equivalent"])
        self.assertEqual(proofs[candidate]["merge_base_sha"], base)
        self.assertEqual(proofs[candidate]["changed_paths"], 1)

    def test_rejects_candidate_only_change_and_preserves_mode_and_type_checks(self):
        base, candidate, default = "e" * 40, "f" * 40, "a" * 40
        responses = [
            self._tree("src/module.py", "c" * 40),
            {"merge_base_commit": {"sha": base}, "files": [{"filename": "src/module.py", "status": "modified"}]},
            self._tree("src/module.py", "d" * 40),
            self._tree("src/module.py", "b" * 40, mode="100755"),
        ]
        with patch("scripts.cleanup_branch_batch._run_gh", side_effect=responses):
            proofs = _replacement_tree_proofs("token", REPO, [
                {"disposition": "DELETE", "expected_sha": candidate}
            ], default)
        self.assertFalse(proofs[candidate]["equivalent"])
        self.assertEqual(proofs[candidate]["mismatched_paths"], ["src/module.py"])

    def test_fails_closed_on_truncated_tree_or_compare_file_limit(self):
        candidate, default = "f" * 40, "a" * 40
        with patch("scripts.cleanup_branch_batch._run_gh", return_value={"truncated": True, "tree": []}):
            with self.assertRaisesRegex(CleanupError, "truncated"):
                _replacement_tree_proofs("token", REPO, [
                    {"disposition": "DELETE", "expected_sha": candidate}
                ], default)
        compare = {"merge_base_commit": {"sha": "e" * 40}, "files": [{} for _ in range(300)]}
        with patch("scripts.cleanup_branch_batch._run_gh", side_effect=[self._tree("x", "b" * 40), compare]):
            proofs = _replacement_tree_proofs("token", REPO, [
                {"disposition": "DELETE", "expected_sha": candidate}
            ], default)
        self.assertFalse(proofs[candidate]["equivalent"])
        self.assertIn("potentially truncated", proofs[candidate]["reason"])

    def test_validate_inventory_accepts_only_positive_replacement_tree_proof(self):
        record = make_record("DELETE")
        inventory = make_inventory(replacement_tree_proofs={
            BRANCH_SHA: {"equivalent": True, "merge_base_sha": "c" * 40}
        })
        self.assertEqual(validate_inventory(record, inventory)[0]["disposition"], "DELETE")
        inventory["replacement_tree_proofs"][BRANCH_SHA]["equivalent"] = False
        with self.assertRaisesRegex(CleanupError, "replacement-tree equivalence"):
            validate_inventory(record, inventory)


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


class GraphQLErrorDiagnosticTests(unittest.TestCase):
    def test_graphql_errors_include_bounded_safe_type_path_and_message(self):
        from scripts.cleanup_branch_batch import _graphql
        response = {"errors": [{
            "type": "undefinedField",
            "path": ["repository", "ref_0"],
            "message": "Field 'ref' is not defined on type 'Repository'.",
        }]}
        with patch("scripts.cleanup_branch_batch._run_gh", return_value=response):
            with self.assertRaises(CleanupError) as caught:
                _graphql("token", "query { private-ref-query }", "owner", "repo")
        self.assertIn("undefinedField", str(caught.exception))
        self.assertIn("repository.ref_0", str(caught.exception))
        self.assertIn("Field 'ref' is not defined", str(caught.exception))
        self.assertNotIn("private-ref-query", str(caught.exception))

    def test_graphql_error_diagnostics_include_safe_error_code(self):
        from scripts.cleanup_branch_batch import _safe_graphql_error_details
        details = _safe_graphql_error_details([{
            "extensions": {"code": "FORBIDDEN"},
            "type": "FORBIDDEN",
            "path": ["repository", "ref_0"],
            "message": "Resource not accessible by integration",
        }])
        self.assertIn("code=FORBIDDEN", details)
        self.assertIn("repository.ref_0", details)

    def test_graphql_error_diagnostics_redact_credentials_and_bound_messages(self):
        from scripts.cleanup_branch_batch import _safe_graphql_error_details
        details = _safe_graphql_error_details([{
            "message": "Bearer ghp_abcdefghijklmnopqrstuvwxyz0123456789 " + ("x" * 500),
        }])
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz0123456789", details)
        self.assertLessEqual(len(details), 1200)
        self.assertIn("[redacted]", details)


class GraphQLErrorDiagnosticHardeningTests(unittest.TestCase):
    def test_classifies_permission_network_graphql_and_invalid_response(self):
        from scripts.cleanup_branch_batch import _safe_graphql_error_details
        cases = [
            ({"extensions": {"code": "FORBIDDEN"}, "message": "Resource not accessible by integration"}, "permission"),
            ({"message": "Connection timed out while contacting GitHub"}, "network"),
            ({"type": "undefinedField", "message": "Field is not defined"}, "graphql"),
            ({"message": "Malformed invalid JSON response"}, "invalid_response"),
        ]
        for error, category in cases:
            with self.subTest(category=category):
                self.assertIn("category=" + category, _safe_graphql_error_details([error]))

    def test_redacts_urls_emails_repository_identifiers_and_secret_assignments(self):
        from scripts.cleanup_branch_batch import _safe_graphql_error_details
        details = _safe_graphql_error_details([{
            "type": "FORBIDDEN",
            "path": ["repository", "ref_0", "target"],
            "message": (
                "Access denied for private-owner/private-repo; contact "
                "admin@example.com at https://example.test/private?token=abc "
                "authorization=super-secret"
            ),
        }])
        for sensitive in (
            "private-owner/private-repo", "admin@example.com",
            "https://example.test", "abc", "super-secret",
        ):
            self.assertNotIn(sensitive, details)
        self.assertIn("[repository]", details)
        self.assertIn("[email]", details)
        self.assertIn("[url]", details)
        self.assertIn("path=repository.ref_0.target", details)

    def test_rejects_untrusted_type_and_path_segments(self):
        from scripts.cleanup_branch_batch import _safe_graphql_error_details
        details = _safe_graphql_error_details([{
            "type": "undefinedField\nleaked-account",
            "path": ["repository", "owner/private-account", "ref_0"],
            "message": "Field is not defined",
        }])
        self.assertNotIn("leaked-account", details)
        self.assertNotIn("private-account", details)
        self.assertIn("path=repository.ref_0", details)

    def test_malformed_error_entries_are_ignored_and_output_is_bounded(self):
        from scripts.cleanup_branch_batch import _safe_graphql_error_details
        details = _safe_graphql_error_details([None, "bad", {"message": "x" * 1000}])
        self.assertLessEqual(len(details), 1200)
        self.assertIn("category=graphql", details)


class BatchWorkflowContractTests(unittest.TestCase):
    def test_batch_workflow_uses_gateway_dispatch_and_scopes_target_token(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-branch-cleanup-batch.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("run-name: Gateway batch cleanup ${{ inputs.gateway_request_id || github.run_number }}", workflow)
        self.assertNotIn("issue_comment:", workflow)
        self.assertIn("authorization_issue_number", workflow)
        self.assertIn("authorization_sha256", workflow)
        self.assertIn("GATEWAY_DISPATCH_ACTOR_ID", workflow)
        self.assertIn("validate_dispatch_context", workflow)
        self.assertIn("steps.target.outputs.repository_name", workflow)
        self.assertIn("permission-contents: write", workflow)
        self.assertIn("permission-administration: read", workflow)
        self.assertIn("permission-pull-requests: read", workflow)
        self.assertIn("permission-issues: read", workflow)
        self.assertIn("permission-actions: read", workflow)
        script = (root / "scripts/cleanup_branch_batch.py").read_text(encoding="utf-8")
        self.assertIn("public Gateway batch inbox only supports public targets", script)

    def _dispatch_fixtures(self):
        auth_body = "gateway-authorization:v1\n" + json.dumps(make_record())
        digest = body_digest(auth_body)
        request_id = "gateway-batch-dispatch-test-01"
        source_record = {
            "schema_version": 1,
            "request_id": request_id,
            "operation": "workflow.dispatch",
            "target": {"repository": REPO},
            "params": {
                "workflow": ".github/workflows/gateway-branch-cleanup-batch.yml",
                "ref": "main",
                "inputs": {
                    "authorization_issue_number": "456",
                    "authorization_sha256": digest,
                },
                "request_id_input": "gateway_request_id",
                "source_issue_number_input": "source_issue_number",
                "actor_id_input": "actor_id",
                "actor_login_input": "actor_login",
            },
        }
        source_issue = {
            "number": 123,
            "state": "open",
            "user": {"id": 6056661},
            "body": "gateway-request:v1\n" + json.dumps(source_record),
        }
        auth_issue = {
            "number": 456,
            "state": "closed",
            "user": {"id": 6056661},
            "body": auth_body,
        }
        return digest, request_id, source_issue, auth_issue

    def test_dispatch_context_requires_gateway_app_and_owner_identity(self):
        digest, request_id, source_issue, auth_issue = self._dispatch_fixtures()
        with patch("scripts.cleanup_branch_batch._run_gh") as run_gh:
            with self.assertRaisesRegex(CleanupError, "trusted Gateway App"):
                validate_dispatch_context("token", REPO, "456", digest, request_id, "123", "6056661", "mojtaba-arvin", "123456")
            run_gh.assert_not_called()
        with patch("scripts.cleanup_branch_batch._run_gh") as run_gh:
            with self.assertRaisesRegex(CleanupError, "trusted repository owner"):
                validate_dispatch_context("token", REPO, "456", digest, request_id, "123", "999", "other", "365439602")
            run_gh.assert_not_called()

    def test_dispatch_context_validates_source_and_closed_authorization_before_target(self):
        digest, request_id, source_issue, auth_issue = self._dispatch_fixtures()
        with patch("scripts.cleanup_branch_batch._run_gh", side_effect=[source_issue, auth_issue, {"private": False}]) as run_gh:
            result = validate_dispatch_context(
                "token", REPO, "456", digest, request_id, "123",
                "6056661", "mojtaba-arvin", "365439602",
            )
        self.assertEqual(result["target_repository"], REPO)
        self.assertEqual(result["record"]["batch_id"], "test-batch")
        self.assertEqual(run_gh.call_count, 3)

    def test_dispatch_context_rejects_private_target_before_app_token_mint(self):
        digest, request_id, source_issue, auth_issue = self._dispatch_fixtures()
        with patch("scripts.cleanup_branch_batch._run_gh", side_effect=[source_issue, auth_issue, {"private": True}]) as run_gh:
            with self.assertRaisesRegex(CleanupError, "only supports public targets"):
                validate_dispatch_context(
                    "token", REPO, "456", digest, request_id, "123",
                    "6056661", "mojtaba-arvin", "365439602",
                )
        self.assertEqual(run_gh.call_count, 3)

    def test_batch_request_budget_scales_by_proof_and_mutation_chunks(self):
        import math
        for count, expected in ((1, 5), (10, 8), (50, 25), (100, 47)):
            proof_queries = math.ceil(count / 3)
            mutation_chunks = math.ceil(count / 10)
            self.assertEqual(3 + proof_queries + mutation_chunks, expected)


class IncompleteProofSafetyTests(unittest.TestCase):
    def test_main_never_attempts_mutation_when_commit_proof_is_incomplete(self):
        import os
        from scripts.cleanup_branch_batch import main
        env = {
            "GITHUB_REPOSITORY": REPO,
            "AUTH_ISSUE_NUMBER": "1",
            "GITHUB_TOKEN": "gateway-token",
            "GATEWAY_APP_TOKEN": "target-token",
            "AUTH_ISSUE_SHA256": "a" * 64,
            "GATEWAY_REQUEST_ID": "gateway-cleanup-request-001",
            "GATEWAY_SOURCE_ISSUE_NUMBER": "2",
            "GATEWAY_ACTOR_ID": "6056661",
            "GATEWAY_ACTOR_LOGIN": "mojtaba-arvin",
            "GATEWAY_DISPATCH_ACTOR_ID": "6056661",
        }
        dispatch = {
            "authorization_issue": {},
            "target_repository": REPO,
            "record": {"refs": [{"ref": "heads/branch", "expected_sha": BRANCH_SHA, "disposition": "DELETE"}]},
        }
        with patch.dict(os.environ, env, clear=True), patch(
            "scripts.cleanup_branch_batch.validate_dispatch_context", return_value=dispatch
        ), patch(
            "scripts.cleanup_branch_batch._get_inventory",
            side_effect=CleanupError("incomplete exact-commit proof"),
        ), patch("scripts.cleanup_branch_batch._graphql") as graphql, patch(
            "scripts.cleanup_branch_batch._post_comment"
        ) as post_comment, patch("scripts.cleanup_branch_batch._summary"):
            self.assertEqual(main(), 1)
        graphql.assert_not_called()
        result_body = post_comment.call_args.args[3]
        result = json.loads(result_body.split("\n", 1)[1])
        self.assertFalse(result["mutation_attempted"])
        self.assertIn("incomplete exact-commit proof", result["error"])


if __name__ == "__main__":
    unittest.main()
