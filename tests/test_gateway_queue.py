from __future__ import annotations
import ast
import os
import hashlib, json, tempfile, unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
from gateway.queue_config import queue_max_batch, dispatch_max_workers
from scripts.process_gateway_queue import QueueAPIError, handle_queue_api_error, parse_marker, render, epoch, validation_environment, is_gateway_request_issue, next_page_path, parse_result, matching_results, terminal_record, lease_run_action, is_exact_queue_run, parse_actions_run_id, MAX_BATCH, queue_batch_slot_disposition, lease_minutes_for_parallel_batch, admitted_gateway_revision, reserve_target_repository, idempotency_scope_for_request, dispatch_is_authorized, queue_attempt_state, validate_batch_authorization, quarantine_request, finalize_duplicate_request, manual_review_report, METRICS, api, api_with_workflow_job_token, index_manual_review, comment_scan_group, targeted_reconciliation_issue, has_reconciliation_label, should_run_manual_review_diagnosis, graphql_comment_batch, load_issue_comments, close_terminal_issue, is_serialized_inbox_self_dispatch, orphan_inbox_diagnosis, correlated_preview_run, render_inbox_diagnosis, workflow_run_pages, repository_queued_run_inventory, repository_queued_run_report, queue_continuation_decision, next_scheduled_queue_scan, queue_lag_warning, queue_lag_summary_lines, write_queue_step_summary, queue_decision_record, runner_state_snapshot, queue_workflow_state, classify_queued_workflow_run, verified_result_comments_for_record, is_exact_apply_run, is_exact_legacy_apply_run, is_exact_preview_run, payload_targets_repository, recovery_dispatch_action, requeue_failed_dispatch, inspect_preview_run, inspect_legacy_apply_run, is_exact_legacy_recovery_apply_run, legacy_gh022_payload_matches, merge_queue_marker_history, restore_retry_admission_record, reconcile_terminal_result_after_marker_conflict, preview_only_marker_conflict_candidate, resolve_preview_only_marker_conflict, should_load_issue_comments, bounded_pages, inventory_issue_indexes, MAX_INVENTORY_PAGES, request_identity_mismatch_fields, MAX_RECOVERY_RECONCILE_PAGES, MAX_RECOVERY_RECONCILE_ISSUES, MAX_RECOVERY_DISPATCHING_RECORDS, MAX_TERMINAL_RECOVERY_PAGES, MAX_TERMINAL_RECOVERY_ISSUES

class RepositoryQueuedRunInventoryCredentialTests(unittest.TestCase):
    def test_repository_inventory_uses_repo_scoped_workflow_job_token(self):
        from unittest.mock import patch

        def fake_api(token, method, path, payload=None):
            self.assertEqual(os.environ.get("GATEWAY_FORCE_JOB_TOKEN_ACTIONS_READ"), "true")
            return {"workflow_runs": [], "total_count": 0}, {}

        with patch.dict(os.environ, {
            "GATEWAY_ACTIONS_READ_TOKEN": "app-actions-read-token",
            "GATEWAY_REPOSITORY_ID": "12345",
            "GITHUB_REPOSITORY": "owner/repo",
        }), patch("scripts.process_gateway_queue.api", side_effect=fake_api) as api_call:
            result = repository_queued_run_inventory("workflow-job-token", "owner", "repo", now=2_000_000_000)

        self.assertTrue(result["available"])
        self.assertEqual(result["credential_kind"], "workflow_job_token")
        api_call.assert_called_once_with(
            "workflow-job-token", "GET",
            "/repos/owner/repo/actions/runs?status=queued&per_page=100", None,
        )

    def test_repository_inventory_classifies_permission_denial_without_exposing_raw_body(self):
        from unittest.mock import patch

        error = QueueAPIError(403, {"x-accepted-github-permissions": "actions=read"}, "Resource not accessible by integration")
        with patch("scripts.process_gateway_queue.api", side_effect=error):
            result = repository_queued_run_inventory("workflow-job-token", "owner", "repo", now=2_000_000_000)

        self.assertFalse(result["available"])
        self.assertEqual(result["error_code"], "APP_PERMISSION_DENIED")
        self.assertEqual(result["credential_kind"], "workflow_job_token")
        self.assertEqual(result["accepted_permissions"], "actions=read")
        self.assertNotIn("Resource not accessible by integration", str(result))


class RequestIdentityMismatchDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.request = SimpleNamespace(
            request_id="gateway-identity-test",
            repository="mojtaba-arvin/example-repo",
        )
        self.record = {
            "request_id": "gateway-identity-test",
            "request_digest": "a" * 64,
            "repository": "mojtaba-arvin/example-repo",
        }

    def test_matching_admission_identity_has_no_mismatches(self):
        self.assertEqual(
            request_identity_mismatch_fields(self.request, "a" * 64, self.record),
            [],
        )

    def test_reports_only_changed_request_body_digest(self):
        self.assertEqual(
            request_identity_mismatch_fields(self.request, "b" * 64, self.record),
            ["request_digest"],
        )

    def test_reports_request_id_and_target_repository_independently(self):
        changed = SimpleNamespace(
            request_id="different-request",
            repository="mojtaba-arvin/other-repo",
        )
        self.assertEqual(
            request_identity_mismatch_fields(changed, "a" * 64, self.record),
            ["request_id", "repository"],
        )


