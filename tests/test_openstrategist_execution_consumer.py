import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.consume_openstrategist_execution import (
    ConsumerError,
    PR_MERGE_TIMEOUT_SECONDS,
    COLLECTOR_RUN_TIMEOUT_SECONDS,
    DOWNSTREAM_TIMEOUT_MARGIN_SECONDS,
    OBSERVER_RUN_TIMEOUT_SECONDS,
    execution_record_timestamp,
    execution_records_match,
    downstream_run_timeout_seconds,
    find_existing_execution_record,
    find_execution_record_commit_sha,
    gh,
    select_existing_downstream_run,
    select_existing_workflow_run,
    validate_plan,
)


class ConsumerValidationTests(unittest.TestCase):
    def test_gh_accepts_empty_success_only_when_explicitly_allowed(self):
        completed = subprocess.CompletedProcess(["gh", "api"], 0, stdout="", stderr="")
        with patch("scripts.consume_openstrategist_execution.subprocess.run", return_value=completed):
            self.assertIsNone(
                gh(
                    ["repos/mojtaba-arvin/openstrategist/actions/workflows/example.yml/dispatches"],
                    Path("."),
                    {"ref": "main", "inputs": {}},
                    allow_empty=True,
                )
            )

    def test_gh_rejects_empty_response_without_explicit_opt_in(self):
        completed = subprocess.CompletedProcess(["gh", "api"], 0, stdout="", stderr="")
        with patch("scripts.consume_openstrategist_execution.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(ConsumerError, "github_api_empty_response"):
                gh(["repos/mojtaba-arvin/openstrategist/actions/runs/1"], Path("."))

    def test_gh_still_rejects_nonempty_malformed_json_when_empty_is_allowed(self):
        completed = subprocess.CompletedProcess(["gh", "api"], 0, stdout="<html>not json</html>", stderr="")
        with patch("scripts.consume_openstrategist_execution.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(ConsumerError, "github_api_invalid_json"):
                gh(["repos/mojtaba-arvin/openstrategist/actions/workflows/example.yml/dispatches"],
                   Path("."), {"ref": "main"}, allow_empty=True)

    def test_gh_preserves_nonzero_api_failure(self):
        completed = subprocess.CompletedProcess(["gh", "api"], 1, stdout="", stderr="permission denied")
        with patch("scripts.consume_openstrategist_execution.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(ConsumerError, "github_api_failed"):
                gh(["repos/mojtaba-arvin/openstrategist/actions/workflows/example.yml/dispatches"],
                   Path("."), {"ref": "main"}, allow_empty=True)

    def test_gh_parses_json_responses_normally(self):
        completed = subprocess.CompletedProcess(["gh", "api"], 0, stdout='{"workflow_runs":[]}', stderr="")
        with patch("scripts.consume_openstrategist_execution.subprocess.run", return_value=completed):
            self.assertEqual(
                gh(["repos/mojtaba-arvin/openstrategist/actions/runs"], Path(".")),
                {"workflow_runs": []},
            )

    def test_execution_record_timestamp_uses_downstream_dispatch_created_at(self):
        created_at = "2026-12-25T05:30:01Z"
        self.assertEqual(execution_record_timestamp({"created_at": created_at}, "fallback"), created_at)

    def test_execution_record_timestamp_fails_closed_when_run_timestamp_is_missing_or_invalid(self):
        with self.assertRaisesRegex(ConsumerError, "downstream_created_at_missing"):
            execution_record_timestamp({}, "fallback")
        with self.assertRaisesRegex(ConsumerError, "downstream_created_at_invalid"):
            execution_record_timestamp({"created_at": "not-a-timestamp"}, "fallback")

    def test_execution_record_timestamp_uses_fallback_only_when_no_run_was_dispatched(self):
        self.assertEqual(execution_record_timestamp(None, "2026-12-25T05:30:00Z"), "2026-12-25T05:30:00Z")

    def test_execution_record_pr_wait_allows_policy_checks_to_finish_within_job_timeout(self):
        self.assertGreater(PR_MERGE_TIMEOUT_SECONDS, 20 * 60)
        self.assertLess(PR_MERGE_TIMEOUT_SECONDS, 90 * 60)

    def test_collector_and_observer_wait_budgets_cover_their_workflow_timeouts(self):
        self.assertEqual(COLLECTOR_RUN_TIMEOUT_SECONDS, 21 * 60)
        self.assertEqual(OBSERVER_RUN_TIMEOUT_SECONDS, 21 * 60)

    def test_downstream_wait_budget_tracks_target_process_job_timeout_with_margin(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workflow = root / ".github/workflows/openstrategist-evidence-processing.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_text(
                "jobs:\n"
                "  process:\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 60\n"
                "  persist-ledger:\n"
                "    timeout-minutes: 10\n",
                encoding="utf-8",
            )
            self.assertEqual(
                downstream_run_timeout_seconds(root),
                60 * 60 + DOWNSTREAM_TIMEOUT_MARGIN_SECONDS,
            )

    def test_downstream_wait_budget_fails_closed_when_process_timeout_is_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workflow = root / ".github/workflows/openstrategist-evidence-processing.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_text("jobs:\n  process:\n    runs-on: ubuntu-latest\n", encoding="utf-8")
            with self.assertRaisesRegex(ConsumerError, "downstream_workflow_timeout_missing"):
                downstream_run_timeout_seconds(root)

    def plan(self, disposition="denied"):
        return {
            "schema_version": "1.1",
            "execution_id": "execution:sha256:" + "a" * 64,
            "decision_id": "decision-current",
            "proposal_id": "proposal-current",
            "action": "workflow.dispatch",
            "repository": {
                "id": 1484734686,
                "full_name": "mojtaba-arvin/openstrategist",
                "owner_id": 6056661,
            },
            "actor": {"id": 6056661, "login": "mojtaba-arvin"},
            "base_sha": "b" * 40,
            "disposition": disposition,
            "decision": {"allowed": disposition != "denied", "reason": "measurement_window_expired"},
            "route": "none" if disposition == "denied" else "gateway",
            "gateway_request": None,
            "audit": {"gateway_request_id": "preflight-12345678", "repository_id": 1484734686},
        }

    def test_denied_plan_has_no_route_or_request(self):
        self.assertEqual(validate_plan(self.plan(), None, "preflight-12345678", "b" * 40), "denied")

    def test_denied_plan_without_decision_record_id_is_still_recordable(self):
        plan = self.plan()
        plan["decision_id"] = None
        self.assertEqual(validate_plan(plan, None, "preflight-12345678", "b" * 40), "denied")

    def test_denied_plan_with_request_is_rejected(self):
        plan = self.plan()
        plan["gateway_request"] = {}
        with self.assertRaises(ConsumerError):
            validate_plan(plan, {"request": {}}, "preflight-12345678", "b" * 40)

    def test_wrong_request_id_is_rejected(self):
        with self.assertRaises(ConsumerError):
            validate_plan(self.plan(), None, "other-request-123456", "b" * 40)

    def test_wrong_repository_is_rejected(self):
        plan = self.plan()
        plan["repository"]["id"] = 1
        with self.assertRaises(ConsumerError):
            validate_plan(plan, None, "preflight-12345678", "b" * 40)

    def test_existing_downstream_run_is_reused_without_a_second_dispatch(self):
        run = {
            "path": ".github/workflows/openstrategist-evidence-processing.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": "b" * 40,
            "display_title": "OpenStrategist evidence processing / downstream-12345678 / nonce",
        }
        self.assertEqual(select_existing_downstream_run([run], "downstream-12345678", "b" * 40), run)

    def test_missing_downstream_run_allows_first_dispatch(self):
        self.assertIsNone(select_existing_downstream_run([], "downstream-12345678", "b" * 40))

    def test_reused_downstream_request_id_with_different_sha_fails_closed(self):
        run = {
            "path": ".github/workflows/openstrategist-evidence-processing.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": "c" * 40,
            "display_title": "OpenStrategist evidence processing / downstream-12345678 / nonce",
        }
        with self.assertRaises(ConsumerError):
            select_existing_downstream_run([run], "downstream-12345678", "b" * 40)

    def test_ambiguous_downstream_request_id_fails_closed(self):
        run = {
            "path": ".github/workflows/openstrategist-evidence-processing.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": "b" * 40,
            "display_title": "OpenStrategist evidence processing / downstream-12345678 / nonce",
        }
        with self.assertRaises(ConsumerError):
            select_existing_downstream_run([run, dict(run)], "downstream-12345678", "b" * 40)

    def test_existing_execution_record_is_reused_for_idempotent_readback(self):
        execution_id = "execution:sha256:" + "a" * 64
        existing = {
            "execution_id": execution_id,
            "request_id": "preflight-12345678",
            "disposition": "not_executed",
            "recorded_at": "2026-12-18T05:00:00Z",
            "record_digest": "b" * 64,
        }
        ledger = {"records": [existing]}
        found = find_existing_execution_record(ledger, execution_id)
        expected = dict(existing, recorded_at="2026-12-18T05:10:00Z", record_digest="c" * 64)
        self.assertEqual(found, existing)
        self.assertTrue(execution_records_match(found, expected))

    def test_execution_record_timestamp_is_volatile_for_replay(self):
        execution_id = "execution:sha256:" + "a" * 64
        existing = {
            "execution_id": execution_id,
            "disposition": "not_executed",
            "timestamp": "2026-12-19T16:47:17Z",
            "record_digest": "b" * 64,
        }
        retry = dict(existing, timestamp="2026-12-21T07:32:36Z", record_digest="c" * 64)
        self.assertTrue(execution_records_match(existing, retry))

    def test_existing_execution_record_conflict_fails_closed(self):
        execution_id = "execution:sha256:" + "a" * 64
        existing = {"execution_id": execution_id, "disposition": "not_executed"}
        expected = {"execution_id": execution_id, "disposition": "executed"}
        self.assertFalse(execution_records_match(existing, expected))

    def test_execution_record_commit_lookup_accepts_pr_number_suffix(self):
        execution_id = "execution:sha256:" + "a" * 64
        commits = [
            {"sha": "c" * 40, "commit": {"message": "feat(execution): record gateway execution outcome (#305)"}},
            {"sha": "d" * 40, "commit": {"message": "feat(execution): record gateway execution outcome (#293)"}},
        ]
        first = {"files": [{"filename": "data/executions/ledger.json", "patch": "+ " + execution_id}]}
        second = {"files": [{"filename": "data/executions/ledger.json", "patch": "+ execution:sha256:" + "b" * 64}]}
        with patch("scripts.consume_openstrategist_execution.gh", side_effect=[commits, first, second]):
            self.assertEqual(find_execution_record_commit_sha(execution_id, Path(".")), "c" * 40)

    def test_duplicate_execution_ids_fail_closed(self):
        execution_id = "execution:sha256:" + "a" * 64
        ledger = {"records": [{"execution_id": execution_id}, {"execution_id": execution_id}]}
        with self.assertRaises(ConsumerError):
            find_existing_execution_record(ledger, execution_id)

    def test_missing_execution_record_returns_none(self):
        self.assertIsNone(find_existing_execution_record({"records": []}, "execution:sha256:" + "a" * 64))

    def authorized_plan(self, workflow, inputs):
        plan = self.plan("authorized_pending_execution")
        plan["gateway_request"] = {
            "request_id": "downstream-12345678",
            "operation": "workflow.dispatch",
            "target": {"repository": "mojtaba-arvin/openstrategist"},
            "params": {
                "workflow": workflow,
                "ref": "main",
                "request_id_input": "gateway_request_id",
                "inputs": inputs,
            },
        }
        plan["_plan_sha256"] = "f" * 64
        request = {
            "execution_id": plan["execution_id"],
            "plan_sha256": "f" * 64,
            "request": plan["gateway_request"],
        }
        return plan, request

    def test_authorized_collector_request_accepts_only_bounded_mapping_inputs(self):
        plan, request = self.authorized_plan(
            ".github/workflows/collect-github-evidence.yml",
            {"mapping_path": "data/projects/collector-map.json", "max_pages_per_endpoint": "1"},
        )
        self.assertEqual(validate_plan(plan, request, "preflight-12345678", "b" * 40), "authorized")

    def test_collector_request_rejects_unapproved_mapping_or_extra_inputs(self):
        for inputs in (
            {"mapping_path": "data/other-map.json", "max_pages_per_endpoint": "1"},
            {"mapping_path": "data/projects/collector-map.json", "max_pages_per_endpoint": "1", "extra": "true"},
        ):
            plan, request = self.authorized_plan(".github/workflows/collect-github-evidence.yml", inputs)
            with self.assertRaises(ConsumerError):
                validate_plan(plan, request, "preflight-12345678", "b" * 40)

    def test_collector_request_rejects_page_limit_outside_one_to_ten(self):
        plan, request = self.authorized_plan(
            ".github/workflows/collect-github-evidence.yml",
            {"mapping_path": "data/projects/collector-map.json", "max_pages_per_endpoint": "11"},
        )
        with self.assertRaises(ConsumerError):
            validate_plan(plan, request, "preflight-12345678", "b" * 40)

    def test_existing_collector_run_is_reused_and_sha_bound(self):
        run = {
            "path": ".github/workflows/collect-github-evidence.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": "b" * 40,
            "display_title": "Collect GitHub evidence / downstream-12345678",
        }
        self.assertEqual(
            select_existing_workflow_run([run], "downstream-12345678", "b" * 40,
                                          ".github/workflows/collect-github-evidence.yml"),
            run,
        )
        with self.assertRaises(ConsumerError):
            select_existing_workflow_run([run], "downstream-12345678", "c" * 40,
                                          ".github/workflows/collect-github-evidence.yml")


if __name__ == "__main__":
    unittest.main()
