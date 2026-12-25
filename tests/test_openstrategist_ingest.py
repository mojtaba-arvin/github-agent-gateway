from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import openstrategist_collection as collection
from scripts import openstrategist_ingest as ingestion
from scripts.openstrategist_ingest import audit_bundle_file, checkpoint_for, collector_environment, mark_access_failures_unavailable, mark_candidate_unavailable, markdown_summary, safe_failure_code, merge_candidate_state, reconcile_unseen_candidates, safe_bundle_filename, select_batch


class ApiUsageArtifactWrapperTests(unittest.TestCase):
    def test_ingestion_main_writes_usage_artifact_even_when_collection_fails(self):
        with patch.object(ingestion, "_main", side_effect=RuntimeError("controlled failure")):
            with patch.object(ingestion, "write_usage_artifact") as write_artifact:
                with self.assertRaisesRegex(RuntimeError, "controlled failure"):
                    ingestion.main()
        write_artifact.assert_called_once()
        collector = write_artifact.call_args.args[0]
        self.assertEqual(collector.operation, "openstrategist.evidence_ingestion")
        self.assertEqual(collector.capability_id, "OPENSTRATEGIST-SOURCE")

    def test_ingestion_workflow_uploads_per_repository_collector_usage(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/openstrategist-evidence-ingestion.yml").read_text(encoding="utf-8")
        self.assertIn("source/*/api-usage.json", workflow)
        self.assertIn("openstrategist-collector-api-usage-${{ github.run_id }}", workflow)
        self.assertIn("retention-days: 7", workflow)


class ExactRepositoryTokenTests(unittest.TestCase):
    def test_collector_subprocess_receives_only_the_exact_source_token(self):
        with patch.dict(os.environ, {
            "GATEWAY_APP_ID": "app-id",
            "GATEWAY_APP_PRIVATE_KEY": "private-key",
            "GH_TOKEN": "old-token",
        }, clear=True):
            environment = collector_environment("exact-source-token", Path("/tmp/collector-123-api-usage.json"), Path("/tmp/openstrategist-source"))
        self.assertEqual(environment["GH_TOKEN"], "exact-source-token")
        self.assertEqual(environment["GITHUB_ACTIONS"], "true")
        self.assertEqual(environment["PYTHONPATH"], "/tmp/openstrategist-source")
        self.assertEqual(environment["GATEWAY_API_USAGE_FILE"], "/tmp/collector-123-api-usage.json")
        self.assertEqual(environment["GATEWAY_API_USAGE_CREDENTIAL_KIND"], "installation")
        self.assertNotIn("GATEWAY_APP_ID", environment)
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY", environment)
        self.assertNotIn("GITHUB_TOKEN", environment)
        self.assertNotIn("ACTIONS_RUNTIME_TOKEN", environment)
        self.assertNotIn("ACTIONS_ID_TOKEN_REQUEST_TOKEN", environment)


    def test_token_request_is_limited_to_the_exact_repository_and_read_permissions(self):
        client = collection.GitHubAppClient("app-jwt")
        with patch.object(client, "request", return_value=({"token": "short-lived"}, {})) as request:
            token = client.create_installation_token(77, repository_ids=[12345])
        self.assertEqual(token, "short-lived")
        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertEqual(args[1], "/app/installations/77/access_tokens")
        self.assertEqual(args[2]["repository_ids"], [12345])
        self.assertEqual(args[2]["permissions"], collection.SOURCE_PERMISSIONS)
        self.assertTrue(all(value == "read" for value in args[2]["permissions"].values()))

    def test_empty_or_duplicate_repository_scope_is_rejected(self):
        client = collection.GitHubAppClient("app-jwt")
        with self.assertRaises(collection.CollectionError):
            client.create_installation_token(77, repository_ids=[])
        with self.assertRaises(collection.CollectionError):
            client.create_installation_token(77, repository_ids=[123, 123])


class BatchSelectionTests(unittest.TestCase):
    def test_batches_rotate_without_starving_later_repositories(self):
        repositories = [{"repository_id": number} for number in range(1, 61)]
        first = select_batch(repositories, run_number=1, batch_size=5)
        second = select_batch(repositories, run_number=2, batch_size=5)
        third = select_batch(repositories, run_number=3, batch_size=5)
        last = select_batch(repositories, run_number=12, batch_size=5)
        self.assertEqual(len(first), 5)
        self.assertEqual(len(second), 5)
        self.assertEqual(len(third), 5)
        self.assertEqual(len(last), 5)
        self.assertEqual(len({item["repository_id"] for item in first + second + third + last}), 20)
        self.assertEqual(select_batch(repositories, run_number=13, batch_size=5)[0]["repository_id"], 1)

    def test_batch_size_is_bounded(self):
        with self.assertRaises(ValueError):
            select_batch([{"repository_id": 1}], run_number=1, batch_size=6)


class CandidateAndCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.candidate = {
            "candidate_id": "github:repository:123",
            "project_id": "github-repository-123",
            "status": "provisional",
            "display_name": "owner/repo",
            "created_at": "2026-12-10T00:00:00Z",
            "updated_at": "2026-12-10T00:00:00Z",
            "source_resources": [{"resource_id": "123", "locator": "owner/repo"}],
            "associations": [{"status": "unknown"}],
            "classification": {"stage": "uncertain"},
            "provenance": {"installation_id": "77", "observed_at": "2026-12-10T00:00:00Z"},
            "lifecycle": {"state": "active", "first_seen_at": "2026-12-10T00:00:00Z", "last_seen_at": "2026-12-10T00:00:00Z"},
        }

    def test_unchanged_candidate_preserves_first_seen_and_is_idempotent(self):
        existing = dict(self.candidate)
        existing["created_at"] = "2026-12-01T00:00:00Z"
        existing["updated_at"] = "2026-12-02T00:00:00Z"
        existing["lifecycle"] = dict(self.candidate["lifecycle"], first_seen_at="2026-12-01T00:00:00Z")
        current = dict(self.candidate)
        current["provenance"] = dict(self.candidate["provenance"], observed_at="2026-12-11T00:00:00Z")
        merged = merge_candidate_state(current, existing)
        self.assertEqual(merged, existing)

    def test_changed_candidate_preserves_created_and_first_seen(self):
        existing = dict(self.candidate)
        existing["created_at"] = "2026-12-01T00:00:00Z"
        existing["lifecycle"] = dict(self.candidate["lifecycle"], first_seen_at="2026-12-01T00:00:00Z")
        current = dict(self.candidate)
        current["display_name"] = "owner/renamed"
        current["provenance"] = dict(self.candidate["provenance"], observed_at="2026-12-11T00:00:00Z")
        merged = merge_candidate_state(current, existing)
        self.assertEqual(merged["created_at"], "2026-12-01T00:00:00Z")
        self.assertEqual(merged["lifecycle"]["first_seen_at"], "2026-12-01T00:00:00Z")
        self.assertEqual(merged["lifecycle"]["last_seen_at"], "2026-12-11T00:00:00Z")

    def test_unavailable_candidate_records_unknown_scope_without_deleting_history(self):
        candidate = {
            "updated_at": "2026-12-10T00:00:00Z",
            "lifecycle": {
                "state": "active",
                "first_seen_at": "2026-12-01T00:00:00Z",
                "last_seen_at": "2026-12-09T00:00:00Z",
            },
        }
        marked = mark_candidate_unavailable(
            candidate,
            state="unavailable",
            reason="repository is absent from the current eligible public inventory (recent activity, visibility, archive, fork, or selection may have changed); exact cause is unknown",
            observed_at="2026-12-11T00:00:00Z",
        )
        self.assertEqual(marked["lifecycle"]["state"], "unavailable")
        self.assertEqual(marked["lifecycle"]["last_seen_at"], "2026-12-09T00:00:00Z")
        self.assertEqual(marked["updated_at"], "2026-12-11T00:00:00Z")

    def test_suspended_installation_reconciliation_keeps_candidate_history(self):
        candidate = {
            "display_name": "owner/repo",
            "provenance": {"installation_id": "77"},
            "lifecycle": {
                "state": "active",
                "first_seen_at": "2026-12-01T00:00:00Z",
                "last_seen_at": "2026-12-09T00:00:00Z",
            },
            "updated_at": "2026-12-10T00:00:00Z",
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            existing = root / "existing"
            output = root / "output"
            existing.mkdir()
            (existing / "123.json").write_text(json.dumps(candidate), encoding="utf-8")
            with patch("scripts.openstrategist_ingest.validate_json", return_value=candidate):
                results = reconcile_unseen_candidates(
                    existing, output, root, set(), set(), {77}
                )
            saved = json.loads((output / "123.json").read_text(encoding="utf-8"))
        self.assertEqual(results[0]["status"], "suspended")
        self.assertEqual(saved["lifecycle"]["state"], "suspended")
        self.assertEqual(saved["lifecycle"]["last_seen_at"], "2026-12-09T00:00:00Z")

    def test_unreadable_installation_marks_candidate_unavailable(self):
        candidate = {
            "display_name": "owner/repo",
            "provenance": {"installation_id": "77"},
            "lifecycle": {
                "state": "active",
                "first_seen_at": "2026-12-01T00:00:00Z",
                "last_seen_at": "2026-12-09T00:00:00Z",
            },
            "updated_at": "2026-12-10T00:00:00Z",
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            existing = root / "existing"
            output = root / "output"
            existing.mkdir()
            (existing / "123.json").write_text(json.dumps(candidate), encoding="utf-8")
            with patch("scripts.openstrategist_ingest.validate_json", return_value=candidate):
                results = reconcile_unseen_candidates(
                    existing, output, root, set(), {77}, set(), {77},
                    {77: "installation_inventory_pagination_limit_reached"},
                )
            saved = json.loads((output / "123.json").read_text(encoding="utf-8"))
        self.assertEqual(results[0]["status"], "unavailable")
        self.assertEqual(results[0]["failure_code"], "source_scope_unavailable")
        self.assertEqual(
            results[0]["failure_reason"],
            "source installation repository inventory unavailable (installation_inventory_pagination_limit_reached)",
        )
        self.assertEqual(saved["lifecycle"]["state"], "unavailable")
        self.assertEqual(
            saved["lifecycle"]["availability_reason"],
            "source installation repository inventory unavailable (installation_inventory_pagination_limit_reached)",
        )

    def test_permission_failure_marks_existing_candidate_unavailable(self):
        candidate = {
            "display_name": "owner/repo",
            "provenance": {"installation_id": "77"},
            "updated_at": "2026-12-10T00:00:00Z",
            "lifecycle": {
                "state": "active",
                "first_seen_at": "2026-12-01T00:00:00Z",
                "last_seen_at": "2026-12-09T00:00:00Z",
            },
        }
        results = [{
            "repository_id": 123,
            "status": "failed",
            "failure_code": "github_permission_denied",
            "coverage_gaps": 0,
        }]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            existing = root / "existing"
            output = root / "output"
            existing.mkdir()
            (existing / "123.json").write_text(json.dumps(candidate), encoding="utf-8")
            with patch("scripts.openstrategist_ingest.validate_json", return_value=candidate):
                mark_access_failures_unavailable(results, existing, output, root)
            saved = json.loads((output / "123.json").read_text(encoding="utf-8"))
        self.assertEqual(results[0]["status"], "unavailable")
        self.assertEqual(results[0]["failure_code"], "source_access_unavailable")
        self.assertEqual(saved["lifecycle"]["state"], "unavailable")

    def test_checkpoint_does_not_advance_for_same_bundle(self):
        bundle = {"bundle_id": "bundle-a", "project_id": "github-repository-123", "evidence": [{}, {}]}
        existing = {"bundle_id": "bundle-a", "last_changed_run_id": "old-run"}
        self.assertEqual(checkpoint_for(bundle, 123, "new-run", existing), existing)
        changed = checkpoint_for(dict(bundle, bundle_id="bundle-b"), 123, "new-run", existing)
        self.assertEqual(changed["last_changed_run_id"], "new-run")
        self.assertEqual(changed["bundle_id"], "bundle-b")


class SafeBundleFilenameTests(unittest.TestCase):
    def test_filename_is_portable_without_changing_logical_bundle_id(self):
        bundle_id = "github-bundle:sha256:" + "a" * 64
        filename = safe_bundle_filename(bundle_id)
        self.assertEqual(filename, "github-bundle-sha256-" + "a" * 64 + ".json")
        self.assertNotIn(":", filename)
        self.assertEqual(bundle_id, "github-bundle:sha256:" + "a" * 64)

    def test_filename_rejects_path_separators(self):
        with self.assertRaises(collection.CollectionError):
            safe_bundle_filename("../bundle")

class SafeFailureCodeTests(unittest.TestCase):
    def test_privacy_audit_is_run_before_destination_persistence(self):
        with patch.dict(os.environ, {
            "GATEWAY_APP_PRIVATE_KEY": "private-key",
            "GATEWAY_APP_ID": "app-id",
            "GH_TOKEN": "source-token",
            "GITHUB_TOKEN": "workflow-token",
            "ACTIONS_RUNTIME_TOKEN": "runtime-token",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "oidc-token",
        }, clear=True):
            with patch("scripts.openstrategist_ingest.subprocess.run") as run:
                audit_bundle_file(Path("/tmp/bundle.json"), Path("/tmp/openstrategist"))
        args, kwargs = run.call_args
        self.assertIn("audit_evidence_bundle.py", args[0][1])
        self.assertEqual(kwargs["check"], True)
        self.assertEqual(kwargs["capture_output"], True)
        self.assertEqual(kwargs["timeout"], 60)
        self.assertNotIn("GH_TOKEN", kwargs["env"])
        self.assertNotIn("GITHUB_TOKEN", kwargs["env"])
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY", kwargs["env"])
        self.assertNotIn("ACTIONS_RUNTIME_TOKEN", kwargs["env"])
        self.assertNotIn("ACTIONS_ID_TOKEN_REQUEST_TOKEN", kwargs["env"])

    def test_failure_messages_are_reduced_to_non_sensitive_codes(self):
        cases = [
            (collection.CollectionError("GitHub API rate limit exhausted (HTTP 403)"), "github_rate_limited"),
            (collection.CollectionError("GitHub API rejected the request (HTTP 404)"), "github_not_found_or_not_authorized"),
            (collection.CollectionError("source identity or public visibility changed"), "source_scope_changed"),
            (collection.CollectionError("Evidence Bundle privacy audit failed"), "evidence_privacy_audit_failed"),
            (TimeoutError("secret token value must not escape"), "collector_timeout"),
        ]
        for error, expected in cases:
            with self.subTest(error=type(error).__name__):
                self.assertEqual(safe_failure_code(error), expected)


class InboxSummaryTests(unittest.TestCase):
    def test_summary_is_sanitized_and_reports_counts(self):
        summary = {
            "run_id": "123",
            "run_attempt": "1",
            "discovered": 3,
            "selected": 2,
            "succeeded": 1,
            "failed": 1,
            "evidence_count": 8,
            "source_discovery": {
                "active_installations": 1,
                "eligible_installations": 0,
                "unavailable_installations": 1,
                "unavailable_installation_failure_codes": ["installation_inventory_pagination_limit_reached"],
            },
            "results": [
                {"repository_id": 11, "full_name": "owner/public-repo", "status": "collected", "evidence_count": 8, "coverage_gaps": 1},
                {"repository_id": 12, "full_name": "owner/other-repo", "status": "failed", "evidence_count": 0, "coverage_gaps": 0, "failure_code": "CollectionError", "failure_reason": "installation_inventory_pagination_limit_reached"},
            ],
        }
        rendered = markdown_summary(summary)
        self.assertIn("https://github.com/owner/public-repo", rendered)
        self.assertIn("Active App installations: 1", rendered)
        self.assertIn("Installation inventory failure codes: installation_inventory_pagination_limit_reached", rendered)
        self.assertIn("installation_inventory_pagination_limit_reached", rendered)
        self.assertIn("failed", rendered)
        self.assertNotIn("token", rendered.lower())
        self.assertNotIn("private-key", rendered.lower())


class OwnerPortfolioAllowlistTests(unittest.TestCase):
    def write_owner_scope(self, root: Path, *, manifest_owner_id: int = 6056661, policy_owner_id: int = 6056661):
        manifest_dir = root / "data" / "portfolio"
        policy_dir = root / "policies" / "autonomy" / "v1"
        manifest_dir.mkdir(parents=True)
        policy_dir.mkdir(parents=True)
        manifest = {
            "inventory_state": "complete",
            "owner": {"github_user_id": manifest_owner_id, "login": "mojtaba-arvin"},
            "repositories": [
                {
                    "repository_id": "1001", "full_name": "mojtaba-arvin/alpha",
                    "owner": {"github_user_id": 6056661, "login": "mojtaba-arvin"},
                    "access_scope": "owner", "visibility": "public", "archived": False,
                    "disabled": False, "lifecycle_state": "active", "eligible_for_collection": True,
                },
                {
                    "repository_id": "1005", "full_name": "mojtaba-arvin/unmapped-eligible",
                    "owner": {"github_user_id": 6056661, "login": "mojtaba-arvin"},
                    "access_scope": "owner", "visibility": "public", "archived": False,
                    "disabled": False, "lifecycle_state": "active", "eligible_for_collection": True,
                },
                {
                    "repository_id": "1002", "full_name": "mojtaba-arvin/private",
                    "owner": {"github_user_id": 6056661, "login": "mojtaba-arvin"},
                    "access_scope": "owner", "visibility": "private", "archived": False,
                    "disabled": False, "lifecycle_state": "active", "eligible_for_collection": True,
                },
                {
                    "repository_id": "1003", "full_name": "mojtaba-arvin/archived",
                    "owner": {"github_user_id": 6056661, "login": "mojtaba-arvin"},
                    "access_scope": "owner", "visibility": "public", "archived": True,
                    "disabled": False, "lifecycle_state": "active", "eligible_for_collection": True,
                },
                {
                    "repository_id": "1004", "full_name": "mojtaba-arvin/not-eligible",
                    "owner": {"github_user_id": 6056661, "login": "mojtaba-arvin"},
                    "access_scope": "owner", "visibility": "public", "archived": False,
                    "disabled": False, "lifecycle_state": "active", "eligible_for_collection": False,
                },
            ],
        }
        policy = {
            "status": "enabled",
            "owner": {"github_user_id": policy_owner_id, "login": "mojtaba-arvin"},
            "scope": {
                "repository_selection": "owner_owned", "allowlist": [], "denylist": [],
                "include_private": False, "include_archived": False, "require_verified_owner": True,
            },
            "operations": {"allowed": ["evidence.collect"]},
        }
        (manifest_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (policy_dir / "self-owned-pilot.json").write_text(json.dumps(policy), encoding="utf-8")

    def test_owner_policy_selects_only_public_active_eligible_owner_repositories(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_owner_scope(root)
            self.assertEqual(ingestion.owner_portfolio_repository_ids(root), {1001, 1005})

    def test_allowlist_and_denylist_narrow_the_owner_portfolio(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_owner_scope(root)
            policy_path = root / "policies" / "autonomy" / "v1" / "self-owned-pilot.json"
            policy = json.loads(policy_path.read_text(encoding="utf-8"))
            policy["scope"]["allowlist"] = ["mojtaba-arvin/alpha"]
            policy["scope"]["denylist"] = ["mojtaba-arvin/alpha"]
            policy_path.write_text(json.dumps(policy), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "no eligible source repositories"):
                ingestion.owner_portfolio_repository_ids(root)

    def test_owner_identity_mismatch_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_owner_scope(root, policy_owner_id=999)
            with self.assertRaisesRegex(ValueError, "does not match"):
                ingestion.owner_portfolio_repository_ids(root)

    def test_owner_portfolio_must_match_authenticated_gateway_requester(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_owner_scope(root)
            with self.assertRaisesRegex(ValueError, "does not match the trusted Gateway requester"):
                ingestion.owner_portfolio_repository_ids(
                    root, expected_owner_id=999, expected_owner_login="someone-else"
                )

    def test_incomplete_inventory_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_owner_scope(root)
            path = root / "data" / "portfolio" / "manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["inventory_state"] = "partial"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must be complete"):
                ingestion.owner_portfolio_repository_ids(root)

    def test_allowlisted_owner_portfolio_rejects_mismatched_authenticated_requester(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            collector = root / "collector"
            destination = root / "destination"
            self.write_owner_scope(destination)
            mapping_path = destination / "data" / "projects" / "collector-map.json"
            mapping_path.parent.mkdir(parents=True)
            mapping_path.write_text(json.dumps({"projects": []}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match the trusted Gateway requester"):
                ingestion.allowlisted_repository_ids(
                    collector, destination,
                    expected_owner_id=999,
                    expected_owner_login="someone-else",
                )

    def test_requested_source_batch_must_be_a_subset_not_the_full_portfolio(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            collector = root / "collector"
            destination = root / "destination"
            self.write_owner_scope(destination)
            mapping_path = destination / "data" / "projects" / "collector-map.json"
            mapping_path.parent.mkdir(parents=True)
            mapping = {
                "projects": [{"project_id": "project-alpha", "repository_ids": ["1001"]}]
            }
            mapping_path.write_text(json.dumps(mapping), encoding="utf-8")
            self.assertEqual(
                ingestion.allowlisted_repository_ids(
                    collector, destination,
                    expected_owner_id=6056661,
                    expected_owner_login="mojtaba-arvin",
                ),
                {1001, 1005},
            )


if __name__ == "__main__":
    unittest.main()