class QueueWakeupObservabilityTests(unittest.TestCase):
    def test_rate_limit_error_writes_safe_summary_and_empty_dispatch_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "github-output"
            summary_path = Path(directory) / "step-summary"
            headers = {
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(epoch("2026-12-16T06:18:00Z")),
                "x-ratelimit-resource": "core",
            }
            error = QueueAPIError(403, headers, "API rate limit exceeded")
            with patch.dict(os.environ, {
                "GITHUB_OUTPUT": str(output_path),
                "GITHUB_STEP_SUMMARY": str(summary_path),
            }):
                self.assertEqual(handle_queue_api_error(error), 0)
            output = output_path.read_text(encoding="utf-8")
            summary = summary_path.read_text(encoding="utf-8")
            self.assertIn("queue=[]", output)
            self.assertIn("rate_limit_deferred=true", output)
            self.assertIn("rate_limit_retry_at=", output)
            self.assertIn("x-ratelimit-remaining", output)
            self.assertIn("Gateway queue scan deferred by explicit GitHub rate limit", summary)
            self.assertIn("Retry at (UTC):", summary)
            self.assertNotIn("API rate limit exceeded", summary)

    def test_permission_denied_queue_api_error_remains_terminal(self):
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "github-output"
            summary_path = Path(directory) / "step-summary"
            error = QueueAPIError(403, {}, "Resource not accessible by integration")
            with patch.dict(os.environ, {
                "GITHUB_OUTPUT": str(output_path),
                "GITHUB_STEP_SUMMARY": str(summary_path),
            }):
                self.assertEqual(handle_queue_api_error(error), 1)
            self.assertFalse(output_path.exists())
            self.assertFalse(summary_path.exists())

    def test_queue_lag_warning_is_thresholded_and_does_not_recommend_serialization_bypass(self):
        self.assertIsNone(queue_lag_warning(None))
        self.assertIsNone(queue_lag_warning(899))
        warning=queue_lag_warning(900)
        self.assertIn("waited 900s",warning)
        self.assertIn("runner_state",warning)
        self.assertIn("do not bypass target serialization",warning)

    def test_queue_lag_summary_lines_do_not_mutate_drain_summary(self):
        summary = ["Issue #123: scheduled Apply attempt 1."]
        warning = queue_lag_warning(900)

        lines = queue_lag_summary_lines(warning)

        self.assertEqual(summary, ["Issue #123: scheduled Apply attempt 1."])
        self.assertIn("## Queue lag alert", lines)
        self.assertIn(warning, "\\n".join(lines))

    def test_step_summary_contains_both_selected_requests_and_queue_lag_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            summary_path = Path(directory) / "step-summary.md"
            selected_summary = ["Issue #123: scheduled Apply attempt 1."]
            warning = queue_lag_warning(900)
            report = [
                "# Gateway queue drain",
                "",
                *("- " + item for item in selected_summary),
                "",
                *queue_lag_summary_lines(warning),
            ]

            with patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary_path)}):
                write_queue_step_summary(report)

            self.assertEqual(selected_summary, ["Issue #123: scheduled Apply attempt 1."])
            rendered = summary_path.read_text(encoding="utf-8")
            self.assertIn("Issue #123: scheduled Apply attempt 1.", rendered)
            self.assertIn("## Queue lag alert", rendered)
            self.assertIn(warning, rendered)

    def test_main_renders_lag_alert_without_shadowing_summary_list(self):
        source = Path(__file__).resolve().parents[1] / "scripts/process_gateway_queue.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        main = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "main"
        )
        calls = [
            node for node in ast.walk(main)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "queue_lag_summary_lines"
        ]
        self.assertEqual(len(calls), 1)
        write_calls = [
            node for node in ast.walk(main)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "write_queue_step_summary"
        ]
        self.assertEqual(len(write_calls), 1)
        report_assignments = [
            node for node in ast.walk(main)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "report" for target in node.targets)
        ]
        self.assertTrue(any(
            any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id == "queue_lag_summary_lines" for call in ast.walk(node.value))
            for node in report_assignments
        ))
        context_targets = [
            item.optional_vars.id
            for node in ast.walk(main)
            if isinstance(node, ast.With)
            for item in node.items
            if isinstance(item.optional_vars, ast.Name)
        ]
        self.assertNotIn("summary", context_targets)

    def test_main_initializes_lag_warning_before_metrics_serialization(self):
        source = Path(__file__).resolve().parents[1] / "scripts/process_gateway_queue.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        main = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "main"
        )

        def assignment_line(name):
            matches = [
                node.lineno for node in ast.walk(main)
                if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
            ]
            self.assertEqual(len(matches), 1)
            return matches[0]

        self.assertLess(assignment_line("lag_warning"), assignment_line("metrics"))

    def test_main_initializes_reconciliation_metrics_before_step_summary_rendering(self):
        source = Path(__file__).resolve().parents[1] / "scripts/process_gateway_queue.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        main = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "main"
        )
        assignment_lines = [
            node.lineno for node in ast.walk(main)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "reconciliation_metrics"
                    for target in node.targets)
        ]
        self.assertEqual(len(assignment_lines), 1)
        summary_lines = [
            node.lineno for node in ast.walk(main)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "report"
                    for target in node.targets)
        ]
        self.assertTrue(summary_lines)
        self.assertLess(assignment_lines[0], min(summary_lines))

    def test_next_scheduled_queue_scan_reports_the_next_configured_utc_boundary(self):
        self.assertEqual(next_scheduled_queue_scan(epoch("2026-12-15T15:37:42Z")), "2026-12-15T15:42:00Z")
        self.assertEqual(next_scheduled_queue_scan(epoch("2026-12-15T15:42:00Z")), "2026-12-15T15:43:00Z")
        self.assertEqual(next_scheduled_queue_scan(epoch("2026-12-15T15:59:59Z")), "2026-12-15T16:02:00Z")

    def test_active_queue_schedule_uses_non_round_minute_offset(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn('    - cron: "2-59/5 * * * *"', workflow)
        self.assertIn('    - cron: "13,43 * * * *"', workflow)

    def test_stale_queued_run_classifier_requires_terminal_source_or_missing_branch(self):
        self.assertEqual(classify_queued_workflow_run(
            3600,"issue_comment",[{"state":"closed"}],[],None,[]),"stale_candidate")
        self.assertEqual(classify_queued_workflow_run(
            3600,"issue_comment",[{"state":"open"}],[],None,[]),"active")
        self.assertEqual(classify_queued_workflow_run(
            3600,"pull_request",[],[],False,[]),"stale_candidate")
        self.assertEqual(classify_queued_workflow_run(
            3600,"pull_request",[],[],None,[]),"ambiguous")
        self.assertEqual(classify_queued_workflow_run(
            3600,"workflow_dispatch",[{"state":"closed"}],[],None,[{"number":6710,"state":"open"}]),
            "manual_review_required")
        self.assertEqual(classify_queued_workflow_run(
            3600,"workflow_dispatch",[{"state":"closed"}],[],None,[{"number":6710,"state":"closed"}]),
            "stale_candidate")
        self.assertEqual(classify_queued_workflow_run(
            3600,"workflow_dispatch",[{"state":"closed"}],[],None,[
                {"number":6710,"state":"closed"},{"number":6711,"state":"closed"},
            ]),"manual_review_required")
        self.assertEqual(classify_queued_workflow_run(
            30,"workflow_dispatch",[],[],None,[]),"recent_queue_wait")

    def test_queue_workflow_state_includes_bounded_repository_queue_inventory(self):
        payloads = [
            {"total_count": 3, "workflow_runs": [
                {"status": "queued"}, {"status": "in_progress"}, {"status": "completed"},
            ]},
            {"total_count": 2, "workflow_runs": [
                {"status": "queued"}, {"status": "waiting"},
            ]},
            {"total_count": 1, "workflow_runs": [
                {"id": 9001,"name":"PR gate","event":"pull_request","head_branch":"fix/example",
                 "display_title":"fix(example): add feature","created_at":"2026-12-15T15:40:00Z"},
            ]},
        ]
        now=epoch("2026-12-15T15:40:30Z")
        with patch("scripts.process_gateway_queue.api", side_effect=[(payload,{}) for payload in payloads]) as request:
            state=queue_workflow_state("token","mojtaba-arvin","github-agent-gateway",now)
        repository_state=state["repository_queued_runs"]
        self.assertEqual(request.call_count,3)
        self.assertEqual(repository_state["oldest_queued_run_id"],9001)
        self.assertEqual(repository_state["oldest_queued_age_seconds"],30)
        self.assertEqual(repository_state["inventory"][0]["classification"],"recent_queue_wait")
        self.assertEqual(repository_state["inventory_limit"],10)
        self.assertEqual(repository_state["source_lookup_limit"],3)

    def test_active_queue_skips_report_only_workflow_inventory_reads(self):
        with patch("scripts.process_gateway_queue.api") as request:
            state=queue_workflow_state(
                "token","mojtaba-arvin","github-agent-gateway",now=2_000_000_000,
                include_inventory=False,
            )
        request.assert_not_called()
        for key in ("queue","recovery","repository_queued_runs"):
            self.assertFalse(state[key]["available"])
            self.assertTrue(state[key]["not_requested"])
        report=repository_queued_run_report(state["repository_queued_runs"])
        self.assertIn("Not sampled on the active-queue hot path", " ".join(report))

    def test_repository_queued_run_inventory_paginates_before_reporting_oldest(self):
        now=epoch("2026-12-18T18:00:00Z")
        first={"total_count":3,"workflow_runs":[
            {"id":9001,"name":"Gateway Issue Inbox preview / first","event":"issues","head_branch":"main",
             "created_at":"2026-12-18T17:59:50Z"},
            {"id":9002,"name":"Gateway Issue Inbox preview / second","event":"issues","head_branch":"main",
             "created_at":"2026-12-18T17:59:40Z"},
        ]}
        second={"total_count":3,"workflow_runs":[
            {"id":9003,"name":"Gateway Issue Inbox preview / oldest","event":"issues","head_branch":"main",
             "created_at":"2026-12-18T17:56:00Z"},
        ]}
        link={"link":'<https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/actions/runs?status=queued&per_page=100&page=2>; rel="next"'}
        empty={"total_count":0,"workflow_runs":[]}
        with patch("scripts.process_gateway_queue.api",side_effect=[
            (empty,{}),(empty,{}),(first,link),(second,{})
        ]) as request:
            state=queue_workflow_state("token","mojtaba-arvin","github-agent-gateway",now)
        inventory=state["repository_queued_runs"]
        self.assertEqual(request.call_count,4)
        self.assertEqual(inventory["observed_runs"],3)
        self.assertEqual(inventory["total_count"],3)
        self.assertFalse(inventory["sample_limited"])
        self.assertTrue(inventory["pagination_complete"])
        self.assertEqual(inventory["pages_observed"],2)
        self.assertEqual(inventory["oldest_queued_run_id"],9003)
        self.assertEqual(inventory["oldest_queued_age_seconds"],240)

    def test_oldest_queued_request_order_uses_admission_time_before_manual_review(self):
        from scripts.process_gateway_queue import queue_issue_order_key
        issues=[
            {"number":11,"state":"open","created_at":"2026-12-18T15:00:00Z"},
            {"number":12,"state":"open","created_at":"2026-12-18T15:05:00Z"},
            {"number":13,"state":"open","created_at":"2026-12-18T14:00:00Z"},
            {"number":14,"state":"closed","created_at":"2026-12-18T13:00:00Z"},
        ]
        comments={
            11:[{"user":{"login":"github-actions[bot]"},"body":render({"status":"queued","queued_at":"2026-12-18T15:10:00Z"})}],
            12:[{"user":{"login":"github-actions[bot]"},"body":render({"status":"queued","queued_at":"2026-12-18T15:06:00Z"})}],
            13:[{"user":{"login":"github-actions[bot]"},"body":render({"status":"manual_review","queued_at":"2026-12-18T14:00:00Z"})}],
            14:[{"user":{"login":"github-actions[bot]"},"body":render({"status":"queued","queued_at":"2026-12-18T13:00:00Z"})}],
        }
        ordered=sorted(issues,key=lambda item:queue_issue_order_key(item,comments))
        self.assertEqual([item["number"] for item in ordered[:2]],[12,11])
        self.assertCountEqual([item["number"] for item in ordered[2:]],[13,14])

    def test_durable_queue_issue_inventory_reads_every_linked_page(self):
        from scripts.process_gateway_queue import pages
        repository="mojtaba-arvin/github-agent-gateway"
        first=[{"number":10},{"number":11}]
        second=[{"number":12}]
        link={"link":'<https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/issues?state=open&labels=gateway-request&per_page=100&page=2>; rel="next"'}
        with patch("scripts.process_gateway_queue.api",side_effect=[(first,link),(second,{})]) as request:
            issues=pages("token","/repos/mojtaba-arvin/github-agent-gateway/issues?state=open&labels=gateway-request&per_page=100",repository,"1485549376")
        self.assertEqual([item["number"] for item in issues],[10,11,12])
        self.assertEqual(request.call_count,2)

class BoundedRecoveryInventoryTests(unittest.TestCase):
    def test_bounded_pages_returns_incomplete_when_page_budget_is_exhausted(self):
        repository="mojtaba-arvin/github-agent-gateway"
        first=[{"number":10},{"number":11}]
        link={"link":'<https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/issues?per_page=50&page=2>; rel="next"'}
        with patch("scripts.process_gateway_queue.api",return_value=(first,link)) as request:
            items,complete=bounded_pages(
                "token","/repos/mojtaba-arvin/github-agent-gateway/issues?per_page=50",
                repository,"1485549376",max_pages=1,max_records=50
            )
        self.assertEqual([item["number"] for item in items],[10,11])
        self.assertFalse(complete)
        request.assert_called_once()

    def test_bounded_pages_returns_complete_when_inventory_ends(self):
        repository="mojtaba-arvin/github-agent-gateway"
        with patch("scripts.process_gateway_queue.api",return_value=([{"number":10}],{})) as request:
            items,complete=bounded_pages(
                "token","/repos/mojtaba-arvin/github-agent-gateway/issues?per_page=50",
                repository,"1485549376",max_pages=2,max_records=50
            )
        self.assertEqual(len(items),1)
        self.assertTrue(complete)
        request.assert_called_once()

    def test_recovery_only_has_explicit_inventory_and_dispatching_record_caps(self):
        self.assertEqual(MAX_RECOVERY_RECONCILE_PAGES,2)
        self.assertEqual(MAX_RECOVERY_RECONCILE_ISSUES,100)
        self.assertEqual(MAX_RECOVERY_DISPATCHING_RECORDS,20)

    def test_inventory_issue_indexes_preserves_bounded_completeness(self):
        repository="mojtaba-arvin/github-agent-gateway"
        responses=[
            ([{"number":1}],True),
            ([{"number":2}],True),
            ([{"number":2}],False),
            ([{"number":3}],True),
        ]
        with patch("scripts.process_gateway_queue.bounded_pages",side_effect=responses) as request:
            queue,review,metadata=inventory_issue_indexes(
                "token","mojtaba-arvin","github-agent-gateway",repository,"1485549376"
            )
        self.assertEqual([item["number"] for item in queue],[1])
        self.assertEqual(metadata["manual_review_indexed_issues"],2)
        self.assertFalse(metadata["complete"])
        self.assertEqual(metadata["truncated_indexes"],["review:gateway-manual-review"])
        self.assertEqual(request.call_count,4)
        for call in request.call_args_list:
            self.assertEqual(call.kwargs["max_pages"],MAX_INVENTORY_PAGES)
            self.assertEqual(call.kwargs["max_records"],1000)

    def test_terminal_recovery_pagination_covers_more_than_ten_pages(self):
        from scripts.process_gateway_queue import pages

        repository="mojtaba-arvin/github-agent-gateway"
        payloads=[]
        for page in range(1,13):
            headers={}
            if page<12:
                headers={"link":f'<https://api.github.com/repos/{repository}/issues?state=closed&labels=gateway-request&per_page=100&page={page+1}>; rel="next"'}
            payloads.append(([{"number":page}],headers))
        with patch("scripts.process_gateway_queue.api",side_effect=payloads) as request:
            items=pages(
                "token",
                f"/repos/{repository}/issues?state=closed&labels=gateway-request&per_page=100",
                repository,"1485549376",
                max_pages=MAX_TERMINAL_RECOVERY_PAGES,
                max_records=MAX_TERMINAL_RECOVERY_ISSUES
            )
        self.assertEqual(len(items),12)
        self.assertEqual(request.call_count,12)
        self.assertGreaterEqual(MAX_TERMINAL_RECOVERY_PAGES,12)
        self.assertGreaterEqual(MAX_TERMINAL_RECOVERY_ISSUES,1160)

    def test_pages_fail_closed_when_terminal_recovery_record_budget_is_exceeded(self):
        from scripts.process_gateway_queue import pages

        repository="mojtaba-arvin/github-agent-gateway"
        with patch("scripts.process_gateway_queue.api",return_value=([{"number":1},{"number":2}],{})):
            with self.assertRaisesRegex(ValueError,"1-record safety limit"):
                pages(
                    "token",
                    f"/repos/{repository}/issues?state=closed&labels=gateway-request&per_page=100",
                    repository,"1485549376",
                    max_pages=MAX_TERMINAL_RECOVERY_PAGES,
                    max_records=1
                )

    def test_main_uses_expanded_bound_only_for_terminal_recovery(self):
        source=Path(__file__).resolve().parents[1] / "scripts/process_gateway_queue.py"
        content=source.read_text(encoding="utf-8")
        self.assertIn('elif scan_mode=="terminal_recovery":',content)
        self.assertIn("max_pages=MAX_TERMINAL_RECOVERY_PAGES",content)
        self.assertIn("max_records=MAX_TERMINAL_RECOVERY_ISSUES",content)
        self.assertIn("combined_scan_limit=MAX_TERMINAL_RECOVERY_ISSUES if scan_mode==\"terminal_recovery\" else MAX_INVENTORY_TOTAL_ISSUES if scan_mode==\"inventory_only\" else MAX_ISSUES",content)
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('if scan_mode=="recovery_only":\n                if recovery_dispatching_seen>=MAX_RECOVERY_DISPATCHING_RECORDS:',source)
        self.assertIn("unobserved queue records are explicitly deferred",source)
        self.assertIn("additional dispatching records",source)


    def test_due_queue_continuation_is_dispatched_even_when_recovery_runner_is_queued(self):
        admitted = [{"issue_number": 6422, "self_dispatches_inbox": False}]
        decision = queue_continuation_decision(admitted, "success", recovery_job_status="queued")
        self.assertTrue(decision["dispatch"])
        self.assertEqual(decision["reason"], "dispatch one next scan after the Apply batch")
        self_dispatch = queue_continuation_decision(
            [{"self_dispatches_inbox": True}], "success", same_group_self_dispatch=True,
            recovery_job_status="queued",
        )
        self.assertFalse(self_dispatch["dispatch"])

    def test_repository_queue_inventory_links_closed_sources_and_prior_cancel_requests(self):
        payloads = [
            {"total_count": 0, "workflow_runs": []},
            {"total_count": 0, "workflow_runs": []},
            {"total_count": 1, "workflow_runs": [{
                "id": 9002,"name":"Gateway Issue Inbox App execution","event":"workflow_dispatch",
                "head_branch":"main","display_title":"Gateway Issue Inbox App execution",
                "created_at":"2026-12-15T15:00:00Z",
            }]},
            {"total_count": 2, "items": [
                {"number":175,"title":"Read repository metadata","state":"closed","body":"gateway-request:v1\\n{}",
                 "labels":[{"name":"gateway-request"}]},
                {"number":6710,"title":"[Gateway Request] workflow.run.cancel — stale run",
                 "state":"closed","body":"gateway-request:v1\\n{}", "labels":[{"name":"gateway-request"}]},
            ]},
            {"total_count": 1, "items": [
                {"number":6710,"title":"[Gateway Request] workflow.run.cancel — stale run",
                 "state":"closed","body":"gateway-request:v1\\n{}", "labels":[{"name":"gateway-request"}]},
            ]},
        ]
        with patch("scripts.process_gateway_queue.api", side_effect=[(payload,{}) for payload in payloads]):
            state=queue_workflow_state("token","mojtaba-arvin","github-agent-gateway",epoch("2026-12-15T16:00:00Z"))
        item=state["repository_queued_runs"]["inventory"][0]
        self.assertEqual(item["classification"],"stale_candidate")
        self.assertEqual(item["source_issues"][0]["number"],175)
        self.assertEqual(item["cancel_requests"][0]["number"],6710)
        self.assertEqual(item["prior_cancel_request_numbers"],[6710])
        self.assertEqual(item["age_seconds"],3600)

    def test_queue_and_recovery_runner_states_are_observed_separately(self):
        payloads = [
            {"total_count": 3, "workflow_runs": [
                {"status": "queued"}, {"status": "in_progress"}, {"status": "completed"},
            ]},
            {"total_count": 2, "workflow_runs": [
                {"status": "queued"}, {"status": "waiting"},
            ]},
            {"total_count": 0, "workflow_runs": []},
        ]
        with patch("scripts.process_gateway_queue.api", side_effect=[(payload,{}) for payload in payloads]) as request:
            state = queue_workflow_state("token", "mojtaba-arvin", "github-agent-gateway", epoch("2026-12-15T15:40:30Z"))
        self.assertEqual(request.call_count, 3)
        self.assertEqual(state["queue"]["statuses"]["queued"], 1)
        self.assertEqual(state["queue"]["statuses"]["in_progress"], 1)
        self.assertEqual(state["recovery"]["statuses"]["queued"], 1)
        self.assertEqual(state["recovery"]["statuses"]["waiting"], 1)
        self.assertEqual(state["repository_queued_runs"]["total_count"], 0)

    def test_queue_decision_record_is_bounded_and_excludes_request_payload(self):
        issue = {"number": 6422, "body": "secret request payload"}
        record = queue_decision_record(issue, "actor denied | do not expose payload", "2026-12-15T15:40:00Z")
        self.assertEqual(record, {
            "issue_number": 6422,
            "reason": "actor denied / do not expose payload",
            "retry_at": "2026-12-15T15:40:00Z",
        })
        self.assertNotIn("body", record)
        self.assertLessEqual(len(record["reason"]), 200)

    def test_runner_state_snapshot_contains_only_non_secret_github_runner_metadata(self):
        with patch.dict("os.environ", {
            "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2",
            "GITHUB_JOB": "discover", "GITHUB_EVENT_SCHEDULE": "*/5 * * * *", "RUNNER_NAME": "GitHub Actions 1",
            "RUNNER_OS": "Linux", "GH_TOKEN": "never expose",
        }, clear=True):
            state = runner_state_snapshot()
        self.assertEqual(state["github_run_id"], "123")
        self.assertEqual(state["github_run_attempt"], "2")
        self.assertEqual(state["github_job"], "discover")
        self.assertEqual(state["github_event_schedule"], "*/5 * * * *")
        self.assertEqual(state["runner_name"], "GitHub Actions 1")
        self.assertEqual(state["runner_os"], "Linux")
        self.assertNotIn("gh_token", state)


    def test_queue_drain_metrics_include_due_decisions_age_next_scan_and_concurrency(self):
        source = (Path(__file__).resolve().parents[1] / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        for field in (
            '"due_requests_not_selected"', '"oldest_queued_age_seconds"',
            '"oldest_due_queue_age_seconds"', '"next_scan"', '"runner_state"',
            '"concurrency_state"', '"scheduled_fallback_at"', '"repository_queued_runs"',
            '"stale_candidate"', '"manual_review_required"',
        ):
            with self.subTest(field=field):
                self.assertIn(field, source)


class OrphanInboxReconciliationTests(unittest.TestCase):
    def issue(self, number=123, created_at="2026-12-12T17:00:00Z", state="open", labels=None):
        return {
            "number": number,
            "state": state,
            "created_at": created_at,
            "body": "gateway-request:v1\n{}",
            "labels": [{"name": value} for value in (labels or ["gateway-request"])],
        }

    def preview_run(self, number=123, status="completed", conclusion="failure", repository="mojtaba-arvin/github-agent-gateway"):
        return {
            "event": "issues",
            "repository": {"full_name": repository},
            "path": ".github/workflows/gateway-inbox-preview.yml@refs/heads/main",
            "display_title": f"Gateway Issue Inbox preview / issue-{number}",
            "status": status,
            "conclusion": conclusion,
            "html_url": f"https://github.com/{repository}/actions/runs/12345",
        }

    def test_old_unmarked_request_without_correlated_run_is_manual_review_only(self):
        result = orphan_inbox_diagnosis(
            self.issue(), [], [], "mojtaba-arvin/github-agent-gateway", 1797100800, 10
        )
        self.assertEqual(result["status"], "INBOX_UNOBSERVED")
        self.assertFalse(result["retry_authorized"])
        self.assertEqual(result["workflow_run"], "")

    def test_exact_active_preview_run_defers_orphan_diagnosis(self):
        result = orphan_inbox_diagnosis(
            self.issue(), [], [self.preview_run(status="in_progress")],
            "mojtaba-arvin/github-agent-gateway", 1797100800, 10
        )
        self.assertIsNone(result)

    def test_exact_terminal_preview_run_reports_missing_preview_result(self):
        result = orphan_inbox_diagnosis(
            self.issue(), [], [self.preview_run()],
            "mojtaba-arvin/github-agent-gateway", 1797100800, 10
        )
        self.assertEqual(result["status"], "PREVIEW_RESULT_MISSING")
        self.assertFalse(result["retry_authorized"])
        self.assertIn("/actions/runs/12345", result["workflow_run"])

    def test_wrong_repository_or_issue_run_is_not_correlated(self):
        wrong_repo = self.preview_run(repository="someone/else")
        wrong_issue = self.preview_run(number=999)
        self.assertIsNone(correlated_preview_run(123, [wrong_repo, wrong_issue], "mojtaba-arvin/github-agent-gateway"))

    def test_recent_request_is_not_classified_before_grace_period(self):
        result = orphan_inbox_diagnosis(
            self.issue(created_at="2026-12-12T18:35:00Z"), [], [],
            "mojtaba-arvin/github-agent-gateway", 1797100800, 10
        )
        self.assertIsNone(result)

    def test_existing_preview_or_inbox_marker_prevents_duplicate_diagnosis(self):
        comments = [{"user": {"login": "github-actions[bot]"}, "body": "gateway-preview:v1\nStatus: REJECTED"}]
        result = orphan_inbox_diagnosis(
            self.issue(), comments, [], "mojtaba-arvin/github-agent-gateway", 1797100800, 10
        )
        self.assertIsNone(result)

    def test_diagnosis_marker_explicitly_disallows_replay(self):
        diagnosis = {
            "status": "INBOX_UNOBSERVED",
            "reason": "No correlated Preview run.",
            "workflow_run": "",
            "retry_authorized": False,
        }
        rendered = render_inbox_diagnosis(123, "request-12345678", diagnosis, "2026-12-12T18:00:00Z")
        self.assertTrue(rendered.startswith("gateway-inbox:v1\n"))
        self.assertIn('"retry_authorized": false', rendered)
        self.assertIn('"status": "INBOX_UNOBSERVED"', rendered)


class GatewayQueueRecordTests(unittest.TestCase):
    def test_script_adds_repository_root_before_gateway_module_import(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('ROOT=Path(__file__).resolve().parents[1]',source)
        self.assertIn('sys.path.insert(0,str(ROOT))',source)

    def test_pagination_accepts_exact_repository_id_link(self):
        link='<https://api.github.com/repositories/1485549376/issues?page=2>; rel="next"'
        self.assertEqual(next_page_path(link,"mojtaba-arvin/github-agent-gateway","1485549376"),"/repositories/1485549376/issues?page=2")

    def test_pagination_accepts_exact_owner_repository_link(self):
        link='<https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/issues?page=2>; rel="next"'
        self.assertEqual(next_page_path(link,"mojtaba-arvin/github-agent-gateway","1485549376"),"/repos/mojtaba-arvin/github-agent-gateway/issues?page=2")

    def test_pagination_rejects_other_repository_id(self):
        link='<https://api.github.com/repositories/999999/issues?page=2>; rel="next"'
        with self.assertRaises(ValueError): next_page_path(link,"mojtaba-arvin/github-agent-gateway","1485549376")

    def test_pagination_rejects_other_host(self):
        link='<https://evil.example/repos/mojtaba-arvin/github-agent-gateway/issues?page=2>; rel="next"'
        with self.assertRaises(ValueError): next_page_path(link,"mojtaba-arvin/github-agent-gateway","1485549376")

    def test_queue_workflow_dispatches_child_apply_runs_asynchronously(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        discover=workflow.split("  discover:\n",1)[1]
        apply=(root/".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("run: python scripts/dispatch_gateway_apply.py",discover)
        self.assertIn("timeout-minutes: 10",discover)
        self.assertNotIn("  apply:\n",workflow)
        self.assertNotIn("matrix:",workflow)
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",workflow)
        self.assertIn("actions: write",discover)
        self.assertIn("gateway-target-apply-",apply)
        self.assertIn("workflow_dispatch:",apply)
        self.assertIn("queue_attempt:",apply)
        self.assertNotIn("continue:",workflow)
        self.assertNotIn("needs: discover",workflow)
        self.assertIn("rate_limit_deferred: ${{ steps.scan.outputs.rate_limit_deferred }}",discover)
        self.assertIn("id: wakeup",discover)
        self.assertIn("queue_continuation_decision",discover)
        self.assertIn("if: steps.wakeup.outputs.dispatch == 'true' && steps.scan.outputs.rate_limit_deferred != 'true'",discover)
        self.assertIn("actions/workflows/gateway-inbox-queue.yml/dispatches",discover)
        self.assertIn("gateway-target-workflow-observer.yml/dispatches",discover)
        self.assertIn("always() && steps.scan.outcome == 'success'",discover)
        self.assertNotIn("wake-observer:",workflow)
    def test_queue_workflow_exposes_non_apply_recovery_modes(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertNotIn("- manual_review",workflow)
        self.assertNotIn("- terminal_recovery",workflow)
        self.assertNotIn("- all",workflow)
        self.assertIn("QUEUE: ${{ steps.scan.outputs.queue }}",workflow)
        source=(root/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('scan_mode=="manual_review"',source)
        self.assertIn('scan_mode=="terminal_recovery"',source)
        recovery=(root/".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        self.assertIn("&& 'targeted_reconcile' || 'recovery_only' }}",recovery)
        self.assertIn("GATEWAY_RECONCILE_ISSUE_NUMBER: ${{ github.event_name == 'workflow_dispatch' && inputs.gateway_reconcile_issue_number || '' }}",recovery)
        self.assertIn('scan_mode=="recovery_only"',source)
        self.assertIn('"orphan_reconcile"',source)
        recovery_guard=source.index('if scan_mode=="recovery_only":')
        queued_admission=source.index('if status!="queued":',recovery_guard)
        self.assertLess(recovery_guard,queued_admission)

    def test_inventory_only_mode_is_read_only_and_never_admits_requests(self):
        root=Path(__file__).resolve().parents[1]
        source=(root/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        workflow=(root/".github/workflows/gateway-queue-inventory.yml").read_text(encoding="utf-8")
        self.assertIn('"inventory_only"',source)
        self.assertIn('if scan_mode=="inventory_only":',source)
        self.assertIn("inventory_issue_indexes(",source)
        self.assertIn("MAX_INVENTORY_TOTAL_ISSUES",source)
        self.assertIn('issue["number"] in queue_issue_numbers',source)
        self.assertIn('"inventory_complete":inventory_index_meta["complete"]',source)
        self.assertIn('METRICS["api_writes"]!=0',source)
        self.assertIn('QUEUE_SCAN_MODE: inventory_only',workflow)
        self.assertIn("issues: read",workflow)
        self.assertIn("contents: read",workflow)
        self.assertNotIn("issues: write",workflow)
        self.assertNotIn("actions: write",workflow)
        self.assertIn("gateway_request_id",workflow)
        self.assertIn("gateway-queue-inventory.json",workflow)

    def test_queue_batch_is_bounded_and_has_unique_target_repositories(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        workflow=(Path(__file__).resolve().parents[1]/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertEqual(MAX_BATCH,5)
        self.assertIn("queue_batch_slot_disposition(len(ready),None,request.repository)",source)
        self.assertIn("queue_batch_slot_disposition(len(ready),ready_repositories,request.repository)",source)
        self.assertIn("maximum batch size reached; deferred to next queue drain",source)
        self.assertNotIn("if len(ready)>=MAX_BATCH: break",source)
        self.assertIn("ready_repositories",source)
        self.assertIn("another request for this target is already in the batch",source)
        self.assertIn("run: python scripts/dispatch_gateway_apply.py",workflow)
        self.assertNotIn("matrix:",workflow)
    def test_batch_leases_cover_one_parallel_target_slot_and_recovery_margin(self):
        self.assertEqual(lease_minutes_for_parallel_batch(),40)

    def test_queue_execution_uses_validated_admission_sha_and_fails_closed(self):
        admitted="a"*40
        self.assertEqual(admitted_gateway_revision({"gateway_sha":admitted}),admitted)
        for value in (None,"main","a"*39,"A"*40):
            with self.assertRaises(ValueError): admitted_gateway_revision({"gateway_sha":value})
        root=Path(__file__).resolve().parents[1]
        queue=(root/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        apply=(root/".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        source=(root/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        dispatch=(root/"scripts/dispatch_gateway_apply.py").read_text(encoding="utf-8")
        self.assertIn('"gateway_sha": gateway_sha',dispatch)
        self.assertIn('"queue_attempt": queue_attempt',dispatch)
        self.assertIn("run: python scripts/dispatch_gateway_apply.py",queue)
        self.assertIn("inputs.gateway_sha",apply)
        self.assertIn("queue_attempt:",apply)
        self.assertIn("execution_gateway_sha=current_sha",source)
        self.assertIn('"gateway_sha":admitted_sha',source)
        self.assertNotIn("attempt=attempt+1,gateway_sha=current_sha",source)
    def test_batch_reserves_only_one_request_per_target(self):
        selected=set()
        self.assertTrue(reserve_target_repository(selected,"owner/one"))
        self.assertTrue(reserve_target_repository(selected,"owner/two"))
        self.assertFalse(reserve_target_repository(selected,"owner/one"))
        self.assertFalse(reserve_target_repository(selected,"OWNER/ONE"))
        with self.assertRaises(ValueError): reserve_target_repository(selected,"not-a-repository")

    def test_manual_review_event_accepts_only_trusted_gateway_result_comments(self):
        from scripts.reconcile_gateway_manual_review import trusted_result_issue_number
        valid={"comment":{"user":{"login":"github-actions[bot]"},"body":"gateway-result:v1\\n{}"},
               "issue":{"number":72}}
        self.assertEqual(trusted_result_issue_number(valid),72)
        untrusted={**valid,"comment":{"user":{"login":"external-user"},"body":"gateway-result:v1"}}
        self.assertIsNone(trusted_result_issue_number(untrusted))
        wrong_marker={**valid,"comment":{"user":{"login":"github-actions[bot]"},"body":"not-a-result"}}
        self.assertIsNone(trusted_result_issue_number(wrong_marker))
        pull_request={**valid,"issue":{"number":72,"pull_request":{"url":"https://api.github.com/repos/a/b/pulls/72"}}}
        self.assertIsNone(trusted_result_issue_number(pull_request))

    def test_manual_review_scan_is_isolated_from_apply_admission(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        guard=source.index('if scan_mode=="manual_review":')
        admission=source.index('if status=="queued" and issue.get("state")!="open":')
        self.assertLess(guard,admission)
        self.assertIn("Apply withheld",source)
        workflow=(Path(__file__).resolve().parents[1]/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn("QUEUE_SCAN_MODE: ${{ github.event.schedule ==",workflow)
        self.assertNotIn("17 3 * * *",workflow)
        self.assertIn("active_queue",workflow)
        self.assertIn("scan_mode:",workflow)
        manual=(Path(__file__).resolve().parents[1]/".github/workflows/gateway-inbox-manual-review.yml").read_text(encoding="utf-8")
        self.assertIn("issue_comment:",manual)
        self.assertIn("schedule:",manual)
        self.assertIn("gateway-result:v1",manual)
        self.assertIn("github-actions[bot]",manual)
        self.assertIn("cancel-in-progress: false",manual)

    def test_targeted_reconciliation_fetches_only_exact_labeled_gateway_issue(self):
        from unittest.mock import patch
        candidate={"number":42,"body":"gateway-request:v1\\n{}","labels":[{"name":"gateway-request"}]}
        with patch("scripts.process_gateway_queue.api",return_value=(candidate,{})) as api_mock:
            result=targeted_reconciliation_issue("token","owner","repo","42")
        self.assertEqual(result,candidate)
        api_mock.assert_called_once_with("token","GET","/repos/owner/repo/issues/42")
        for invalid in (
            {"number":42,"body":"ordinary issue","labels":[{"name":"gateway-request"}]},
            {"number":42,"body":"gateway-request:v1\\n{}","labels":[]},
            {"number":42,"body":"gateway-request:v1\\n{}","labels":[{"name":"gateway-request"}],"pull_request":{"url":"https://api.github.com/pulls/42"}},
        ):
            with patch("scripts.process_gateway_queue.api",return_value=(invalid,{})):
                self.assertIsNone(targeted_reconciliation_issue("token","owner","repo","42"))
        with self.assertRaises(ValueError):
            targeted_reconciliation_issue("token","owner","repo","0")

    def test_explicit_targeted_reconciliation_accepts_closed_result_unconfirmed_receipt(self):
        candidate = {
            "number": 15167,
            "state": "closed",
            "body": "gateway-request:v1\\n{}",
            "labels": [{"name": "gateway-result-unconfirmed"}],
        }
        with patch("scripts.process_gateway_queue.api", return_value=(candidate, {})):
            result = targeted_reconciliation_issue(
                "gateway-token", "mojtaba-arvin", "github-agent-gateway", "15167"
            )
        self.assertEqual(result, candidate)
        source = (Path(__file__).resolve().parents[1] / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('or "gateway-result-unconfirmed" in labels', source)

    def test_targeted_result_reconciliation_never_admits_queued_apply(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        closed=source.index('if status=="queued" and issue.get("state")!="open":')
        targeted=source.index('if scan_mode=="targeted_reconcile" and status=="queued":')
        admission=source.index("if not dispatch_is_authorized(record):")
        self.assertLess(closed,targeted)
        self.assertLess(targeted,admission)
        self.assertIn("read/reconcile-only",source)

    def test_queue_and_manual_review_use_disjoint_concurrency_groups(self):
        root=Path(__file__).resolve().parents[1]
        queue=(root/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        event=(root/".github/workflows/gateway-inbox-manual-review.yml").read_text(encoding="utf-8")
        self.assertIn("gateway-inbox-state-reconciliation",queue)
        self.assertIn("gateway-inbox-manual-review-state-reconciliation",queue)
        self.assertIn("group: gateway-inbox-manual-review-${{ github.event_name }}-",event)
        self.assertIn("${{ inputs.gateway_reconcile_issue_numbers || github.event.issue.number || 'scheduled' }}",event)
        self.assertIn("inputs.scan_mode == 'orphan_reconcile'",queue)
        self.assertIn("cancel-in-progress: false",queue)
        self.assertIn("cancel-in-progress: false",event)

    def test_comment_scan_group_separates_active_queue_from_manual_review(self):
        self.assertEqual(comment_scan_group({"labels":[{"name":"gateway-request"}]}),"active_queue")
        self.assertEqual(comment_scan_group({"labels":[{"name":"gateway-reconciliation-required"}]}),"manual_review")
        self.assertEqual(comment_scan_group({"labels":[{"name":"gateway-manual-review"}]}),"manual_review")
        self.assertEqual(comment_scan_group({"labels":[{"name":"gateway-awaiting-merge"}]}),"manual_review")
        self.assertEqual(comment_scan_group({"labels":[{"name":"gateway-request"},{"name":"gateway-reconciliation-required"}]}),"active_queue")
        self.assertEqual(comment_scan_group({"labels":[]}),"other")

    def test_current_reconciliation_label_is_selected_for_manual_review(self):
        labels = {"gateway-reconciliation-required"}
        self.assertTrue(has_reconciliation_label(labels))
        issue = {"state": "open", "labels": [{"name": "gateway-reconciliation-required"}]}
        self.assertTrue(should_load_issue_comments(issue, "manual_review"))

    def test_targeted_reconcile_runs_manual_review_diagnosis_read_only(self):
        self.assertTrue(should_run_manual_review_diagnosis("targeted_reconcile", "manual_review"))
        self.assertTrue(should_run_manual_review_diagnosis("manual_review", "manual_review"))
        self.assertFalse(should_run_manual_review_diagnosis("targeted_reconcile", "queued"))
        self.assertFalse(should_run_manual_review_diagnosis("active_queue", "manual_review"))

    def test_targeted_reconciliation_unpacks_direct_issue_api_response(self):
        candidate = {
            "number": 13655,
            "state": "open",
            "body": "gateway-request:v1\\n{}",
            "labels": [{"name": "gateway-reconciliation-required"}],
        }
        with patch("scripts.process_gateway_queue.api", return_value=(candidate, {})):
            result = targeted_reconciliation_issue(
                "gateway-token", "mojtaba-arvin", "github-agent-gateway", "13655"
            )
        self.assertEqual(result, candidate)

    def test_queue_summary_emits_sanitized_wait_and_throughput_metrics(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("oldest_selected_wait_seconds",source)
        self.assertIn("batch_limit={queue_max_batch()}",source)
        self.assertIn("Queue scan metrics:",source)
        self.assertIn('"comments_pages"',source)
        self.assertIn('"actions_run_lookups"',source)
        self.assertIn('"rate_limit_responses"',source)
        self.assertIn('"scan_elapsed_ms"',source)
        self.assertIn('"manual_review_count"',source)
        for key in ("active_queue_issues_scanned","manual_review_issues_scanned",
                    "active_queue_comments_pages","manual_review_comments_pages",
                    "active_queue_comments_elapsed_ms","manual_review_comments_elapsed_ms"):
            self.assertIn(f'"{key}"',source)
    def test_queue_scan_emits_sanitized_decisions_to_workflow_logs(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("malformed queue marker removed from active admission",source)
        self.assertIn("MALFORMED_QUEUE_MARKER",source)
        self.assertIn("for line in summary:",source)
        self.assertIn("print(line)",source)

    def test_manual_review_report_is_actionable_and_sanitized(self):
        report=manual_review_report([{
            "issue_number":42,"request_id":"gateway-manual-review-42",
            "owner":"mojtaba-arvin","due_at":"2026-12-22T22:00:00Z",
            "reason":"ambiguous dispatch | inspect target",
            "issue_url":"https://github.com/mojtaba-arvin/github-agent-gateway/issues/42",
        }])
        self.assertIn("[#42]", report[2])
        self.assertIn("gateway-manual-review-42", report[2])
        self.assertIn("@mojtaba-arvin", report[2])
        self.assertIn("2026-12-22T22:00:00Z", report[2])
        self.assertIn("ambiguous dispatch / inspect target", report[2])
        self.assertEqual(manual_review_report([]),["No requests currently require bounded reconciliation."])


    def test_tag_and_release_mutations_use_target_scoped_idempotency_claims(self):
        repository = "mojtaba-arvin/github-agent-gateway"
        for operation in ("rest.tags.create", "rest.releases.create"):
            request = SimpleNamespace(operation=operation, repository=repository,
                params={"idempotency_key": "release-operation-20261214-01"})
            with self.subTest(operation=operation):
                self.assertEqual(idempotency_scope_for_request(request),
                    (operation, repository.casefold(), "release-operation-20261214-01"))

    def test_manual_review_required_never_authorizes_apply_dispatch(self):
        for status in ("manual_review", "MANUAL_REVIEW_REQUIRED"):
            record = {"status": status, "dispatch_authorized": True,
                "queue_reason": "initial_admission", "retry_safe": True}
            with self.subTest(status=status):
                self.assertFalse(dispatch_is_authorized(record))
        self.assertTrue(dispatch_is_authorized({
            "status": "queued", "dispatch_authorized": True, "queue_reason": "initial_admission",
        }))
        self.assertTrue(dispatch_is_authorized({"status": "queued", "retry_safe": True}))

    def test_unresolved_outcomes_are_finalized_without_open_manual_review_labels(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('if reconciled.get("status") in {"completed","failed"}',source)
        self.assertIn('if status=="manual_review":',source)
        self.assertIn("index_manual_review(token,owner,name,repository,repository_id,issue,record,manual_reviews)",source)
        self.assertIn('"state":"closed","state_reason":"not_planned"',source)
        self.assertIn("gateway-result-unconfirmed",source)
        self.assertNotIn('"assignees":sorted(assignees|{owner})',source)

    def test_queue_scan_has_explicit_issue_and_page_load_bounds(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("MAX_ISSUES=1000",source)
        self.assertIn("max_pages:int=10,max_records:int=MAX_ISSUES",source)
        self.assertIn("len(result)>max_records",source)
        self.assertIn("MAX_TERMINAL_RECOVERY_PAGES=15",source)
        self.assertIn("MAX_TERMINAL_RECOVERY_ISSUES=1500",source)
        self.assertIn("combined scan limit",source)

    def test_manual_review_recovery_is_fail_closed_and_never_reuses_request_id(self):
        guide=(Path(__file__).resolve().parents[1]/"docs/operator/user-guide.md").read_text(encoding="utf-8")
        self.assertIn("## Unconfirmed Gateway outcome receipts",guide)
        self.assertIn("Never redispatch",guide)
        self.assertIn("new request ID",guide)
        self.assertIn("Do not reopen the Gateway receipt",guide)
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('if status=="manual_review":',source)

    def test_unresolved_gateway_outcome_is_a_closed_audit_receipt_not_an_open_review_task(self):
        from unittest.mock import patch
        import os
        from scripts import process_gateway_queue as queue
        issue={"number":52,"labels":[{"name":"gateway-request"}]}
        record={"request_id":"gateway-manual-review-52","reason":"ambiguous target dispatch"}
        previous=queue.MANUAL_REVIEW_LABEL_READY
        queue.MANUAL_REVIEW_LABEL_READY=False
        try:
            with patch.dict(os.environ,{"GITHUB_REPOSITORY":"mojtaba-arvin/github-agent-gateway"}), \
                 patch("scripts.process_gateway_queue.api",return_value=(None,{})) as api_mock:
                items=[]
                index_manual_review("token","mojtaba-arvin","github-agent-gateway",
                    "mojtaba-arvin/github-agent-gateway","1485549376",issue,record,items,comments=[])
            calls=api_mock.call_args_list
            self.assertEqual(calls[0].args[3]["name"],"gateway-result-unconfirmed")
            self.assertEqual(calls[1].args[3]["labels"],["gateway-result-unconfirmed"])
            self.assertIn("/labels/gateway-request",calls[2].args[2])
            notice_call=next(call for call in calls if call.args[1]=="POST" and call.args[2].endswith("/comments"))
            self.assertIn("gateway-reconciliation:v1",notice_call.args[3]["body"])
            self.assertIn('"diagnosis_status": "finalized_unresolved"',notice_call.args[3]["body"])
            close_call=next(call for call in calls if call.args[1]=="PATCH" and call.args[2].endswith("/issues/52"))
            self.assertEqual(close_call.args[3],{"state":"closed","state_reason":"not_planned","assignees":[]})
            self.assertFalse(any(bool(call.args[3].get("assignees")) for call in calls if len(call.args)>3 and isinstance(call.args[3],dict)))
            self.assertEqual(items[0]["issue_number"],52)
            self.assertEqual(items[0]["owner"],"")
            self.assertEqual(items[0]["due_at"],"")
        finally:
            queue.MANUAL_REVIEW_LABEL_READY=previous

    def test_already_closed_unresolved_receipt_still_clears_stale_assignees(self):
        from unittest.mock import patch
        import os
        from scripts import process_gateway_queue as queue
        issue={"number":53,"state":"closed","labels":[{"name":"gateway-result-unconfirmed"}],
            "assignees":[{"login":"mojtaba-arvin"}]}
        record={"request_id":"gateway-manual-review-53","reason":"ambiguous target dispatch"}
        previous=queue.MANUAL_REVIEW_LABEL_READY
        queue.MANUAL_REVIEW_LABEL_READY=False
        try:
            with (
                patch.dict(os.environ,{"GITHUB_REPOSITORY":"mojtaba-arvin/github-agent-gateway"}),
                patch("scripts.process_gateway_queue.api",return_value=(None,{})) as api_mock,
            ):
                index_manual_review("token","mojtaba-arvin","github-agent-gateway",
                    "mojtaba-arvin/github-agent-gateway","1485549376",issue,record,[],comments=[])
            patches=[call for call in api_mock.call_args_list
                if call.args[1]=="PATCH" and call.args[2].endswith("/issues/53")]
            self.assertEqual(len(patches),1)
            self.assertEqual(patches[0].args[3],{"assignees":[]})
            self.assertNotIn("state",patches[0].args[3])
            self.assertNotIn("state_reason",patches[0].args[3])
        finally:
            queue.MANUAL_REVIEW_LABEL_READY=previous

    def test_queue_metrics_count_reads_writes_and_rate_limit_responses(self):
        from unittest.mock import patch
        class Response:
            status=200
            headers={}
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n): return b"{}"
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            from scripts import process_gateway_queue as queue
            queue.MUTATION_EVIDENCE.clear()
            with patch("scripts.process_gateway_queue.urllib.request.urlopen",return_value=Response()):
                api("test-token","GET","/repos/mojtaba-arvin/github-agent-gateway")
                api("test-token","PATCH","/repos/mojtaba-arvin/github-agent-gateway/issues/1",{"body":"x"})
                api("test-token","GET","/repos/mojtaba-arvin/github-agent-gateway/issues/1")
            self.assertEqual(METRICS["api_calls"],3)
            self.assertEqual(METRICS["api_reads"],2)
            self.assertEqual(METRICS["api_writes"],1)
            self.assertEqual(len(queue.MUTATION_EVIDENCE),1)
            self.assertEqual(queue.MUTATION_EVIDENCE[0]["client"],"queue_worker")
            self.assertEqual(queue.MUTATION_EVIDENCE[0]["readbacks"][0]["observation"],"found")
        finally:
            METRICS.update(previous)

    def test_gateway_actions_gets_use_scoped_read_token_but_writes_and_other_repositories_keep_control_token(self):
        import os
        from unittest.mock import patch
        from scripts import process_gateway_queue as queue

        class Response:
            status = 200
            headers = {}
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, size): return b"{}"

        previous = dict(METRICS)
        queue.MUTATION_EVIDENCE.clear()
        requests = []
        def open_request(request, timeout=20):
            requests.append(request)
            return Response()

        try:
            for key in METRICS:
                METRICS[key] = {} if key == "last_rate_limit_headers" else 0
            with patch.dict(os.environ, {
                "GITHUB_REPOSITORY": "mojtaba-arvin/github-agent-gateway",
                "GATEWAY_ACTIONS_READ_TOKEN": "gateway-actions-read",
                "GATEWAY_REPOSITORY_ID": "12345",
            }), patch("scripts.process_gateway_queue.urllib.request.urlopen", side_effect=open_request):
                api("control-plane-token", "GET", "/repos/mojtaba-arvin/github-agent-gateway/actions/runs?per_page=20")
                api("control-plane-token", "GET", "/repositories/12345/actions/runs?per_page=20")
                api("control-plane-token", "GET", "/repos/mojtaba-arvin/github-agent-gateway/issues/9442")
                api("control-plane-token", "GET", "/repos/mojtaba-arvin/resilient-delivery/actions/runs?per_page=20")
                api("control-plane-token", "POST", "/repos/mojtaba-arvin/github-agent-gateway/actions/workflows/gateway-inbox-queue.yml/dispatches", {"ref": "main"})
                api_with_workflow_job_token("control-plane-token", "GET", "/repos/mojtaba-arvin/github-agent-gateway/actions/runs?status=queued")

            authorization = [request.get_header("Authorization") for request in requests]
            self.assertEqual(authorization, [
                "Bearer gateway-actions-read",
                "Bearer gateway-actions-read",
                "Bearer control-plane-token",
                "Bearer control-plane-token",
                "Bearer control-plane-token",
                "Bearer control-plane-token",
            ])
            self.assertEqual(METRICS["actions_read_api_calls"], 2)
        finally:
            METRICS.update(previous)
            queue.MUTATION_EVIDENCE.clear()

    def test_rate_limit_metrics_expose_only_allowlisted_headers(self):
        import io
        import os
        import urllib.error
        from unittest.mock import patch
        from scripts import process_gateway_queue as queue

        previous = dict(METRICS)
        headers = {
            "X-RateLimit-Limit": "5000",
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": "1797680000",
            "X-RateLimit-Resource": "core",
            "Retry-After": "30",
            "Authorization": "must-not-be-recorded",
        }
        error = urllib.error.HTTPError(
            "https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/actions/runs",
            403, "rate limited", headers, io.BytesIO(b"API rate limit exceeded"),
        )
        try:
            for key in METRICS:
                METRICS[key] = {} if key == "last_rate_limit_headers" else 0
            with patch.dict(os.environ, {
                "GITHUB_REPOSITORY": "mojtaba-arvin/github-agent-gateway",
                "GATEWAY_ACTIONS_READ_TOKEN": "gateway-actions-read",
            }), patch("scripts.process_gateway_queue.urllib.request.urlopen", side_effect=error):
                with self.assertRaises(queue.QueueAPIError):
                    api("control-plane-token", "GET", "/repos/mojtaba-arvin/github-agent-gateway/actions/runs")
            self.assertEqual(METRICS["rate_limit_responses"], 1)
            self.assertEqual(METRICS["last_rate_limit_headers"], {
                "limit": "5000",
                "remaining": "0",
                "reset": "1797680000",
                "resource": "core",
                "retry_after": "30",
            })
            self.assertNotIn("Authorization", str(METRICS["last_rate_limit_headers"]))
        finally:
            METRICS.update(previous)

    def test_queue_api_error_metrics_separate_http_transport_and_handled(self):
        import io
        from unittest.mock import patch
        import urllib.error
        from scripts import process_gateway_queue as queue
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            cases=(404,422,403,429,500)
            for status in cases:
                error=urllib.error.HTTPError("https://api.github.com/test",status,"test",{},io.BytesIO(b"{}"))
                with patch("scripts.process_gateway_queue.urllib.request.urlopen",side_effect=error):
                    with self.assertRaises(queue.QueueAPIError):
                        api("test-token","GET","/repos/mojtaba-arvin/github-agent-gateway")
            self.assertEqual(METRICS["http_error_responses"],5)
            self.assertEqual(METRICS["api_errors"],5)
            self.assertEqual(METRICS["rate_limit_responses"],1)
            queue.mark_handled_http_error(queue.QueueAPIError(404,{}),404)
            queue.mark_handled_http_error(queue.QueueAPIError(422,{}),422)
            queue.mark_handled_http_error(queue.QueueAPIError(403,{}),404)
            self.assertEqual(METRICS["handled_http_errors"],2)
            self.assertEqual(METRICS["api_errors"]-METRICS["handled_http_errors"],3)
            with patch("scripts.process_gateway_queue.urllib.request.urlopen",side_effect=urllib.error.URLError("offline")):
                with self.assertRaises(urllib.error.URLError):
                    api("test-token","GET","/repos/mojtaba-arvin/github-agent-gateway")
            self.assertEqual(METRICS["transport_errors"],1)
            self.assertEqual(METRICS["http_error_responses"],5)
        finally:
            METRICS.update(previous)

    def test_graphql_comment_batch_uses_bounded_variables_and_preserves_rest_comment_shape(self):
        import json
        from unittest.mock import patch
        class Response:
            status=200
            headers={}
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n):
                return json.dumps({"data":{"repository":{"issue_0":{"comments":{
                    "nodes":[{"databaseId":123,"body":"gateway-result:v1","createdAt":"2026-12-12T10:00:00Z",
                              "url":"https://github.com/mojtaba-arvin/github-agent-gateway/issues/42#issuecomment-123",
                              "author":{"login":"github-actions"}},
                             {"databaseId":124,"body":"gateway-result:v1","createdAt":"2026-12-12T10:01:00Z",
                              "url":"https://github.com/mojtaba-arvin/github-agent-gateway/issues/42#issuecomment-124",
                              "author":{"login":"mojtaba-repository-automation"}}],
                    "pageInfo":{"hasPreviousPage":False}}}},"rateLimit":{"cost":7,"remaining":4900}}}).encode()
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            with patch("scripts.process_gateway_queue.urllib.request.urlopen",return_value=Response()) as opened:
                result=graphql_comment_batch("token","mojtaba-arvin","github-agent-gateway",[{"number":42}])
            request=opened.call_args.args[0]
            payload=json.loads(request.data)
            self.assertEqual(payload["variables"]["n0"],42)
            self.assertIn("comments(last: 20)",payload["query"])
            self.assertEqual(result[42][1],False)
            self.assertEqual(result[42][0][0]["id"],123)
            self.assertEqual(result[42][0][0]["user"]["login"],"github-actions[bot]")
            self.assertEqual(result[42][0][1]["user"]["login"],"mojtaba-repository-automation[bot]")
            self.assertEqual(METRICS["graphql_comment_batches"],1)
            self.assertEqual(METRICS["graphql_comment_cost"],7)
        finally:
            METRICS.update(previous)

    def test_graphql_comment_batch_rejects_more_than_ten_issues(self):
        with self.assertRaises(ValueError):
            graphql_comment_batch("token","owner","repo",[{"number":n} for n in range(1,12)])

    def test_graphql_comment_batch_rejects_oversized_comment_window(self):
        import json
        from unittest.mock import patch
        class Response:
            status=200
            headers={}
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n):
                nodes=[{"databaseId":i,"body":"comment","createdAt":"2026-12-12T10:00:00Z",
                    "url":"https://github.com/mojtaba-arvin/github-agent-gateway/issues/42#issuecomment-"+str(i),
                    "author":{"login":"github-actions"}} for i in range(21)]
                return json.dumps({"data":{"repository":{"issue_0":{"comments":{
                    "nodes":nodes,"pageInfo":{"hasPreviousPage":False}}}},
                    "rateLimit":{"cost":1,"remaining":4900}}}).encode()
        with patch("scripts.process_gateway_queue.urllib.request.urlopen",return_value=Response()):
            with self.assertRaises(ValueError):
                graphql_comment_batch("token","owner","repo",[{"number":42}])

    def test_issue_comment_loading_uses_ten_issue_graphql_batches(self):
        from unittest.mock import patch
        issues=[{"number":n,"labels":[{"name":"gateway-request"}]} for n in range(1,12)]
        batch_sizes=[]
        def batch(_token,_owner,_name,batch_issues):
            batch_sizes.append(len(batch_issues))
            return {item["number"]:([{"id":item["number"],"body":"gateway-queue:v1\\n{}",
                "user":{"login":"github-actions[bot]"},"created_at":"2026-12-12T10:00:00Z",
                "html_url":""}],False) for item in batch_issues}
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            with patch("scripts.process_gateway_queue.graphql_comment_batch",side_effect=batch), \
                 patch("scripts.process_gateway_queue.pages",side_effect=AssertionError("REST fallback was unexpected")):
                result=load_issue_comments("token","owner","repo","owner/repo","1",issues)
            self.assertEqual(batch_sizes,[10,1])
            self.assertEqual(set(result),set(range(1,12)))
        finally:
            METRICS.update(previous)

    def test_graphql_http_rate_limit_updates_shared_failure_metrics(self):
        import io
        import urllib.error
        from unittest.mock import patch
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            error=urllib.error.HTTPError(
                "https://api.github.com/graphql",429,"rate limited",
                {"X-RateLimit-Remaining":"0"},io.BytesIO(b"rate limit"),
            )
            with patch("scripts.process_gateway_queue.urllib.request.urlopen",side_effect=error):
                with self.assertRaises(urllib.error.HTTPError):
                    graphql_comment_batch("token","owner","repo",[{"number":42}])
            self.assertEqual(METRICS["api_calls"],1)
            self.assertEqual(METRICS["api_reads"],1)
            self.assertEqual(METRICS["api_errors"],1)
            self.assertEqual(METRICS["http_error_responses"],1)
            self.assertEqual(METRICS["rate_limit_responses"],1)
            self.assertEqual(METRICS["graphql_comment_errors"],1)
        finally:
            METRICS.update(previous)

    def test_old_comment_history_falls_back_to_complete_rest_pagination(self):
        from unittest.mock import patch
        from scripts import process_gateway_queue as queue
        issue={"number":42,"labels":[{"name":"gateway-request"}]}
        comment={"id":123,"body":"gateway-queue:v1"}
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            with patch("scripts.process_gateway_queue.graphql_comment_batch",
                       return_value={42:([{"id":1,"body":"recent"}],True)}), \
                 patch("scripts.process_gateway_queue.pages",return_value=[comment]) as rest:
                result=load_issue_comments("token","owner","repo","owner/repo","1",[issue])
            self.assertEqual(result[42],[comment])
            self.assertIn("/issues/42/comments?per_page=100",rest.call_args.args[1])
            self.assertEqual(METRICS["graphql_comment_fallback_issues"],1)
        finally:
            METRICS.update(previous)

    def test_complete_graphql_window_without_trusted_queue_marker_uses_complete_history(self):
        from unittest.mock import patch
        issue={"number":43,"labels":[{"name":"gateway-request"}]}
        comment={"id":1,"body":"human note","user":{"login":"maintainer"}}
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            with patch("scripts.process_gateway_queue.graphql_comment_batch",
                       return_value={43:([comment],False)}), \
                 patch("scripts.process_gateway_queue.pages",side_effect=AssertionError("complete GraphQL history must not fall back")):
                result=load_issue_comments("token","owner","repo","owner/repo","1",[issue])
            self.assertEqual(result[43],[comment])
            self.assertEqual(METRICS["graphql_comment_marker_fallback_issues"],0)
            self.assertEqual(METRICS["graphql_comment_fallback_issues"],0)
        finally:
            METRICS.update(previous)

    def test_truncated_graphql_window_with_trusted_marker_avoids_rest_fallback(self):
        from unittest.mock import patch
        issue={"number":45,"labels":[{"name":"gateway-request"}]}
        marker={"id":124,"body":"gateway-queue:v1\\n{}","user":{"login":"github-actions[bot]"}}
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            with patch("scripts.process_gateway_queue.graphql_comment_batch",
                       return_value={45:([marker],True)}), \
                 patch("scripts.process_gateway_queue.pages",side_effect=AssertionError("latest marker is inside the GraphQL window")):
                result=load_issue_comments("token","owner","repo","owner/repo","1",[issue])
            self.assertEqual(result[45],[marker])
            self.assertEqual(METRICS["graphql_comment_marker_fallback_issues"],0)
            self.assertEqual(METRICS["graphql_comment_fallback_issues"],0)
        finally:
            METRICS.update(previous)

    def test_graphql_comment_batch_error_still_falls_back_to_rest(self):
        from unittest.mock import patch
        issue={"number":46,"labels":[{"name":"gateway-request"}]}
        comment={"id":125,"body":"gateway-queue:v1\\n{}","user":{"login":"github-actions[bot]"}}
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            with patch("scripts.process_gateway_queue.graphql_comment_batch",side_effect=ValueError("invalid GraphQL response")), \
                 patch("scripts.process_gateway_queue.pages",return_value=[comment]) as rest:
                result=load_issue_comments("token","owner","repo","owner/repo","1",[issue])
            self.assertEqual(result[46],[comment])
            self.assertIn("/issues/46/comments?per_page=100",rest.call_args.args[1])
            self.assertEqual(METRICS["graphql_comment_fallback_issues"],1)
        finally:
            METRICS.update(previous)

    def test_complete_graphql_window_with_trusted_queue_marker_avoids_rest_fallback(self):
        from unittest.mock import patch
        issue={"number":44,"labels":[{"name":"gateway-request"}]}
        comment={"id":124,"body":"gateway-queue:v1\\n{}","user":{"login":"github-actions[bot]"}}
        previous=dict(METRICS)
        try:
            for key in METRICS: METRICS[key]=0
            with patch("scripts.process_gateway_queue.graphql_comment_batch",
                       return_value={44:([comment],False)}), \
                 patch("scripts.process_gateway_queue.pages",side_effect=AssertionError("REST fallback was unexpected")):
                result=load_issue_comments("token","owner","repo","owner/repo","1",[issue])
            self.assertEqual(result[44],[comment])
            self.assertEqual(METRICS["graphql_comment_fallback_issues"],0)
            self.assertEqual(METRICS["graphql_comment_marker_fallback_issues"],0)
        finally:
            METRICS.update(previous)

    def test_queue_marker_round_trip(self):
        record={"status":"queued","request_id":"gateway-test","retry_at":"2026-12-10T16:00:00Z"}
        self.assertEqual(parse_marker(render(record)),record)
    def test_queue_discovery_uses_request_envelope_not_label_presence(self):
        self.assertTrue(is_gateway_request_issue({"body":"gateway-request:v1\\n{}"}))
        self.assertFalse(is_gateway_request_issue({"body":"ordinary issue"}))
        self.assertFalse(is_gateway_request_issue({"body":"gateway-request:v1\\n{}","pull_request":{"url":"https://api.github.com/pulls/1"}}))
    def test_non_queue_comment_is_ignored(self):
        self.assertIsNone(parse_marker("ordinary issue comment"))
    def test_retry_time_is_parsed_as_utc(self):
        self.assertEqual(epoch("1970-01-01T00:16:40Z"),1000)

    def test_initial_admission_records_start_before_first_apply_attempt(self):
        record={"status":"queued","dispatch_authorized":True,"queue_reason":"initial_admission","attempt":0}
        self.assertTrue(record["dispatch_authorized"])
        self.assertEqual(record["attempt"],0)

    def test_queue_attempt_state_distinguishes_initial_admission_from_retry(self):
        self.assertEqual(queue_attempt_state({"queue_reason":"initial_admission","attempt":0}), (True,0))
        self.assertEqual(queue_attempt_state({"retry_safe":True,"attempt":3}), (False,3))
        self.assertEqual(queue_attempt_state({"queue_reason":"initial_admission","retry_safe":True}), (False,1))
        self.assertEqual(queue_attempt_state({"queue_reason":"initial_admission","attempt":"invalid"}), (True,0))
        self.assertEqual(queue_attempt_state({"retry_safe":True,"attempt":-1}), (False,1))

    def test_gateway_local_validation_token_is_not_forwarded_as_target_token(self):
        env=validation_environment("gateway-local-token",{"GITHUB_TOKEN":"stale","OTHER":"kept"})
        self.assertEqual(env["GH_TOKEN"],"gateway-local-token")
        self.assertEqual(env["GATEWAY_APP_TOKEN"],"gateway-local-token")
        self.assertNotIn("GITHUB_TOKEN",env)
        self.assertEqual(env["OTHER"],"kept")

    def test_result_parser_reads_only_sanitized_header(self):
        body="\n".join(["gateway-result:v1","","Request: gateway-test-1","Actor ID: 123",
            "Status: ok","Workflow run: https://github.com/o/r/actions/runs/42","","JSON result:","{}"])
        self.assertEqual(parse_result(body),{"request_id":"gateway-test-1","status":"ok",
            "workflow_run":"https://github.com/o/r/actions/runs/42"})

    def test_result_parser_normalizes_lowercase_unconfirmed_wire_status(self):
        run_url="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51376767598"
        body="\n".join(["gateway-result:v1","","Request: gateway-live-unconfirmed",
            "Status: result_unconfirmed",f"Workflow run: {run_url}",
            "JSON result:",json.dumps({"operation":"workflow.dispatch","status":"result_unconfirmed",
                "data":{"retry_authorized":False,"run_id":51376767598}})])
        parsed=parse_result(body)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["status"],"RESULT_UNCONFIRMED")
        record={"status":"dispatching","request_id":"gateway-live-unconfirmed",
            "operation":"workflow.dispatch","lease_until":"2026-12-23T16:30:00Z",
            "dispatch_authorized":False}
        terminal=terminal_record(record,[{"id":901,"user":{"login":"github-actions[bot]"},
            "html_url":"https://github.com/mojtaba-arvin/github-agent-gateway/issues/13795#issuecomment-901",
            "created_at":"2026-12-23T16:04:00Z","body":body}])
        self.assertEqual(terminal["status"],"manual_review")
        self.assertEqual(terminal["terminal_status"], "RESULT_UNCONFIRMED")
        self.assertEqual(terminal["reconciliation_reason_code"], "UNMATCHED_WORKFLOW_DISPATCH")
        self.assertEqual(terminal["terminal_result_comment_id"],"901")
        self.assertIn("/issues/13795#issuecomment-901",terminal["terminal_result_url"])
        self.assertEqual(terminal["terminal_result_run"],run_url)
        self.assertNotIn("lease_until",terminal)
        self.assertNotIn("dispatch_authorized",terminal)

    def test_result_parser_reads_unconfirmed_duplicate_wrapper_fields(self):
        body="\n".join(["gateway-result:v1","","Request: duplicate-request",
            "Request digest: " + "a" * 64,"Target repository: mojtaba-arvin/github-agent-gateway",
            "Preview workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/43",
            "Status: RESULT_UNCONFIRMED",
            "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/44",
            "Queue workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42",
            "Error category: DUPLICATE_IDEMPOTENCY_KEY","Executor outcome: skipped",
            "Stage: atomic_claim","Retryable: false"])
        parsed = parse_result(body)
        self.assertEqual(parsed["status"], "RESULT_UNCONFIRMED")
        self.assertEqual(parsed["error_category"], "DUPLICATE_IDEMPOTENCY_KEY")
        self.assertEqual(parsed["executor_outcome"], "skipped")
        self.assertEqual(parsed["stage"], "atomic_claim")
        self.assertIs(parsed["retryable"], False)

    def test_unconfirmed_duplicate_is_verified_against_exact_queue_and_apply_runs(self):
        digest = "a" * 64
        body = "\n".join(["gateway-result:v1","","Request: duplicate-request",
            "Request digest: " + digest,"Target repository: mojtaba-arvin/github-agent-gateway",
            "Preview workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/43",
            "Status: result_unconfirmed",
            "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/44",
            "Queue workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42",
            "Error category: DUPLICATE_IDEMPOTENCY_KEY","Executor outcome: skipped",
            "Stage: atomic_claim","Retryable: false"])
        comment = {"id": 77, "user": {"login": "github-actions[bot]"}, "body": body}
        record = {"request_id": "duplicate-request", "request_digest": digest,
            "repository": "mojtaba-arvin/github-agent-gateway", "operation": "workflow.dispatch",
            "queue_run_id": "42", "queue_run_url": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42",
            "preview_run": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/43"}
        with patch("scripts.process_gateway_queue.inspect_queue_run", return_value={"id": 42}), \
             patch("scripts.process_gateway_queue.inspect_apply_run", return_value={"id": 44}):
            verified = verified_result_comments_for_record("token", "mojtaba-arvin/github-agent-gateway", record, [comment], issue_number=12112)
        self.assertEqual(verified, [comment])

    def test_only_verified_unconfirmed_duplicate_becomes_terminal(self):
        body = "\n".join(["gateway-result:v1","","Request: duplicate-request",
            "Status: RESULT_UNCONFIRMED",
            "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/44",
            "Error category: DUPLICATE_IDEMPOTENCY_KEY","Executor outcome: skipped",
            "Stage: atomic_claim","Retryable: false"])
        comment = {"id": 78, "user": {"login": "github-actions[bot]"}, "body": body}
        record = {"status": "manual_review", "request_id": "duplicate-request", "operation": "workflow.dispatch"}
        terminal = terminal_record(record, [comment])
        self.assertEqual(terminal["status"], "failed")
        self.assertEqual(terminal["terminal_status"], "RESULT_UNCONFIRMED")
        self.assertEqual(terminal["terminal_result_payload"]["error_category"], "DUPLICATE_IDEMPOTENCY_KEY")
        generic = body.replace("DUPLICATE_IDEMPOTENCY_KEY", "RESULT_UNCONFIRMED")
        unresolved = terminal_record(record, [{"id": 79, "user": {"login": "github-actions[bot]"}, "body": generic}])
        self.assertEqual(unresolved["status"], "manual_review")

    def test_result_parser_preserves_structured_safe_lifecycle_evidence(self):
        payload={"capability_id":"GH-021","operation":"bootstrap.adoption","status":"error",
            "data":{"adoption_status":"STALE_DESTINATION","no_writes":True,"writes_performed":False}}
        body="\n".join(["gateway-result:v1","","Request: gateway-stale-destination",
            "Status: error","Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42",
            "","JSON result:",json.dumps(payload)])
        parsed=parse_result(body)
        self.assertEqual(parsed["payload"],payload)
        terminal=terminal_record({"status":"dispatching","request_id":"gateway-stale-destination"},
            [{"id":77,"user":{"login":"github-actions[bot]"},"body":body}])
        self.assertEqual(terminal["terminal_result_payload"],payload)

    def test_stale_destination_terminal_evidence_is_passed_to_shared_close_policy(self):
        payload={"capability_id":"GH-021","operation":"bootstrap.adoption","status":"error",
            "data":{"adoption_status":"STALE_DESTINATION","no_writes":True,"writes_performed":False}}
        with patch("scripts.process_gateway_queue.api") as api_mock:
            self.assertTrue(close_terminal_issue("token","owner","repo",123,"error",payload,issue_labels=[{"name":label} for label in ("gateway-request","gateway-reconciliation-required","gateway-manual-review","gateway-awaiting-merge")]))
        api_mock.assert_any_call("token","PATCH","/repos/owner/repo/issues/123",
            {"state":"closed","state_reason":"not_planned","assignees":[]})
        for label in ("gateway-request","gateway-reconciliation-required","gateway-manual-review","gateway-awaiting-merge"):
            api_mock.assert_any_call("token","DELETE",f"/repos/owner/repo/issues/123/labels/{label}")
        self.assertEqual(api_mock.call_count,5)

    def test_result_for_another_request_does_not_match(self):
        comments=[{"id":1,"user":{"login":"github-actions[bot]"},"body":"\n".join(["gateway-result:v1","","Request: other","Status: ok","Workflow run: https://github.com/o/r/actions/runs/41"])}]
        self.assertEqual(matching_results(comments,"gateway-test"),[])

    def test_success_result_reconciles_dispatching_queue_record(self):
        record={"status":"dispatching","request_id":"gateway-test","lease_until":"2026-01-01T00:00:00Z"}
        comments=[{"id":9,"user":{"login":"github-actions[bot]"},"html_url":"https://github.com/o/r/issues/1#issuecomment-9",
            "created_at":"2026-12-11T09:00:00Z",
            "body":"\n".join(["gateway-result:v1","","Request: gateway-test","Status: ok",
                "Workflow run: https://github.com/o/r/actions/runs/42"])}]
        updated=terminal_record(record,comments)
        self.assertEqual(updated["status"],"completed")
        self.assertEqual(updated["terminal_status"],"ok")
        self.assertEqual(updated["terminal_result_comment_id"],"9")
        self.assertNotIn("lease_until",updated)
        self.assertNotIn("lease_minutes",updated)

    def test_bootstrap_template_update_pr_creation_completes_gateway_request(self):
        payload = {
            "operation": "bootstrap.adoption",
            "data": {
                "template_update_mode": "apply",
                "adoption_status": "PULL_REQUEST_CREATED",
                "pull_request_number": 42,
            },
        }
        body = "\n".join([
            "gateway-result:v1", "", "Request: gateway-bootstrap-apply",
            "Status: ok", "Workflow run: https://github.com/o/r/actions/runs/43",
            "", "JSON result:", json.dumps(payload),
        ])
        updated = terminal_record(
            {"status": "dispatching", "request_id": "gateway-bootstrap-apply", "lease_until": "2026-01-01T00:00:00Z"},
            [{"id": 44, "user": {"login": "github-actions[bot]"}, "body": body}],
        )
        self.assertEqual(updated["status"], "completed")
        self.assertNotIn("reason", updated)
        self.assertEqual(updated["terminal_result_payload"], payload)
        self.assertNotIn("lease_until", updated)

    def test_ambiguous_target_dispatch_results_require_manual_review(self):
        for status in ("dispatched_unmatched","already_dispatched"):
            record={"status":"dispatching","request_id":"gateway-test","lease_until":"2026-01-01T00:00:00Z"}
            body="\n".join(["gateway-result:v1","","Request: gateway-test",f"Status: {status}",
                "Workflow run: https://github.com/o/r/actions/runs/42"])
            updated=terminal_record(record,[{"id":10,"user":{"login":"github-actions[bot]"},"body":body}])
            self.assertEqual(updated["status"],"manual_review")
            self.assertEqual(updated["terminal_status"],status)
            self.assertIn("manual review required",updated["reason"])

    def test_dispatched_target_run_is_gateway_terminal_but_not_target_success(self):
        record={"status":"dispatching","request_id":"gateway-test"}
        body="\n".join(["gateway-result:v1","","Request: gateway-test","Status: dispatched",
            "Workflow run: https://github.com/o/r/actions/runs/42"])
        updated=terminal_record(record,[{"id":11,"user":{"login":"github-actions[bot]"},"body":body}])
        self.assertEqual(updated["status"],"completed")
        self.assertEqual(updated["terminal_status"],"dispatched")

    def test_failure_result_reconciles_to_failed_without_replay(self):
        record={"status":"dispatching","request_id":"gateway-test"}
        comments=[{"id":10,"user":{"login":"github-actions[bot]"},"body":"\n".join(["gateway-result:v1","","Request: gateway-test","Status: failed","Workflow run: https://github.com/o/r/actions/runs/43"])}]
        updated=terminal_record(record,comments)
        self.assertEqual(updated["status"],"failed")
        self.assertEqual(updated["terminal_status"],"failed")

    def test_failed_executor_result_preserves_sanitized_retry_diagnosis_metadata(self):
        body = "\n".join([
            "gateway-result:v1", "", "Request: release-pre-mutation-failure",
            "Status: failed",
            "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/51767433074",
            "Error category: EXECUTOR_REJECTED",
            "Executor outcome: failure",
            "Stage: execution",
            "Retryable: false",
            "Mutation evidence: []",
        ])
        updated = terminal_record(
            {"status": "dispatching", "request_id": "release-pre-mutation-failure"},
            [{"id": 517, "user": {"login": "github-actions[bot]"}, "body": body}],
        )
        self.assertEqual(updated["terminal_status"], "failed")
        payload = updated["terminal_result_payload"]
        self.assertEqual(payload["mutation_evidence"], [])
        self.assertEqual(payload["error_category"], "EXECUTOR_REJECTED")
        self.assertEqual(payload["executor_outcome"], "failure")
        self.assertEqual(payload["stage"], "execution")
        self.assertIs(payload["retryable"], False)

    def test_repeated_reconciliation_is_idempotent(self):
        record={"status":"dispatching","request_id":"gateway-test"}
        comments=[{"id":21,"user":{"login":"github-actions[bot]"},"created_at":"2026-12-11T09:00:00Z",
            "body":"\n".join(["gateway-result:v1","","Request: gateway-test","Status: ok",
                "Workflow run: https://github.com/o/r/actions/runs/42"])}]
        first=terminal_record(record,comments)
        second=terminal_record(first,comments)
        self.assertEqual(first,second)

    def test_late_result_can_reconcile_manual_review_without_replay(self):
        record={"status":"manual_review","request_id":"gateway-test",
            "reason":"expired lease; no result was visible at first inspection"}
        comments=[{"id":23,"user":{"login":"github-actions[bot]"},"body":"\n".join([
            "gateway-result:v1","","Request: gateway-test","Status: ok",
            "Workflow run: https://github.com/o/r/actions/runs/42"])}]
        updated=terminal_record(record,comments)
        self.assertEqual(updated["status"],"completed")
        self.assertEqual(updated["terminal_status"],"ok")

    def test_dispatched_result_is_terminal_for_queue_but_not_target_workflow(self):
        record={"status":"dispatching","request_id":"gateway-test"}
        comments=[{"id":22,"user":{"login":"github-actions[bot]"},"body":"\n".join([
            "gateway-result:v1","","Request: gateway-test","Status: dispatched",
            "Workflow run: https://github.com/o/r/actions/runs/42"])}]
        updated=terminal_record(record,comments)
        self.assertEqual(updated["status"],"completed")
        self.assertEqual(updated["terminal_status"],"dispatched")

    def test_partial_result_requires_manual_review(self):
        record={"status":"dispatching","request_id":"gateway-test"}
        comments=[{"id":11,"user":{"login":"github-actions[bot]"},"body":"\n".join(["gateway-result:v1","","Request: gateway-test","Status: partial","Workflow run: https://github.com/o/r/actions/runs/44"])}]
        updated=terminal_record(record,comments)
        self.assertEqual(updated["status"],"manual_review")
        self.assertIn("partial",updated["reason"])

    def test_conflicting_result_comments_fail_closed(self):
        record={"status":"dispatching","request_id":"gateway-test"}
        comments=[
            {"id":12,"user":{"login":"github-actions[bot]"},"body":"\n".join(["gateway-result:v1","","Request: gateway-test","Status: ok","Workflow run: https://github.com/o/r/actions/runs/45"])},
            {"id":13,"user":{"login":"github-actions[bot]"},"body":"\n".join(["gateway-result:v1","","Request: gateway-test","Status: failed","Workflow run: https://github.com/o/r/actions/runs/46"])},
        ]
        updated=terminal_record(record,comments)
        self.assertEqual(updated["status"],"manual_review")
        self.assertIn("conflicting",updated["reason"])

    def test_expired_lease_only_extends_for_explicitly_active_run(self):
        self.assertEqual(lease_run_action({"status":"in_progress"}),"extend")
        self.assertEqual(lease_run_action({"status":"queued"}),"extend")
        self.assertEqual(lease_run_action({"status":"completed","conclusion":"failure"}),"manual_review")
        self.assertEqual(lease_run_action(None),"manual_review")

    def test_lease_run_must_match_exact_workflow_repository_and_id(self):
        run={"id":42,"path":".github/workflows/gateway-inbox-queue.yml",
             "repository":{"full_name":"mojtaba-arvin/github-agent-gateway"}}
        self.assertTrue(is_exact_queue_run(run,"mojtaba-arvin/github-agent-gateway","42"))
        self.assertTrue(is_exact_queue_run({**run,"path":".github/workflows/gateway-inbox-queue.yml@refs/heads/main"},
            "mojtaba-arvin/github-agent-gateway","42"))
        self.assertFalse(is_exact_queue_run(run,"mojtaba-arvin/github-agent-gateway","43"))
        self.assertFalse(is_exact_queue_run({**run,"path":".github/workflows/other.yml"},
            "mojtaba-arvin/github-agent-gateway","42"))
        self.assertFalse(is_exact_queue_run({**run,"repository":{"full_name":"other/repo"}},
            "mojtaba-arvin/github-agent-gateway","42"))

    def test_result_comment_rejects_non_gateway_authors(self):
        comments=[{"id":20,"user":{"login":"mojtaba-arvin"},
            "body":"\n".join(["gateway-result:v1","","Request: gateway-test","Status: ok",
                "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42"])}]
        self.assertEqual(matching_results(comments,"gateway-test"),[])

    def test_result_comment_accepts_gateway_app_author(self):
        newline=chr(10)
        comments=[{"id":21,"user":{"login":"mojtaba-repository-automation[bot]"},
            "body":newline.join(["gateway-result:v1","","Request: gateway-test","Status: ok",
                "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42"])}]
        matches=matching_results(comments,"gateway-test")
        self.assertEqual(len(matches),1)
        self.assertEqual(matches[0][1]["request_id"],"gateway-test")

    def test_result_run_url_is_bound_to_exact_gateway_repository(self):
        self.assertEqual(parse_actions_run_id(
            "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42",
            "mojtaba-arvin/github-agent-gateway"),"42")
        self.assertIsNone(parse_actions_run_id(
            "https://github.com/other/repo/actions/runs/42","mojtaba-arvin/github-agent-gateway"))
        self.assertIsNone(parse_actions_run_id(
            "https://evil.example/mojtaba-arvin/github-agent-gateway/actions/runs/42",
            "mojtaba-arvin/github-agent-gateway"))

    def test_apply_result_requires_exact_request_digest_target_preview_and_run_name(self):
        record = {
            "request_id": "gateway-test",
            "request_digest": "a" * 64,
            "repository": "mojtaba-arvin/video-service",
            "preview_run": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/40",
            "queue_run_id": "41",
            "queue_run_url": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/41",
        }
        def comment(digest="a" * 64, target="mojtaba-arvin/video-service", preview="40"):
            body = chr(10).join([
                "gateway-result:v1", "", "Request: gateway-test",
                f"Request digest: {digest}", f"Target repository: {target}",
                f"Preview workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/{preview}",
                "Status: ok",
                "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42",
                "Queue workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/41",
            ])
            return {"id": 92, "user": {"login": "github-actions[bot]"}, "body": body}
        queue_run = {"id": 41, "path": ".github/workflows/gateway-inbox-queue.yml",
            "repository": {"full_name": "mojtaba-arvin/github-agent-gateway"}}
        apply_run = {"id": 42, "path": ".github/workflows/gateway-inbox-apply.yml",
            "repository": {"full_name": "mojtaba-arvin/github-agent-gateway"},
            "display_title": "Gateway Issue Inbox / gateway-test / " + "a" * 64}
        with patch("scripts.process_gateway_queue.inspect_queue_run", return_value=queue_run), patch("scripts.process_gateway_queue.inspect_apply_run", return_value=apply_run):
            self.assertEqual(len(verified_result_comments_for_record("token", "mojtaba-arvin/github-agent-gateway", record, [comment()])), 1)
            self.assertEqual(verified_result_comments_for_record("token", "mojtaba-arvin/github-agent-gateway", record, [comment(digest="b" * 64)]), [])
            self.assertEqual(verified_result_comments_for_record("token", "mojtaba-arvin/github-agent-gateway", record, [comment(target="mojtaba-arvin/other")]), [])
            self.assertEqual(verified_result_comments_for_record("token", "mojtaba-arvin/github-agent-gateway", record, [comment(preview="43")]), [])
        legacy_title_run = {**apply_run, "display_title": "Gateway Issue Inbox / gateway-test / " + "a" * 64}
        self.assertTrue(is_exact_apply_run(legacy_title_run, "mojtaba-arvin/github-agent-gateway", "42", "gateway-test", "a" * 64))
        wrong_run = {**apply_run, "display_title": "Gateway Issue Inbox / another-request / " + "a" * 64}
        self.assertFalse(is_exact_apply_run(wrong_run, "mojtaba-arvin/github-agent-gateway", "42", "gateway-test", "a" * 64))
        queue_suffix_run = {**apply_run, "display_title": "Gateway Issue Inbox / gateway-test / " + "a" * 64 + " / queue"}
        self.assertTrue(is_exact_apply_run(queue_suffix_run, "mojtaba-arvin/github-agent-gateway", "42", "gateway-test", "a" * 64))
        explicit_suffix_run = {**apply_run, "display_title": "Gateway Issue Inbox / gateway-test / " + "a" * 64 + " / queue-drain-51023782462"}
        self.assertTrue(is_exact_apply_run(explicit_suffix_run, "mojtaba-arvin/github-agent-gateway", "42", "gateway-test", "a" * 64))
        wrong_suffix_run = {**apply_run, "display_title": "Gateway Issue Inbox / gateway-test / " + "a" * 64 + " / ../other"}
        self.assertFalse(is_exact_apply_run(wrong_suffix_run, "mojtaba-arvin/github-agent-gateway", "42", "gateway-test", "a" * 64))
        wrong_digest_run = {**apply_run, "display_title": "Gateway Issue Inbox / gateway-test / " + "b" * 64 + " / queue"}
        self.assertFalse(is_exact_apply_run(wrong_digest_run, "mojtaba-arvin/github-agent-gateway", "42", "gateway-test", "a" * 64))
        with patch("scripts.process_gateway_queue.inspect_queue_run", return_value=queue_run), patch("scripts.process_gateway_queue.inspect_apply_run", return_value=None):
            self.assertEqual(verified_result_comments_for_record("token", "mojtaba-arvin/github-agent-gateway", record, [comment()]), [])
        queue_native = comment()
        queue_native["body"] = queue_native["body"].replace(
            "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42",
            "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/41")
        with patch("scripts.process_gateway_queue.inspect_queue_run", return_value=queue_run):
            self.assertEqual(verified_result_comments_for_record("token", "mojtaba-arvin/github-agent-gateway", record, [queue_native]), [queue_native])
        mismatched_parent = comment()
        mismatched_parent["body"] = mismatched_parent["body"].replace(
            "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/41",
            "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/99")
        with patch("scripts.process_gateway_queue.inspect_queue_run", return_value=queue_run):
            self.assertEqual(verified_result_comments_for_record("token", "mojtaba-arvin/github-agent-gateway", record, [mismatched_parent]), [])

    def test_queue_native_terminal_result_requires_exact_request_identity(self):
        record = {
            "request_id": "gateway-test",
            "request_digest": "a" * 64,
            "repository": "mojtaba-arvin/video-service",
            "preview_run": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/40",
            "queue_run_id": "41",
            "queue_run_url": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/41",
        }
        queue_run = {"id": 41, "path": ".github/workflows/gateway-inbox-queue.yml",
            "repository": {"full_name": "mojtaba-arvin/github-agent-gateway"}}
        for status in ("duplicate", "ok"):
            body = chr(10).join([
                "gateway-result:v1", "", "Request: gateway-test",
                "Request digest: " + "a" * 64, "Target repository: mojtaba-arvin/video-service",
                "Preview workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/40",
                f"Status: {status}",
                "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/41",
                "Queue workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/41",
            ])
            comment = {"id": 93, "user": {"login": "github-actions[bot]"}, "body": body}
            with patch("scripts.process_gateway_queue.inspect_queue_run", return_value=queue_run):
                verified = verified_result_comments_for_record("token", "mojtaba-arvin/github-agent-gateway", record, [comment])
            self.assertEqual(verified, [comment])

    def test_legacy_gh022_result_reconciles_only_with_exact_preview_queue_and_apply_identity(self):
        repository = "mojtaba-arvin/github-agent-gateway"
        target = "mojtaba-arvin/voxpipe"
        request_id = "voxpipe-legacy-qualify"
        gateway_sha = "b" * 40
        record = {
            "request_id": request_id, "request_digest": "a" * 64, "repository": target,
            "operation": "gateway.instance.qualify", "gateway_sha": gateway_sha,
            "execution_gateway_sha": gateway_sha,
            "preview_run": f"https://github.com/{repository}/actions/runs/40",
            "queue_run_id": "41", "queue_run_url": f"https://github.com/{repository}/actions/runs/41",
        }
        payload = {
            "request_id": request_id, "repository": target,
            "operation": "gateway.instance.qualify", "capability_id": "GH-022", "status": "ok",
            "data": {"qualification": {
                "qualified": True, "status": "GATEWAY_INSTANCE_QUALIFIED",
                "attestation": {
                    "target": {"repository": target, "repository_id": 123},
                    "gateway": {"repository": repository, "repository_id": 456},
                },
            }},
        }
        body = chr(10).join([
            "gateway-result:v1", "", f"Request: {request_id}", "Status: ok",
            f"Workflow run: https://github.com/{repository}/actions/runs/42",
            "", "JSON result:", json.dumps(payload),
        ])
        comment = {"id": 94, "user": {"login": "github-actions[bot]"}, "body": body}
        queue_run = {"id": 41, "path": ".github/workflows/gateway-inbox-queue.yml",
            "repository": {"full_name": repository}, "created_at": "2026-12-16T07:01:00Z"}
        preview_run = {"id": 40, "path": ".github/workflows/gateway-inbox-preview.yml",
            "event": "issues", "display_title": "Gateway Issue Inbox preview / issue-99",
            "head_sha": gateway_sha, "repository": {"full_name": repository},
            "created_at": "2026-12-16T07:00:00Z"}
        apply_run = {"id": 42, "path": ".github/workflows/gateway-inbox-apply.yml",
            "event": "workflow_dispatch", "display_title": f"Gateway Issue Inbox / {request_id}",
            "head_sha": gateway_sha, "status": "completed", "conclusion": "success",
            "repository": {"full_name": repository}, "created_at": "2026-12-16T07:02:00Z"}
        with patch("scripts.process_gateway_queue.inspect_queue_run", return_value=queue_run), \
             patch("scripts.process_gateway_queue.inspect_preview_run", return_value=preview_run) as inspect_preview, \
             patch("scripts.process_gateway_queue.inspect_legacy_apply_run", return_value=apply_run) as inspect_apply:
            verified = verified_result_comments_for_record("token", repository, record, [comment], issue_number=99)
        self.assertEqual(verified, [comment])
        inspect_preview.assert_called_once_with("token", repository, "40", 99, gateway_sha)
        inspect_apply.assert_called_once_with("token", repository, "42", request_id, gateway_sha)

    def test_legacy_gh022_result_rejects_mismatched_target_and_optional_run_headers(self):
        repository = "mojtaba-arvin/github-agent-gateway"
        target = "mojtaba-arvin/voxpipe"
        request_id = "voxpipe-legacy-qualify"
        gateway_sha = "b" * 40
        record = {
            "request_id": request_id, "request_digest": "a" * 64, "repository": target,
            "operation": "gateway.instance.qualify", "gateway_sha": gateway_sha,
            "execution_gateway_sha": gateway_sha,
            "preview_run": f"https://github.com/{repository}/actions/runs/40",
            "queue_run_id": "41", "queue_run_url": f"https://github.com/{repository}/actions/runs/41",
        }
        payload = {
            "request_id": request_id, "repository": "mojtaba-arvin/other",
            "operation": "gateway.instance.qualify", "capability_id": "GH-022", "status": "ok",
            "data": {"qualification": {"qualified": True, "status": "GATEWAY_INSTANCE_QUALIFIED",
                "attestation": {"target": {"repository": "mojtaba-arvin/other", "repository_id": 123},
                    "gateway": {"repository": repository, "repository_id": 456}}}},
        }
        def result_comment(extra=()):
            body = chr(10).join([
                "gateway-result:v1", "", f"Request: {request_id}", *extra, "Status: ok",
                f"Workflow run: https://github.com/{repository}/actions/runs/42", "",
                "JSON result:", json.dumps(payload),
            ])
            return {"id": 95, "user": {"login": "github-actions[bot]"}, "body": body}
        queue_run = {"id": 41, "path": ".github/workflows/gateway-inbox-queue.yml",
            "repository": {"full_name": repository}}
        with patch("scripts.process_gateway_queue.inspect_queue_run", return_value=queue_run), \
             patch("scripts.process_gateway_queue.inspect_preview_run") as inspect_preview, \
             patch("scripts.process_gateway_queue.inspect_legacy_apply_run") as inspect_apply:
            self.assertEqual(verified_result_comments_for_record("token", repository, record, [result_comment()], issue_number=99), [])
            mismatched_header = result_comment((f"Queue workflow run: https://github.com/{repository}/actions/runs/99",))
            self.assertEqual(verified_result_comments_for_record("token", repository, record, [mismatched_header], issue_number=99), [])
        inspect_preview.assert_not_called()
        inspect_apply.assert_not_called()

    def test_legacy_run_identity_requires_exact_issue_request_and_admitted_sha(self):
        repository = "mojtaba-arvin/github-agent-gateway"
        preview = {"id": 40, "path": ".github/workflows/gateway-inbox-preview.yml",
            "event": "issues", "display_title": "Gateway Issue Inbox preview / issue-99",
            "head_sha": "b" * 40, "repository": {"full_name": repository}}
        apply = {"id": 42, "path": ".github/workflows/gateway-inbox-apply.yml",
            "event": "workflow_dispatch", "display_title": "Gateway Issue Inbox / legacy-request",
            "head_sha": "b" * 40, "status": "completed", "conclusion": "success",
            "repository": {"full_name": repository}}
        self.assertTrue(is_exact_preview_run(preview, repository, "40", 99, "b" * 40))
        self.assertTrue(is_exact_preview_run({**preview, "event": "issue_comment"}, repository, "40", 99, "b" * 40))
        self.assertFalse(is_exact_preview_run({**preview, "event": "pull_request"}, repository, "40", 99, "b" * 40))
        self.assertFalse(is_exact_preview_run({**preview, "display_title": "Gateway Issue Inbox preview / issue-98"}, repository, "40", 99, "b" * 40))
        self.assertFalse(is_exact_preview_run({**preview, "head_sha": "c" * 40}, repository, "40", 99, "b" * 40))
        self.assertTrue(is_exact_legacy_apply_run(apply, repository, "42", "legacy-request", "b" * 40))
        self.assertFalse(is_exact_legacy_apply_run({**apply, "display_title": "Gateway Issue Inbox / another-request"}, repository, "42", "legacy-request", "b" * 40))
        self.assertFalse(is_exact_legacy_apply_run({**apply, "head_sha": "c" * 40}, repository, "42", "legacy-request", "b" * 40))
        self.assertFalse(is_exact_legacy_apply_run({**apply, "repository": {"full_name": "other/repo"}}, repository, "42", "legacy-request", "b" * 40))



    def test_verified_success_result_closes_issue_with_shared_lifecycle_reason(self):
        from gateway.issue_lifecycle import close_reason_for_result
        with patch("scripts.process_gateway_queue.api") as api_mock:
            self.assertTrue(close_terminal_issue("token","owner","repo",123,"ok",issue_labels=[{"name":label} for label in ("gateway-request","gateway-reconciliation-required","gateway-manual-review","gateway-awaiting-merge")]))
        api_mock.assert_any_call("token","PATCH","/repos/owner/repo/issues/123",
            {"state":"closed","state_reason":close_reason_for_result("ok"),"assignees":[]})
        for label in ("gateway-request","gateway-reconciliation-required","gateway-manual-review","gateway-awaiting-merge"):
            api_mock.assert_any_call("token","DELETE",f"/repos/owner/repo/issues/123/labels/{label}")
        self.assertEqual(api_mock.call_count,5)

    def test_terminal_issue_closure_only_removes_labels_present_on_issue(self):
        with patch("scripts.process_gateway_queue.api") as api_mock:
            self.assertTrue(close_terminal_issue("token","owner","repo",123,"ok",
                issue_labels=[{"name":"gateway-request"}]))
        delete_paths=[call.args[2] for call in api_mock.call_args_list if call.args[1]=="DELETE"]
        self.assertEqual(delete_paths,["/repos/owner/repo/issues/123/labels/gateway-request"])

    def test_terminal_issue_closure_skips_label_deletes_when_none_are_present(self):
        with patch("scripts.process_gateway_queue.api") as api_mock:
            self.assertTrue(close_terminal_issue("token","owner","repo",123,"ok",issue_labels=[]))
        self.assertEqual([call.args[1] for call in api_mock.call_args_list],["PATCH"])

    def test_terminal_issue_closure_accepts_label_names_from_dispatch_payload(self):
        with patch("scripts.process_gateway_queue.api") as api_mock:
            self.assertTrue(close_terminal_issue("token","owner","repo",123,"ok",
                issue_labels=["gateway-request"]))
        delete_paths=[call.args[2] for call in api_mock.call_args_list if call.args[1]=="DELETE"]
        self.assertEqual(delete_paths,["/repos/owner/repo/issues/123/labels/gateway-request"])

    def test_failed_result_does_not_close_issue(self):
        with patch("scripts.process_gateway_queue.api") as api_mock:
            self.assertFalse(close_terminal_issue("token","owner","repo",123,"failed"))
        api_mock.assert_not_called()

    def test_queue_scan_includes_closed_issues_for_terminal_reconciliation(self):
        source=(Path(__file__).resolve().parents[1]/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('queue_state="open" if scan_mode in {"active_queue","orphan_reconcile"} else "closed" if scan_mode=="terminal_recovery" else "all"',source)
        self.assertIn('"orphan_reconcile"',source)
        self.assertIn('orphan_reconcile',source)
        self.assertIn("def close_terminal_issue",source)
        self.assertIn("terminal_record(record,verified_result_comments)",source)
        self.assertIn('if author not in TRUSTED_RESULT_AUTHORS: continue',source)
        self.assertIn("queue_run_id",source)
        self.assertIn("request_identity_mismatch_fields(request,digest,record)",source)
        self.assertIn('status=="queued" and issue.get("state")!="open"',source)
if __name__=="__main__":
    unittest.main()

class PayloadTargetCompatibilityTests(unittest.TestCase):
    def test_payload_targets_repository_is_case_insensitive(self):
        self.assertTrue(payload_targets_repository({"data":{"target":{"repository":"Owner/Repo"}}},"owner/repo"))
        self.assertFalse(payload_targets_repository({"data":{"target":{"repository":"Owner/Other"}}},"owner/repo"))


class FailedDispatchRecoveryTests(unittest.TestCase):
    def test_only_unaccepted_failed_dispatch_with_complete_empty_inventory_is_requeued(self):
        record={"dispatch_authorized":False,"attempt":1}
        failed={"status":"completed","conclusion":"failure"}
        self.assertEqual(recovery_dispatch_action(record,failed,[],True),"requeue")
        self.assertEqual(recovery_dispatch_action(record,failed,[],False),"manual_review")
        self.assertEqual(recovery_dispatch_action({"dispatch_authorized":True},failed,[],True),"manual_review")
        self.assertEqual(recovery_dispatch_action(record,{"status":"completed","conclusion":"success"},[],True),"requeue")
        self.assertEqual(recovery_dispatch_action(record,failed,[{"status":"completed"}],True),"manual_review")
        self.assertEqual(recovery_dispatch_action(record,failed,[{"status":"in_progress"}],True),"extend")
        self.assertEqual(recovery_dispatch_action(record,{"status":"in_progress"},[],True),"extend")

    def test_safe_retry_clears_only_the_failed_dispatch_lease(self):
        record={"status":"dispatching","attempt":1,"dispatch_authorized":False,
            "queue_run_id":"41","queue_run_url":"https://github.com/o/r/actions/runs/41",
            "lease_until":"2026-12-16T08:00:00Z","request_id":"request-1","request_digest":"a"*64}
        updated=requeue_failed_dispatch(record,epoch("2026-12-16T07:30:00Z"))
        self.assertEqual(updated["status"],"queued")
        self.assertTrue(updated["retry_safe"])
        self.assertEqual(updated["attempt"],2)
        self.assertEqual(updated["retry_at"],"2026-12-16T07:30:00Z")
        self.assertNotIn("queue_run_id",updated)
        self.assertNotIn("queue_run_url",updated)
        self.assertNotIn("lease_until",updated)
        self.assertNotIn("dispatch_authorized",updated)


class SerializedInboxSelfDispatchTests(unittest.TestCase):
    def make_request(self, *, operation="workflow.dispatch", repository="mojtaba-arvin/github-agent-gateway",
                     workflow="gateway-inbox-queue.yml", ref="main", scan_mode="recovery_only"):
        return SimpleNamespace(
            operation=operation,
            repository=repository,
            params={"workflow": workflow, "ref": ref, "inputs": {"scan_mode": scan_mode}},
        )

    def test_exact_queue_and_manual_review_dispatches_are_detected(self):
        self.assertTrue(is_serialized_inbox_self_dispatch(
            self.make_request(), "mojtaba-arvin/github-agent-gateway"
        ))
        self.assertTrue(is_serialized_inbox_self_dispatch(
            self.make_request(workflow=".github/workflows/gateway-inbox-queue.yml"),
            "mojtaba-arvin/github-agent-gateway",
        ))
        self.assertTrue(is_serialized_inbox_self_dispatch(
            self.make_request(workflow="gateway-inbox-manual-review.yml"),
            "mojtaba-arvin/github-agent-gateway",
        ))
        self.assertTrue(is_serialized_inbox_self_dispatch(self.make_request(scan_mode="active_queue"), "mojtaba-arvin/github-agent-gateway"))
        self.assertTrue(is_serialized_inbox_self_dispatch(self.make_request(scan_mode="all"), "mojtaba-arvin/github-agent-gateway"))

    def test_unrelated_dispatches_do_not_suppress_queue_continuation(self):
        repository = "mojtaba-arvin/github-agent-gateway"
        self.assertFalse(is_serialized_inbox_self_dispatch(self.make_request(repository="other/repo"), repository))
        self.assertFalse(is_serialized_inbox_self_dispatch(self.make_request(workflow="other.yml"), repository))
        self.assertFalse(is_serialized_inbox_self_dispatch(self.make_request(ref="feature"), repository))
        self.assertFalse(is_serialized_inbox_self_dispatch(self.make_request(operation="rest.refs.delete"), repository))

    def test_queue_continuation_skips_for_any_same_group_inbox_dispatch(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn("self_dispatches_inbox", workflow)
        self.assertIn("gateway_recovery_request_id:", workflow)
        self.assertIn("inputs.gateway_recovery_request_id", workflow)
        self.assertIn("orphan_reconcile", workflow)
        self.assertIn("orphan_grace_minutes", workflow)
        preview = (root / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        self.assertIn("issue-${{ inputs.issue_number || github.event.issue.number }}", preview)
        source = (root / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("queue_continuation_decision", workflow)
        self.assertIn("steps.wakeup.outputs.dispatch == 'true'", workflow)
        self.assertNotIn("steps.recovery.outputs.skip", workflow)
        self.assertIn("same-group inbox dispatch is already pending", source)


    def test_active_queue_recovery_runs_on_an_independent_schedule(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        recovery = (root / ".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        self.assertNotIn("  recover:", workflow)
        self.assertNotIn("recovery-dispatch:", workflow)
        self.assertNotIn("\n  apply:", workflow)
        self.assertNotIn("needs: discover", workflow)
        self.assertNotIn("  continue:", workflow)
        discover = workflow.split("  discover:", 1)[1]
        self.assertIn("actions: write", discover)
        self.assertIn("Dispatch admitted Apply requests asynchronously", discover)
        self.assertIn("QUEUE: ${{ steps.scan.outputs.queue }}", discover)
        self.assertNotIn("needs.recover.result", workflow)
        self.assertIn("queue_continuation_decision", discover)
        self.assertEqual(discover.count("actions/workflows/gateway-inbox-queue.yml/dispatches"), 1)
        self.assertIn("gateway-target-workflow-observer.yml/dispatches", discover)
        self.assertIn("Next serialized queue scan dispatch accepted at", discover)
        self.assertNotIn("wake-observer:", workflow)
        self.assertIn('    - cron: "*/5 * * * *"', recovery)
        self.assertIn("gateway_reconcile_issue_number:", recovery)
        self.assertIn("&& 'targeted_reconcile' || 'recovery_only' }}", recovery)
        self.assertIn("GATEWAY_RECONCILE_ISSUE_NUMBER: ${{ github.event_name == 'workflow_dispatch' && inputs.gateway_reconcile_issue_number || '' }}", recovery)
        self.assertIn("GATEWAY_RECOVERY_REQUEST_ID: ${{ github.event_name == 'workflow_dispatch' && inputs.gateway_recovery_request_id || '' }}", recovery)
        self.assertNotIn("\nconcurrency:\n  group: gateway-inbox-lease-recovery", recovery)
        recover_job = recovery.split("  recover:\n", 1)[1].split("  reconcile:\n", 1)[0]
        reconcile_job = recovery.split("  reconcile:\n", 1)[1]
        self.assertIn("group: gateway-stale-run-recovery", recover_job)
        self.assertIn("timeout-minutes: 10", recover_job)
        self.assertIn("needs: recover", reconcile_job)
        self.assertIn("group: gateway-inbox-dispatch-reconciliation", reconcile_job)
        self.assertIn("timeout-minutes: 5", reconcile_job)
        self.assertIn("Reconcile dispatching records without occupying stale-run recovery", reconcile_job)
    def test_active_queue_leaves_dispatching_lease_recovery_to_recovery_scan(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('if scan_mode not in {"recovery_only","targeted_reconcile","all"}:', source)

class OrphanReconciliationScheduleTests(unittest.TestCase):
    def test_orphan_reconciliation_runs_on_a_separate_periodic_schedule(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn('    - cron: "13,43 * * * *"', workflow)
        self.assertIn("github.event.schedule == '13,43 * * * *' && 'orphan_reconcile'", workflow)
        self.assertNotIn("github.event.schedule == '17 3 * * *' && 'all'", workflow)



    def test_orphan_reconciliation_bounds_preview_run_inventory(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("ORPHAN_PREVIEW_RUN_PAGE_SIZE=20", source)
        self.assertIn("MAX_WORKFLOW_RUN_PAGES=10", source)
        self.assertIn("per_page={ORPHAN_PREVIEW_RUN_PAGE_SIZE}", source)
        self.assertIn("range(MAX_WORKFLOW_RUN_PAGES)", source)
        self.assertIn("returnresult,False", source.replace(" ", ""))
        self.assertIn("PREVIEW_RUN_INVENTORY_INCOMPLETE", source)


class BoundedPreviewWorkflowRunInventoryTests(unittest.TestCase):
    def preview_run(self, number):
        repository="mojtaba-arvin/github-agent-gateway"
        return {
            "event":"issues",
            "repository":{"full_name":repository},
            "path":".github/workflows/gateway-inbox-preview.yml@refs/heads/main",
            "display_title":f"Gateway Issue Inbox preview / issue-{number}",
            "status":"completed",
            "conclusion":"success",
            "html_url":f"https://github.com/{repository}/actions/runs/{number+1000}",
        }

    def test_inventory_stops_when_all_candidate_issues_are_correlated(self):
        repository="mojtaba-arvin/github-agent-gateway"
        page={"workflow_runs":[self.preview_run(123)]}
        link={"link":'<https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/actions/workflows/gateway-inbox-preview.yml/runs?page=2>; rel="next"'}
        with patch("scripts.process_gateway_queue.api",return_value=(page,link)) as api_mock:
            runs,complete=workflow_run_pages(
                "token","/repos/mojtaba-arvin/github-agent-gateway/actions/workflows/gateway-inbox-preview.yml/runs",
                repository,"1485549376",{123}
            )
        self.assertTrue(complete)
        self.assertEqual(len(runs),1)
        api_mock.assert_called_once()

    def test_page_cap_returns_incomplete_inventory_without_raising(self):
        repository="mojtaba-arvin/github-agent-gateway"
        page={"workflow_runs":[self.preview_run(999)]}
        def response(_token,_method,path):
            page_number=int(path.rsplit("page=",1)[1]) if "page=" in path else 1
            next_page=page_number+1
            return page,{"link":f'<https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/actions/workflows/gateway-inbox-preview.yml/runs?page={next_page}>; rel="next"'}
        with patch("scripts.process_gateway_queue.api",side_effect=response) as api_mock:
            runs,complete=workflow_run_pages(
                "token","/repos/mojtaba-arvin/github-agent-gateway/actions/workflows/gateway-inbox-preview.yml/runs",
                repository,"1485549376",{123}
            )
        self.assertFalse(complete)
        self.assertEqual(api_mock.call_count,10)

    def test_incomplete_inventory_is_manual_review_only(self):
        issue={
            "number":123,"state":"open","created_at":"2026-12-12T17:00:00Z",
            "body":"gateway-request:v1\\n{}","labels":[{"name":"gateway-request"}],
        }
        result=orphan_inbox_diagnosis(
            issue,[],[],"mojtaba-arvin/github-agent-gateway",1797150000,10,False
        )
        self.assertEqual(result["status"],"PREVIEW_RUN_INVENTORY_INCOMPLETE")
        self.assertFalse(result["retry_authorized"])
        self.assertEqual(result["workflow_run"],"")


class BatchAuthorizationTests(unittest.TestCase):
    def record(self, **overrides):
        value = {
            "schema_version": 1,
            "batch_id": "gh005-batch-20261214-01",
            "target_repository": "owner/repo",
            "default_branch": "main",
            "expected_default_branch_sha": "a" * 40,
            "non_atomic_sha_preflight_acknowledged": True,
            "refs": [
                {"ref": "heads/fix/one", "expected_sha": "b" * 40, "disposition": "DELETE"},
                {"ref": "heads/docs/two", "expected_sha": "c" * 40, "disposition": "DISCARD"},
            ],
        }
        value.update(overrides)
        return value

    def authorization_issue(self, record=None, state="closed", author_id=7):
        body = "gateway-authorization:v1\n" + json.dumps(
            self.record() if record is None else record, sort_keys=True, separators=(",", ":")
        )
        return {
            "number": 321,
            "state": state,
            "user": {"type": "User", "id": author_id},
            "body": body,
        }

    def request(self, **overrides):
        params = {
            "batch_authorization_issue_number": 321,
            "batch_authorization_sha256": hashlib.sha256(
                self.authorization_issue()["body"].encode("utf-8")
            ).hexdigest(),
            "batch_authorization_default_branch": "main",
            "ref": "heads/fix/one",
            "expected_sha": "b" * 40,
            "expected_default_branch_sha": "a" * 40,
            "lifecycle_disposition": "DELETE",
        }
        params.update(overrides)
        return SimpleNamespace(operation="rest.refs.delete", repository="owner/repo", params=params)

    def verify(self, record=None, state="closed", author_id=7, request=None):
        issue = self.authorization_issue(record, state, author_id)
        if request is None:
            digest = hashlib.sha256(issue["body"].encode("utf-8")).hexdigest()
            request = self.request(batch_authorization_sha256=digest)
        with patch("scripts.process_gateway_queue.api", return_value=(issue, {})):
            return validate_batch_authorization(
                "token", "gateway-owner", "gateway", request, {"id": 7}
            )

    def test_owner_standing_policy_replaces_user_auth_issue_for_owned_target(self):
        request = SimpleNamespace(
            operation="rest.refs.delete",
            repository="mojtaba-arvin/example-repo",
            params={"ref": "heads/fix/one", "expected_sha": "b" * 40},
        )
        result = validate_batch_authorization(
            "token", "gateway-owner", "gateway", request,
            {"id": 6056661, "login": "mojtaba-arvin"},
        )
        self.assertEqual(result["authorization_type"], "owner_standing_policy")
        self.assertEqual(result["policy_version"], "owner-branch-lifecycle-authorization:v1")

    def test_owner_standing_policy_does_not_cover_other_repository_owners(self):
        request = SimpleNamespace(
            operation="rest.refs.delete",
            repository="another-owner/example-repo",
            params={"ref": "heads/fix/one", "expected_sha": "b" * 40},
        )
        self.assertIsNone(validate_batch_authorization(
            "token", "gateway-owner", "gateway", request,
            {"id": 6056661, "login": "mojtaba-arvin"},
        ))

    def test_exact_closed_batch_record_authorizes_one_matching_child(self):
        result = self.verify()
        self.assertEqual(result["issue_number"], 321)
        self.assertEqual(result["batch_id"], "gh005-batch-20261214-01")
        self.assertEqual(result["target_repository"], "owner/repo")
        self.assertEqual(result["expected_default_branch_sha"], "a" * 40)

    def test_batch_authorization_rejects_actor_state_and_digest_mismatches(self):
        with self.assertRaisesRegex(ValueError, "author does not match"):
            self.verify(author_id=8)
        with self.assertRaisesRegex(ValueError, "must be closed"):
            self.verify(state="open")
        issue = self.authorization_issue()
        request = self.request(batch_authorization_sha256="d" * 64)
        with patch("scripts.process_gateway_queue.api", return_value=(issue, {})):
            with self.assertRaisesRegex(ValueError, "body changed"):
                validate_batch_authorization("token", "gateway-owner", "gateway", request, {"id": 7})

    def test_batch_authorization_rejects_target_default_sha_and_child_tuple_mismatches(self):
        cases = [
            (self.record(target_repository="owner/other"), self.request(), "target repository"),
            (self.record(expected_default_branch_sha="e" * 40), self.request(), "default-branch SHA"),
            (self.record(default_branch="trunk"), self.request(), "default-branch name"),
            (self.record(), self.request(ref="heads/not-in-batch"), "not present"),
            (self.record(), self.request(expected_sha="f" * 40), "branch SHA"),
            (self.record(), self.request(lifecycle_disposition="DISCARD"), "disposition"),
        ]
        for record, request, message in cases:
            request.params["batch_authorization_sha256"] = hashlib.sha256(
                self.authorization_issue(record)["body"].encode("utf-8")
            ).hexdigest()
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.verify(record=record, request=request)

    def test_batch_authorization_accepts_safe_nested_default_branch(self):
        record = self.record(default_branch="research/reboot-core")
        issue = self.authorization_issue(record)
        digest = hashlib.sha256(issue["body"].encode("utf-8")).hexdigest()
        request = self.request(
            batch_authorization_default_branch="research/reboot-core",
            batch_authorization_sha256=digest,
        )
        with patch("scripts.process_gateway_queue.api", return_value=(issue, {})):
            result = validate_batch_authorization(
                "token", "gateway-owner", "gateway", request, {"id": 7}
            )
        self.assertEqual(result["expected_default_branch_sha"], "a" * 40)

    def test_batch_authorization_rejects_unsafe_nested_default_branch_components(self):
        for branch in (
            "../main",
            "research//reboot-core",
            "research/../main",
            "research/.hidden",
            "research/reboot-core.lock",
            "research/reboot-core/",
        ):
            record = self.record(default_branch=branch)
            issue = self.authorization_issue(record)
            digest = hashlib.sha256(issue["body"].encode("utf-8")).hexdigest()
            request = self.request(
                batch_authorization_default_branch=branch,
                batch_authorization_sha256=digest,
            )
            with patch("scripts.process_gateway_queue.api", return_value=(issue, {})):
                with self.subTest(branch=branch), self.assertRaisesRegex(
                    ValueError, "default branch is invalid"
                ):
                    validate_batch_authorization(
                        "token", "gateway-owner", "gateway", request, {"id": 7}
                    )

    def test_batch_authorization_rejects_duplicate_refs_and_missing_non_atomic_acknowledgement(self):
        duplicate = self.record()
        duplicate["refs"].append(dict(duplicate["refs"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate branch ref"):
            self.verify(record=duplicate)
        missing_ack = self.record(non_atomic_sha_preflight_acknowledged=False)
        with self.assertRaisesRegex(ValueError, "non-atomic"):
            self.verify(record=missing_ack)

    def test_batch_authorization_rejects_malformed_and_single_entry_records(self):
        for record in (
            self.record(refs=[{"ref": "heads/fix/one", "expected_sha": "b" * 40, "disposition": "DELETE"}]),
            self.record(refs=[{"ref": "heads/../bad", "expected_sha": "b" * 40, "disposition": "DELETE"},
                              {"ref": "heads/docs/two", "expected_sha": "c" * 40, "disposition": "DISCARD"}]),
        ):
            with self.subTest(record=record), self.assertRaises(ValueError):
                self.verify(record=record)

    def test_single_ref_requests_without_batch_reference_remain_supported(self):
        request = SimpleNamespace(operation="rest.refs.delete", repository="owner/repo", params={
            "ref": "heads/fix/one", "expected_sha": "b" * 40,
            "expected_default_branch_sha": "a" * 40, "lifecycle_disposition": "DELETE",
        })
        self.assertIsNone(self.verify(request=request))


    def test_batch_authorization_is_verified_before_queue_lease_and_dispatch(self):
        source = (Path(__file__).resolve().parents[1] / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("BATCH_AUTHORIZATION_INVALID", source)
        self.assertIn('record["batch_authorization"]=batch_authorization', source)
        self.assertLess(
            source.index("batch_authorization=validate_batch_authorization(token,owner,name,request,actor)"),
            source.index('record.update(status="dispatching"'),
        )

class TerminalInboxLifecycleTests(unittest.TestCase):
    def test_deterministic_duplicate_result_is_parsed_and_closed_not_planned(self):
        body = "\n".join([
            "gateway-result:v1", "", "Request: request-duplicate-1",
            "Status: duplicate",
            "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/42",
        ])
        parsed = parse_result(body)
        self.assertEqual(parsed["status"], "duplicate")
        comments = [{"id": 99, "user": {"login": "github-actions[bot]"}, "body": body}]
        record = {"request_id": "request-duplicate-1", "status": "queued"}
        terminal = terminal_record(record, comments)
        self.assertEqual(terminal["status"], "failed")
        self.assertEqual(terminal["terminal_status"], "duplicate")
        self.assertEqual(terminal["terminal_result_comment_id"], "99")

    def test_idempotency_scope_is_target_and_operation_scoped(self):
        request = SimpleNamespace(operation="workflow.dispatch", repository="Owner/Repo",
            params={"idempotency_key": "same-key"})
        self.assertEqual(idempotency_scope_for_request(request),
            ("workflow.dispatch", "owner/repo", "same-key"))
        other_target = SimpleNamespace(operation="workflow.dispatch", repository="owner/other",
            params={"idempotency_key": "same-key"})
        self.assertNotEqual(idempotency_scope_for_request(request), idempotency_scope_for_request(other_target))
        no_key = SimpleNamespace(operation="workflow.dispatch", repository="owner/repo", params={})
        self.assertIsNone(idempotency_scope_for_request(no_key))

    def test_invalid_queue_record_is_removed_from_active_index_and_audited_once(self):
        issue = {"number": 123, "labels": [{"name": "gateway-request"}]}
        comment = {"id": 456}
        record = {"request_id": "request-invalid-123", "status": "queued"}
        with patch("scripts.process_gateway_queue.api") as api_mock:
            with patch("scripts.process_gateway_queue.index_manual_review") as index_mock:
                quarantine_request("token", "owner", "repo", "owner/repo", "1",
                issue, comment, record, [], "INVALID_REQUEST_CONTRACT",
                "request contract no longer validates", [])
        self.assertEqual(record["status"], "manual_review")
        index_mock.assert_called_once()
        calls = [call.args for call in api_mock.call_args_list]
        self.assertTrue(any(call[1] == "PATCH" and "/issues/comments/456" in call[2] for call in calls))
        self.assertTrue(any(call[1] == "POST" and "/issues/123/comments" in call[2] for call in calls))

    def test_duplicate_finalization_publishes_result_closes_and_removes_queue_label(self):
        issue = {"number": 124, "labels": [{"name": "gateway-request"}]}
        comment = {"id": 457}
        record = {"request_id": "request-duplicate-124", "status": "queued"}
        with patch.dict("os.environ", {"GITHUB_RUN_ID": "42", "GITHUB_SERVER_URL": "https://github.com"}):
            with patch("scripts.process_gateway_queue.api") as api_mock:
                with patch("scripts.process_gateway_queue.close_terminal_issue") as close_mock:
                    api_mock.return_value = ({"id": 999}, {})
                    finalize_duplicate_request("token", "owner", "repo", "owner/repo",
                        issue, comment, record, 123)
                    self.assertEqual(record["status"], "failed")
                    self.assertEqual(record["terminal_status"], "duplicate")
                    close_mock.assert_called_once_with("token", "owner", "repo", 124, "duplicate", issue_labels=issue["labels"])
                    calls = [call.args for call in api_mock.call_args_list]
                    self.assertTrue(any(call[1] == "POST" and "/issues/124/comments" in call[2] for call in calls))
                    result_body = next(call[3]["body"] for call in calls if call[1] == "POST" and "/issues/124/comments" in call[2])
                    self.assertIn("Request digest:", result_body)
                    self.assertIn("Target repository:", result_body)
                    self.assertIn("Preview workflow run:", result_body)
                    self.assertIn("Queue workflow run:", result_body)
                    self.assertFalse(any(call[1] == "DELETE" for call in calls))


class PreviewAdmissionLifecycleTests(unittest.TestCase):
    def test_preview_recovers_stale_queue_workers_before_dispatch(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        recovery=(root/"scripts/recover_stale_queue_runs.py").read_text(encoding="utf-8")
        self.assertNotIn("gateway-inbox-queue-wakeup", workflow)
        self.assertNotIn("python scripts/recover_stale_queue_runs.py", workflow)
        dispatch = workflow.split("Dispatch durable Apply queue scan directly from the admitted preview run", 1)[1]
        self.assertIn("if: steps.enqueue.outputs.queued == 'true'", dispatch)
        self.assertIn("actions/workflows/gateway-inbox-queue.yml/dispatches", dispatch)
        recovery_workflow = (root/".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "*/5 * * * *"', recovery_workflow)
        self.assertIn("python scripts/recover_stale_queue_runs.py", recovery_workflow)
        self.assertIn("dispatch_required",recovery)
        self.assertIn("STALE_QUEUED_RUN_AGE_SECONDS",recovery)

    def test_preview_closes_deterministic_rejections_and_indexes_uncertain_results(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        self.assertIn("ERROR_STAGE", workflow)
        self.assertIn("state_reason=not_planned", workflow)
        self.assertIn("gateway-result-unconfirmed", workflow)
        self.assertNotIn("name=gateway-manual-review", workflow)
        self.assertIn("gateway-inbox:v1", workflow)
        self.assertIn("retry_authorized", workflow)
        self.assertIn("steps.enqueue.outputs.queued != 'true'", workflow)


class AsynchronousApplyDispatchTests(unittest.TestCase):
    def sample_request(self, request_id="sample-queue-request"):
        return {
            "issue_number": 6753,
            "issue_labels": ["gateway-request"],
            "request_id": request_id,
            "request_digest": "a" * 64,
            "actor_id": 6056661,
            "repository": "mojtaba-arvin/video-service",
            "idempotency_key": "",
            "operation": "rest.refs.delete",
            "queue_attempt": 2,
            "gateway_sha": "b" * 40,
            "queue_run_id": 9001,
            "preview_run_url": "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/8001",
        }

    def test_dispatch_payload_preserves_admission_identity_and_attempt(self):
        from scripts.dispatch_gateway_apply import build_dispatch_payload
        payload = build_dispatch_payload(self.sample_request())
        self.assertEqual(payload["ref"], "main")
        self.assertEqual(payload["inputs"]["issue_number"], "6753")
        self.assertEqual(payload["inputs"]["actor_id"], "6056661")
        self.assertEqual(payload["inputs"]["queue_attempt"], "2")
        self.assertEqual(payload["inputs"]["queue_run_id"], "9001")
        self.assertEqual(payload["inputs"]["preview_run_url"], "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/8001")
        self.assertEqual(payload["inputs"]["gateway_sha"], "b" * 40)
        self.assertEqual(payload["inputs"]["request_digest"], "a" * 64)

    def test_dispatch_payload_rejects_invalid_admission_sha_digest_and_request_id(self):
        from scripts.dispatch_gateway_apply import build_dispatch_payload
        request = self.sample_request()
        request["gateway_sha"] = "main"
        with self.assertRaises(ValueError):
            build_dispatch_payload(request)
        request = self.sample_request()
        request["request_digest"] = "bad"
        with self.assertRaises(ValueError):
            build_dispatch_payload(request)
        request = self.sample_request("short")
        with self.assertRaises(ValueError):
            build_dispatch_payload(request)
        request = self.sample_request()
        request["preview_run_url"] = "https://evil.example/mojtaba-arvin/github-agent-gateway/actions/runs/8001"
        with self.assertRaises(ValueError):
            build_dispatch_payload(request)

    def test_dispatch_requests_launches_one_independent_apply_run_per_request(self):
        import json
        from scripts.dispatch_gateway_apply import dispatch_requests
        from types import SimpleNamespace
        calls = []
        def runner(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(returncode=0)
        accepted, failures = dispatch_requests(
            [self.sample_request("first-request"), self.sample_request("second-request")],
            "mojtaba-arvin/github-agent-gateway",
            runner=runner,
        )
        self.assertEqual(accepted, ["first-request", "second-request"])
        self.assertEqual(failures, [])
        self.assertEqual(len(calls), 2)
        for command, kwargs in calls:
            self.assertIn("actions/workflows/gateway-inbox-apply.yml/dispatches", command[-1])
            self.assertEqual(command[1:4], ["api", "--method", "POST"])
            self.assertEqual(json.loads(kwargs["input"])["ref"], "main")

    def test_queued_target_run_does_not_block_later_independent_apply_dispatch(self):
        from scripts.dispatch_gateway_apply import dispatch_requests
        from types import SimpleNamespace
        first = self.sample_request("queued-target-request")
        second = self.sample_request("independent-target-request")
        second["repository"] = "mojtaba-arvin/health-monitoring-helmet"
        target_state = {"status": "queued", "jobs_started": False}
        calls = []

        def runner(command, **kwargs):
            if calls:
                self.assertEqual(target_state["status"], "queued")
                self.assertFalse(target_state["jobs_started"])
            calls.append((command, kwargs))
            return SimpleNamespace(returncode=0)

        accepted, failures = dispatch_requests(
            [first, second],
            "mojtaba-arvin/github-agent-gateway",
            runner=runner,
        )
        self.assertEqual(accepted, ["queued-target-request", "independent-target-request"])
        self.assertEqual(failures, [])
        self.assertEqual(len(calls), 2)
        self.assertEqual(target_state, {"status": "queued", "jobs_started": False})

    def test_dispatch_failure_is_reported_without_suppressing_later_requests(self):
        from scripts.dispatch_gateway_apply import dispatch_requests
        from types import SimpleNamespace
        outcomes = [1, 0]
        def runner(command, **kwargs):
            return SimpleNamespace(returncode=outcomes.pop(0))
        accepted, failures = dispatch_requests(
            [self.sample_request("failed-request"), self.sample_request("accepted-request")],
            "mojtaba-arvin/github-agent-gateway",
            runner=runner,
        )
        self.assertEqual(accepted, ["accepted-request"])
        self.assertEqual(failures, [{
            "request_id": "failed-request",
            "error": "workflow_dispatch was not accepted",
            "outcome_ambiguous": True,
        }])

    def test_per_request_dispatch_failure_keeps_batch_job_successful_and_reports_ids(self):
        import json
        from scripts import dispatch_gateway_apply
        request = AsynchronousApplyDispatchTests().sample_request("valid-request-123")
        malformed = dict(request, request_id="malformed-request-123", preview_run_url="not-a-url")
        with tempfile.TemporaryDirectory() as directory:
            summary_path = Path(directory) / "summary.md"
            with patch.dict(os.environ, {
                "QUEUE": json.dumps([malformed, request]),
                "GITHUB_REPOSITORY": "mojtaba-arvin/github-agent-gateway",
                "DEFERRED_REQUEST_IDS": json.dumps(["deferred-request-456"]),
                "GATEWAY_DISPATCH_MAX_WORKERS": "7",
                "GITHUB_STEP_SUMMARY": str(summary_path),
            }):
                with patch.object(dispatch_gateway_apply, "dispatch_requests", return_value=(
                    ["valid-request-123"], [{"request_id": "malformed-request-123", "error": "preview_run_url is invalid"}]
                )) as dispatch_mock:
                    self.assertEqual(dispatch_gateway_apply.main(), 0)
            dispatch_mock.assert_called_once_with(
                [malformed, request], "mojtaba-arvin/github-agent-gateway", max_workers=7
            )
            summary = summary_path.read_text(encoding="utf-8")
            self.assertIn("Dispatch worker limit: 7", summary)
            self.assertIn("Selected:", summary)
            self.assertIn("Dispatched:", summary)
            self.assertIn("Failed:", summary)
            self.assertIn("Ambiguous:", summary)
            self.assertIn("Deferred:", summary)
            self.assertIn("malformed-request-123", summary)
            self.assertIn("valid-request-123", summary)
            self.assertIn("deferred-request-456", summary)

    def test_invalid_preview_metadata_is_finalized_as_terminal_rejection(self):
        from scripts.dispatch_gateway_apply import finalize_validation_failure
        from scripts.process_gateway_queue import render
        request = AsynchronousApplyDispatchTests().sample_request("invalid-preview-request")
        record = {
            "request_id": request["request_id"],
            "request_digest": request["request_digest"],
            "status": "dispatching",
            "repository": request["repository"],
            "preview_run": request["preview_run_url"],
        }
        marker = {"id": 456, "body": render(record)}
        with patch.dict(os.environ, {
            "GH_TOKEN": "test-token",
            "GITHUB_REPOSITORY": "mojtaba-arvin/github-agent-gateway",
            "GITHUB_RUN_ID": "9002",
            "GITHUB_SERVER_URL": "https://github.com",
        }):
            with patch("scripts.process_gateway_queue.api", side_effect=[
                ([marker], {}), ({"id": 789}, {}), ({}, {}), ({}, {}),
            ]) as api_mock:
                with patch("scripts.process_gateway_queue.close_terminal_issue") as close_mock:
                    finalize_validation_failure(request, {"error": "preview_run_url is invalid"})
        posted = api_mock.call_args_list[1].args[3]["body"]
        patched = api_mock.call_args_list[2].args[3]["body"]
        self.assertIn("Status: rejected", posted)
        self.assertIn('"terminal_status": "rejected"', patched)
        self.assertIn('"status": "failed"', patched)
        close_mock.assert_called_once_with("test-token", "mojtaba-arvin", "github-agent-gateway", 6753, "rejected", issue_labels=["gateway-request"])
    def test_forty_request_backlog_reports_exact_batch_and_target_deferrals(self):
        same_target=set()
        same_target_results=[queue_batch_slot_disposition(0 if i==0 else 1,same_target,"owner/hot") for i in range(40)]
        self.assertEqual(same_target_results.count("selected"),1)
        self.assertEqual(same_target_results.count("target_serialization"),39)
        self.assertEqual(same_target_results.count("batch_limit"),0)

        independent=set()
        independent_results=[queue_batch_slot_disposition(i,independent,f"owner/repo-{i}") for i in range(40)]
        self.assertEqual(independent_results.count("selected"),MAX_BATCH)
        self.assertEqual(independent_results.count("batch_limit"),40-MAX_BATCH)
        self.assertEqual(independent_results.count("target_serialization"),0)

    def test_queue_batch_slot_rejects_malformed_ready_count(self):
        with self.assertRaises(ValueError):
            queue_batch_slot_disposition(-1,set(),"owner/repo")


    def test_preview_rejection_report_heredoc_closes_at_shell_column_zero(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        report = workflow.split("Report rejected request without echoing its contents", 1)[1].split(
            "\n      - name: Dispatch durable Apply queue scan", 1
        )[0]
        self.assertIn("\n          PY\n", report)
        self.assertNotIn("\n              PY\n", report)


class QueueMarkerHistoryTests(unittest.TestCase):
    def test_retry_marker_restores_immutable_preview_from_admission_history(self):
        preview_url = "https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/50515592293"
        digest = "a" * 64
        sha = "b" * 40
        markers = [
            ({"id": 1}, {
                "status": "dispatching", "request_id": "capacity-preview-wake-telemetry-smoke-20261219-01",
                "request_digest": digest, "actor_id": "6056661", "repository": "mojtaba-arvin/github-agent-gateway",
                "gateway_sha": sha, "preview_run": preview_url, "idempotency_key": "", "operation": "rest.repository.metadata.get",
            }),
            ({"id": 2}, {
                "status": "queued", "retry_safe": True, "attempt": 1, "retry_at": "2026-12-19T17:45:44Z",
                "request_id": "capacity-preview-wake-telemetry-smoke-20261219-01",
                "request_digest": digest, "actor_id": "6056661", "repository": "mojtaba-arvin/github-agent-gateway",
                "gateway_sha": sha, "idempotency_key": "", "operation": "rest.repository.metadata.get",
                "rate_limit": {"http_status": "403", "remaining": "0"},
            }),
        ]

        merged = merge_queue_marker_history(markers)

        self.assertEqual(merged["status"], "queued")
        self.assertTrue(merged["retry_safe"])
        self.assertEqual(merged["attempt"], 1)
        self.assertEqual(merged["preview_run"], preview_url)
        self.assertEqual(merged["rate_limit"]["remaining"], "0")
        self.assertEqual(merged["gateway_sha"], sha)


    def test_explicit_retry_preserves_admission_identity_and_rate_limit_attempt(self):
        old_preview="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/100"
        retry_preview="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/200"
        digest="a"*64
        admitted_sha="b"*40
        identity={"request_id":"retry-identity-01","request_digest":digest,"actor_id":"6056661",
            "repository":"mojtaba-arvin/github-agent-gateway","idempotency_key":"key-1",
            "operation":"rest.releases.publish_from_workflow"}
        prior=dict(identity,status="queued",dispatch_authorized=False,attempt=3,retry_safe=True,
            queue_reason="recovery_dispatch_not_accepted",gateway_sha=admitted_sha,
            preview_run=old_preview,rate_limit={"http_status":"403","remaining":"0"})
        updated=restore_retry_admission_record(
            [({"id":1},prior)],identity,retry_preview,"c"*40,"2026-12-20T18:30:00Z",[],
            "mojtaba-arvin/github-agent-gateway")
        self.assertEqual(updated["gateway_sha"],admitted_sha)
        self.assertEqual(updated["preview_run"],old_preview)
        self.assertEqual(updated["retry_preview_run"],retry_preview)
        self.assertEqual(updated["retry_preview_gateway_sha"],"c"*40)
        self.assertEqual(updated["attempt"],3)
        self.assertTrue(updated["retry_safe"])
        self.assertEqual(updated["queue_reason"],"recovery_dispatch_not_accepted")
        self.assertTrue(updated["dispatch_authorized"])

    def test_explicit_retry_without_prior_queue_marker_starts_fresh_admission(self):
        retry_preview="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/200"
        retry_sha="c"*40
        retry_at="2026-12-21T03:00:00Z"
        identity={"request_id":"retry-new-request-03","request_digest":"a"*64,"actor_id":"6056661",
            "repository":"mojtaba-arvin/github-agent-gateway","idempotency_key":"",
            "operation":"rest.refs.delete"}
        prior_diagnosis={"request_id":"retry-old-request-02","status":"REQUEST_REJECTED",
            "retry_authorized":False}
        updated=restore_retry_admission_record([],identity,retry_preview,retry_sha,retry_at,
            [prior_diagnosis],"mojtaba-arvin/github-agent-gateway")
        self.assertEqual(updated["request_id"],identity["request_id"])
        self.assertEqual(updated["request_digest"],identity["request_digest"])
        self.assertEqual(updated["gateway_sha"],retry_sha)
        self.assertEqual(updated["preview_run"],retry_preview)
        self.assertEqual(updated["retry_at"],retry_at)
        self.assertEqual(updated["attempt"],0)
        self.assertEqual(updated["status"],"queued")
        self.assertEqual(updated["queue_reason"],"initial_admission")
        self.assertTrue(updated["dispatch_authorized"])
        self.assertTrue(dispatch_is_authorized(updated))
        self.assertNotIn("retry_preview_run",updated)

    def test_explicit_retry_restores_missing_initial_admission_reason(self):
        old_preview="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/100"
        retry_preview="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/200"
        identity={"request_id":"retry-missing-reason-05","request_digest":"a"*64,"actor_id":"6056661",
            "repository":"mojtaba-arvin/github-agent-gateway","idempotency_key":"key-1",
            "operation":"bootstrap.adoption"}
        prior=dict(identity,status="queued",dispatch_authorized=True,attempt=0,
            gateway_sha="b"*40,preview_run=old_preview)
        updated=restore_retry_admission_record(
            [({"id":1},prior)],identity,retry_preview,"c"*40,"2026-12-21T03:00:00Z",[],
            "mojtaba-arvin/github-agent-gateway")
        self.assertEqual(updated["queue_reason"],"initial_admission")
        self.assertTrue(dispatch_is_authorized(updated))

    def test_explicit_retry_without_prior_queue_marker_still_rejects_manual_review(self):
        retry_preview="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/200"
        identity={"request_id":"retry-quarantined-request-04","request_digest":"a"*64,"actor_id":"6056661",
            "repository":"mojtaba-arvin/github-agent-gateway","idempotency_key":"",
            "operation":"rest.refs.delete"}
        with self.assertRaisesRegex(ValueError,"quarantined or terminal"):
            restore_retry_admission_record([],identity,retry_preview,"c"*40,"2026-12-21T03:00:00Z",
                [{"request_id":identity["request_id"],"status":"MANUAL_REVIEW_REQUIRED",
                  "retry_authorized":False}],"mojtaba-arvin/github-agent-gateway")

    def test_explicit_retry_rejects_manual_review_and_preserves_fail_closed_identity(self):
        preview="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/100"
        identity={"request_id":"retry-identity-02","request_digest":"a"*64,"actor_id":"6056661",
            "repository":"mojtaba-arvin/github-agent-gateway","idempotency_key":"",
            "operation":"rest.repository.metadata.get"}
        prior=dict(identity,status="queued",gateway_sha="b"*40,preview_run=preview)
        with self.assertRaisesRegex(ValueError,"quarantined or terminal"):
            restore_retry_admission_record([({"id":1},prior)],identity,preview,"c"*40,
                "2026-12-20T18:30:00Z",[{"request_id":identity["request_id"],
                "status":"MANUAL_REVIEW_REQUIRED","retry_authorized":False}],
                "mojtaba-arvin/github-agent-gateway")
        conflicting=dict(prior,gateway_sha="d"*40)
        with self.assertRaisesRegex(ValueError,"immutable field gateway_sha"):
            restore_retry_admission_record([({"id":1},prior),({"id":2},conflicting)],
                identity,preview,"c"*40,"2026-12-20T18:30:00Z",[],
                "mojtaba-arvin/github-agent-gateway")

    def test_conflicting_immutable_preview_history_fails_closed(self):
        markers = [
            ({"id": 1}, {"status": "dispatching", "preview_run": "https://github.com/o/r/actions/runs/1"}),
            ({"id": 2}, {"status": "queued", "preview_run": "https://github.com/o/r/actions/runs/2"}),
        ]
        with self.assertRaisesRegex(ValueError, "immutable field preview_run"):
            merge_queue_marker_history(markers)


class QueueMarkerConflictReconciliationTests(unittest.TestCase):
    repository="mojtaba-arvin/github-agent-gateway"
    request_id="queue-marker-conflict-10378"
    digest="a"*64
    gateway_sha="b"*40
    preview_one="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/100"
    preview_two="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/200"
    queue_url="https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/300"

    def marker(self,comment_id,preview,status="dispatching"):
        record={
            "request_id":self.request_id,
            "request_digest":self.digest,
            "actor_id":"6056661",
            "repository":self.repository,
            "gateway_sha":self.gateway_sha,
            "preview_run":preview,
            "idempotency_key":"",
            "operation":"rest.refs.delete",
            "status":status,
            "queue_run_id":"300",
            "queue_run_url":self.queue_url,
            "execution_gateway_sha":"c"*40,
        }
        if status=="manual_review":
            record["reason"]="queue marker history conflicts on immutable field preview_run"
        return ({"id":comment_id},record)

    def result_comment(self,preview):
        body=(
            "gateway-result:v1\n\n"
            f"Request: {self.request_id}\n"
            f"Request digest: {self.digest}\n"
            f"Target repository: {self.repository}\n"
            f"Preview workflow run: {preview}\n"
            "Status: ok\n"
            "Workflow run: https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/400\n"
            f"Queue workflow run: {self.queue_url}\n"
        )
        return {
            "id":99,
            "user":{"login":"mojtaba-repository-automation[bot]"},
            "body":body,
            "html_url":"https://github.com/mojtaba-arvin/github-agent-gateway/issues/10378#issuecomment-99",
            "created_at":"2026-12-20T16:30:00Z",
        }

    def test_verified_terminal_result_resolves_only_preview_conflict_and_preserves_original_markers(self):
        markers=[
            self.marker(11,self.preview_one),
            self.marker(12,self.preview_two,"manual_review"),
        ]
        result=self.result_comment(self.preview_one)
        def verify(_token,_repository,record,_comments,_server_url,_issue_number):
            return [result] if record.get("preview_run")==self.preview_one else []
        with patch("scripts.process_gateway_queue.verified_result_comments_for_record",side_effect=verify):
            resolution=reconcile_terminal_result_after_marker_conflict(
                "token",self.repository,10378,markers,[result]
            )
        self.assertIsNotNone(resolution)
        resolved,publish_queue,publish_inbox=resolution
        self.assertTrue(publish_queue)
        self.assertTrue(publish_inbox)
        self.assertEqual(resolved["status"],"completed")
        self.assertEqual(resolved["terminal_status"],"ok")
        self.assertEqual(resolved["preview_run"],self.preview_one)
        audit=resolved["queue_marker_history_resolution"]
        self.assertEqual(audit["failure_code"],"QUEUE_MARKER_HISTORY_CONFLICT")
        self.assertEqual(audit["resolution"],"verified_terminal_result")
        self.assertEqual(audit["conflicting_preview_run_ids"],["100","200"])
        self.assertEqual(audit["source_marker_comment_ids"],[11,12])
        self.assertEqual(audit["verified_result_comment_id"],"99")
        self.assertEqual(markers[0][1]["preview_run"],self.preview_one)
        self.assertEqual(markers[1][1]["preview_run"],self.preview_two)

    def test_conflict_without_one_verified_terminal_result_remains_unresolved(self):
        markers=[self.marker(11,self.preview_one),self.marker(12,self.preview_two,"manual_review")]
        with patch("scripts.process_gateway_queue.verified_result_comments_for_record",return_value=[]):
            self.assertIsNone(reconcile_terminal_result_after_marker_conflict(
                "token",self.repository,10378,markers,[self.result_comment(self.preview_one)]
            ))

    def test_non_preview_immutable_conflict_never_auto_resolves(self):
        markers=[self.marker(11,self.preview_one),self.marker(12,self.preview_two,"manual_review")]
        markers[1][1]["request_digest"]="d"*64
        with patch("scripts.process_gateway_queue.verified_result_comments_for_record") as verify:
            self.assertIsNone(reconcile_terminal_result_after_marker_conflict(
                "token",self.repository,10378,markers,[self.result_comment(self.preview_one)]
            ))
        verify.assert_not_called()

    def test_multiple_verified_preview_candidates_remain_ambiguous(self):
        markers=[self.marker(11,self.preview_one),self.marker(12,self.preview_two,"manual_review")]
        result=self.result_comment(self.preview_one)
        with patch("scripts.process_gateway_queue.verified_result_comments_for_record",return_value=[result]):
            self.assertIsNone(reconcile_terminal_result_after_marker_conflict(
                "token",self.repository,10378,markers,[result]
            ))

    def test_existing_resolution_marker_is_idempotent(self):
        markers=[self.marker(11,self.preview_one),self.marker(12,self.preview_two,"manual_review")]
        result=self.result_comment(self.preview_one)
        def verify(_token,_repository,record,_comments,_server_url,_issue_number):
            return [result] if record.get("preview_run")==self.preview_one else []
        with patch("scripts.process_gateway_queue.verified_result_comments_for_record",side_effect=verify):
            first=reconcile_terminal_result_after_marker_conflict(
                "token",self.repository,10378,markers,[result]
            )
        resolved,_publish_queue,_publish_inbox=first
        markers.append(({"id":13},resolved))
        inbox_record={
            "status":"RESOLVED",
            "failure_code":"QUEUE_MARKER_HISTORY_CONFLICT",
            "terminal_result_comment_id":"99",
        }
        inbox_comment={"id":14,"body":"gateway-inbox:v1\n"+json.dumps(inbox_record)}
        comments=[result,inbox_comment]
        with patch("scripts.process_gateway_queue.verified_result_comments_for_record",side_effect=verify):
            second=reconcile_terminal_result_after_marker_conflict(
                "token",self.repository,10378,markers,comments
            )
        self.assertIsNotNone(second)
        second_record,publish_queue,publish_inbox=second
        self.assertFalse(publish_queue)
        self.assertFalse(publish_inbox)
        self.assertEqual(second_record["queue_marker_history_resolution"]["verified_result_comment_id"],"99")

    def test_existing_queue_resolution_publishes_missing_inbox_resolution_only(self):
        markers=[self.marker(11,self.preview_one),self.marker(12,self.preview_two,"manual_review")]
        result=self.result_comment(self.preview_one)
        def verify(_token,_repository,record,_comments,_server_url,_issue_number):
            return [result] if record.get("preview_run")==self.preview_one else []
        with patch("scripts.process_gateway_queue.verified_result_comments_for_record",side_effect=verify):
            first=reconcile_terminal_result_after_marker_conflict(
                "token",self.repository,10378,markers,[result]
            )
        resolved,_publish_queue,_publish_inbox=first
        markers.append(({"id":13},resolved))
        with patch("scripts.process_gateway_queue.verified_result_comments_for_record",side_effect=verify):
            second=reconcile_terminal_result_after_marker_conflict(
                "token",self.repository,10378,markers,[result]
            )
        self.assertIsNotNone(second)
        _record,publish_queue,publish_inbox=second
        self.assertFalse(publish_queue)
        self.assertTrue(publish_inbox)


class PreviewOnlyMarkerConflictTests(unittest.TestCase):
    gateway_repository="mojtaba-arvin/github-agent-gateway"
    target_repository="mojtaba-arvin/phdnews-md"
    issue_number=13935
    gateway_sha="b"*40
    preview_one=f"https://github.com/{gateway_repository}/actions/runs/100"
    preview_two=f"https://github.com/{gateway_repository}/actions/runs/200"

    def setUp(self):
        from gateway.api_contract import request_digest
        self.body="gateway-request:v1\n"+json.dumps({
            "schema_version":1,
            "request_id":"phdnews-preview-conflict",
            "operation":"bootstrap.adoption",
            "target":{"repository":self.target_repository},
            "params":{"contract_version":1,"operation":"template_update_preview","source_commit":"b00b2acac7c59a15b074aa71c5a049b4d317ac7b"},
        },sort_keys=True)
        self.digest=request_digest(self.body)
        self.issue={
            "number":self.issue_number,
            "state":"open",
            "body":self.body,
            "user":{"id":6056661},
            "labels":[{"name":"gateway-reconciliation-required"}],
        }
        common={
            "request_id":"phdnews-preview-conflict",
            "request_digest":self.digest,
            "actor_id":"6056661",
            "repository":self.target_repository,
            "gateway_sha":self.gateway_sha,
            "idempotency_key":"",
            "operation":"bootstrap.adoption",
            "attempt":0,
            "dispatch_authorized":True,
            "mutation_count":0,
        }
        first=dict(common,status="queued",preview_run=self.preview_one)
        second=dict(common,status="manual_review",preview_run=self.preview_two,
            reason="queue marker history conflicts on immutable field preview_run",
            reconciliation_reason_code="CONFLICTING_TERMINAL_RESULTS")
        self.markers=[
            ({"id":11,"user":{"login":"github-actions[bot]"},"body":render(first)},first),
            ({"id":12,"user":{"login":"github-actions[bot]"},"body":render(second)},second),
        ]
        self.comments=[item[0] for item in self.markers]

    def valid_preview(self,run_id):
        return {
            "id":int(run_id),
            "path":".github/workflows/gateway-inbox-preview.yml",
            "repository":{"full_name":self.gateway_repository},
            "event":"issues" if run_id=="100" else "issue_comment",
            "display_title":f"Gateway Issue Inbox preview / issue-{self.issue_number}",
            "head_sha":self.gateway_sha,
            "head_branch":"main",
            "status":"completed",
            "conclusion":"success",
        }

    def test_candidate_requires_two_exact_successful_gateway_preview_runs(self):
        with patch("scripts.process_gateway_queue.inspect_preview_run",
                side_effect=lambda _token,_repo,run_id,_issue,_sha:self.valid_preview(run_id)):
            result=preview_only_marker_conflict_candidate(
                "token",self.gateway_repository,self.issue,self.markers,self.comments
            )
        self.assertIsNotNone(result)
        record,request,audit=result
        self.assertEqual(request.repository,self.target_repository)
        self.assertEqual(record["preview_run"],"")
        self.assertEqual(record["attempt"],0)
        self.assertEqual(record["queue_run_id"],"")
        self.assertEqual(record["mutation_count"],0)
        self.assertEqual(audit["verified_preview_run_ids"],["100","200"])
        self.assertEqual(audit["source_marker_comment_ids"],[11,12])

    def test_other_immutable_conflict_never_resolves(self):
        changed=dict(self.markers[1][1],request_digest="d"*64)
        markers=[self.markers[0],({"id":12},changed)]
        with patch("scripts.process_gateway_queue.inspect_preview_run") as inspect:
            self.assertIsNone(preview_only_marker_conflict_candidate(
                "token",self.gateway_repository,self.issue,markers,self.comments
            ))
        inspect.assert_not_called()

    def test_apply_or_mutation_evidence_keeps_conflict_quarantined(self):
        for field,value in (("queue_run_id","300"),("terminal_result_comment_id","99"),
                ("mutation_count",1),("attempt",1),("mutation_evidence_sha256","e"*64)):
            with self.subTest(field=field):
                changed=dict(self.markers[1][1],**{field:value})
                markers=[self.markers[0],({"id":12},changed)]
                with patch("scripts.process_gateway_queue.inspect_preview_run") as inspect:
                    self.assertIsNone(preview_only_marker_conflict_candidate(
                        "token",self.gateway_repository,self.issue,markers,self.comments
                    ))
                inspect.assert_not_called()

    def test_invalid_or_failed_preview_run_keeps_conflict_quarantined(self):
        def failed(_token,_repo,run_id,_issue,_sha):
            result=self.valid_preview(run_id)
            if run_id=="200":
                result["conclusion"]="failure"
            return result
        with patch("scripts.process_gateway_queue.inspect_preview_run",side_effect=failed):
            self.assertIsNone(preview_only_marker_conflict_candidate(
                "token",self.gateway_repository,self.issue,self.markers,self.comments
            ))

    def test_request_identity_mismatch_keeps_conflict_quarantined(self):
        issue=dict(self.issue,body=self.body.replace("phdnews-preview-conflict","different-request"))
        with patch("scripts.process_gateway_queue.inspect_preview_run",
                side_effect=lambda _token,_repo,run_id,_issue,_sha:self.valid_preview(run_id)) as inspect:
            self.assertIsNone(preview_only_marker_conflict_candidate(
                "token",self.gateway_repository,issue,self.markers,self.comments
            ))
        inspect.assert_not_called()

    def test_resolver_publishes_only_after_no_target_mutation_verifier_agrees(self):
        with patch("scripts.process_gateway_queue.inspect_preview_run",
                side_effect=lambda _token,_repo,run_id,_issue,_sha:self.valid_preview(run_id)):
            with patch("scripts.process_gateway_queue.publish_reconciliation_resolution",return_value=True) as publish:
                with patch("scripts.process_gateway_queue.read_public_target",side_effect=AssertionError("no target read required")):
                    resolved=resolve_preview_only_marker_conflict(
                        "token","mojtaba-arvin","github-agent-gateway",self.gateway_repository,
                        self.issue,self.markers,self.comments
                    )
        self.assertTrue(resolved)
        args=publish.call_args.args
        self.assertIsNone(args[5])
        self.assertEqual(args[8]["resolution"],"no_target_mutation")
        self.assertEqual(args[8]["close_reason"],"not_planned")
        self.assertEqual(args[8]["evidence"]["verified_preview_run_ids"],["100","200"])

    def test_unresolved_diagnosis_never_closes_issue(self):
        with patch("scripts.process_gateway_queue.inspect_preview_run",
                side_effect=lambda _token,_repo,run_id,_issue,_sha:self.valid_preview(run_id)):
            with patch("scripts.process_gateway_queue.diagnose_read_only",return_value={
                "status":"unresolved","reason_code":"UNKNOWN_MUTATION_OUTCOME","retry_authorized":False,
            }):
                with patch("scripts.process_gateway_queue.publish_reconciliation_resolution") as publish:
                    resolved=resolve_preview_only_marker_conflict(
                        "token","mojtaba-arvin","github-agent-gateway",self.gateway_repository,
                        self.issue,self.markers,self.comments
                    )
        self.assertFalse(resolved)
        publish.assert_not_called()


class QueueCommentIssueSelectionTests(unittest.TestCase):
    def issue(self,state,labels):
        return {"number":10323,"state":state,"labels":[{"name":label} for label in labels],"body":"gateway-request:v1"}

    def test_orphan_reconcile_loads_closed_manual_review_issue_history(self):
        issue=self.issue("closed",["gateway-manual-review"])
        self.assertTrue(should_load_issue_comments(issue,"orphan_reconcile"))

    def test_orphan_reconcile_loads_open_and_closed_active_queue_history(self):
        for state in ("open","closed"):
            self.assertTrue(should_load_issue_comments(
                self.issue(state,["gateway-request"]),"orphan_reconcile"
            ))

    def test_active_queue_excludes_manual_review_only_issues(self):
        self.assertFalse(should_load_issue_comments(
            self.issue("closed",["gateway-manual-review"]),"active_queue"
        ))

    def test_manual_review_scan_is_open_only_and_read_only(self):
        self.assertTrue(should_load_issue_comments(
            self.issue("open",["gateway-manual-review"]),"manual_review"
        ))
        self.assertFalse(should_load_issue_comments(
            self.issue("closed",["gateway-manual-review"]),"manual_review"
        ))
        self.assertFalse(should_load_issue_comments(
            self.issue("open",["gateway-manual-review","gateway-request"]),"manual_review"
        ))



class QueueThroughputOverrideTests(unittest.TestCase):
    def test_production_defaults_remain_conservative(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(queue_max_batch(), 5)
            self.assertEqual(dispatch_max_workers(), 1)

    def test_manual_throughput_overrides_are_bounded(self):
        with patch.dict(os.environ, {
            "GATEWAY_QUEUE_MAX_BATCH": "100",
            "GATEWAY_DISPATCH_MAX_WORKERS": "20",
        }, clear=True):
            self.assertEqual(queue_max_batch(), 100)
            self.assertEqual(dispatch_max_workers(), 20)

    def test_invalid_throughput_overrides_fail_closed(self):
        for value in ("0", "101", "-1", "1.5", "true", ""):
            with patch.dict(os.environ, {"GATEWAY_QUEUE_MAX_BATCH": value}, clear=True):
                with self.subTest(queue_max_batch=value), self.assertRaises(ValueError):
                    queue_max_batch()
        for value in ("0", "21", "-1", "1.5", "true", ""):
            with patch.dict(os.environ, {"GATEWAY_DISPATCH_MAX_WORKERS": value}, clear=True):
                with self.subTest(dispatch_max_workers=value), self.assertRaises(ValueError):
                    dispatch_max_workers()

    def test_batch_override_never_bypasses_same_target_serialization(self):
        with patch.dict(os.environ, {"GATEWAY_QUEUE_MAX_BATCH": "100"}, clear=True):
            selected = set()
            self.assertEqual(queue_batch_slot_disposition(0, selected, "owner/hot"), "selected")
            self.assertEqual(queue_batch_slot_disposition(1, selected, "owner/hot"), "target_serialization")
            self.assertEqual(queue_batch_slot_disposition(100, selected, "owner/other"), "batch_limit")

    def test_dispatch_worker_pool_is_bounded_and_preserves_result_order(self):
        import json
        import threading
        import time
        from types import SimpleNamespace
        from scripts.dispatch_gateway_apply import dispatch_requests

        active = 0
        peak = 0
        lock = threading.Lock()
        requests = []
        for index in range(6):
            requests.append({
                "issue_number": 12000 + index,
                "actor_id": 6056661,
                "request_id": f"parallel-request-{index:03d}",
                "request_digest": "a" * 64,
                "repository": f"mojtaba-arvin/parallel-target-{index:03d}",
                "preview_run_url": f"https://github.com/mojtaba-arvin/parallel-target-{index:03d}/actions/runs/8200",
                "gateway_sha": "b" * 40,
                "queue_attempt": 1,
                "queue_run_id": 8200,
                "idempotency_key": "",
                "operation": "workflow.dispatch",
            })

        def runner(_command, **kwargs):
            nonlocal active, peak
            request_id = json.loads(kwargs["input"])["inputs"]["request_id"]
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.04)
            with lock:
                active -= 1
            return SimpleNamespace(returncode=1 if request_id == "parallel-request-002" else 0)

        accepted, failures = dispatch_requests(
            requests,
            "mojtaba-arvin/github-agent-gateway",
            runner=runner,
            max_workers=3,
        )
        self.assertEqual(
            accepted,
            ["parallel-request-000", "parallel-request-001", "parallel-request-003",
             "parallel-request-004", "parallel-request-005"],
        )
        self.assertEqual([item["request_id"] for item in failures], ["parallel-request-002"])
        self.assertGreater(peak, 1)
        self.assertLessEqual(peak, 3)

    def test_dispatch_worker_pool_isolates_ambiguous_runner_failures(self):
        import json
        from types import SimpleNamespace
        from scripts.dispatch_gateway_apply import dispatch_requests

        requests = []
        for index in range(3):
            requests.append({
                "issue_number": 12100 + index,
                "actor_id": 6056661,
                "request_id": f"ambiguous-request-{index:03d}",
                "request_digest": "c" * 64,
                "repository": f"mojtaba-arvin/ambiguous-target-{index:03d}",
                "preview_run_url": f"https://github.com/mojtaba-arvin/ambiguous-target-{index:03d}/actions/runs/8300",
                "gateway_sha": "d" * 40,
                "queue_attempt": 1,
                "queue_run_id": 8300,
                "idempotency_key": "",
                "operation": "workflow.dispatch",
            })

        def runner(_command, **kwargs):
            request_id = json.loads(kwargs["input"])["inputs"]["request_id"]
            if request_id == "ambiguous-request-001":
                raise TimeoutError("simulated transport reset")
            return SimpleNamespace(returncode=0)

        accepted, failures = dispatch_requests(
            requests,
            "mojtaba-arvin/github-agent-gateway",
            runner=runner,
            max_workers=3,
        )
        self.assertEqual(accepted, ["ambiguous-request-000", "ambiguous-request-002"])
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["request_id"], "ambiguous-request-001")
        self.assertTrue(failures[0]["outcome_ambiguous"])
        self.assertEqual(failures[0]["error_class"], "TimeoutError")

    def test_dispatch_worker_pool_rejects_out_of_range_values(self):
        from scripts.dispatch_gateway_apply import dispatch_requests
        with self.assertRaises(ValueError):
            dispatch_requests([], "mojtaba-arvin/github-agent-gateway", max_workers=0)
        with self.assertRaises(ValueError):
            dispatch_requests([], "mojtaba-arvin/github-agent-gateway", max_workers=21)

    def test_queue_workflow_exposes_and_propagates_manual_overrides(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertIn("queue_max_batch:", workflow)
        self.assertIn("dispatch_max_workers:", workflow)
        self.assertIn("GATEWAY_QUEUE_MAX_BATCH:", workflow)
        self.assertIn("GATEWAY_DISPATCH_MAX_WORKERS:", workflow)
        self.assertIn("inputs[queue_max_batch]", workflow)
        self.assertIn("inputs[dispatch_max_workers]", workflow)
        self.assertIn("default: 5", workflow)
        self.assertIn("default: 1", workflow)
        self.assertIn("concurrency:", workflow)
        self.assertIn("cancel-in-progress: false", workflow)

class QueueAPIGraphQLTransportTests(unittest.TestCase):
    def test_graphql_query_uses_compact_post_body_and_exact_endpoint(self):
        captured = {}

        class Response:
            status = 200
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self, limit):
                self.read_limit = limit
                return b"{}"

        def fake_urlopen(request, timeout=0):
            captured["method"] = request.get_method()
            captured["url"] = request.full_url
            captured["data"] = request.data
            return Response()

        payload = {
            "query": "query($q: String!, $first: Int!) { search(query: $q, type: ISSUE, first: $first) { issueCount } }",
            "variables": {"q": "repo:owner/repo is:issue is:open", "first": 25},
        }
        with patch("scripts.process_gateway_queue.urllib.request.urlopen", side_effect=fake_urlopen), patch(
            "scripts.process_gateway_queue.record_api_request"
        ), patch("scripts.process_gateway_queue.record_readback"):
            api("token", "POST", "/graphql", payload)

        self.assertEqual(captured["method"], "POST")
        self.assertTrue(captured["url"].endswith("/graphql"))
        self.assertEqual(captured["data"], json.dumps(payload, separators=(",", ":")).encode())
        self.assertNotIn(b": ", captured["data"])
        self.assertEqual(json.loads(captured["data"])["variables"]["first"], 25)

    def test_queue_api_retains_one_megabyte_response_guard(self):
        class OversizedResponse:
            status = 200
            headers = {}

            def __init__(self):
                self.read_limit = None

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self, limit):
                self.read_limit = limit
                return b"x" * 1_000_001

        response = OversizedResponse()
        with patch("scripts.process_gateway_queue.urllib.request.urlopen", return_value=response), patch(
            "scripts.process_gateway_queue.record_api_request"
        ), patch("scripts.process_gateway_queue.finish_mutation"):
            with self.assertRaisesRegex(ValueError, "queue API response exceeded safety limit"):
                api("token", "GET", "/repos/owner/repo")

        self.assertEqual(response.read_limit, 1_000_001)

