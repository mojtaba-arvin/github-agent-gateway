from datetime import datetime, timezone
import unittest

from scripts.agent_native_process_watchdog import (
    ApiError,
    TARGET,
    RECOVERY_WORKFLOW,
    decide_trigger,
    dispatch_recovery,
    target_default_branch,
    is_transient,
    request_identifier,
    parse_audit_states,
    dispatch_attempts_used,
    recovery_dispatch_id,
    matching_recovery_run,
    classify_recovery_run,
    gateway_request_correlation,
    audit,
)


def test_target_default_branch_is_discovered_from_live_repository_metadata():
    from unittest.mock import patch

    with patch(
        "scripts.agent_native_process_watchdog.request_json",
        return_value=({"default_branch": "main"}, {}),
    ) as request:
        assert target_default_branch("target-token") == "main"
    request.assert_called_once_with("GET", f"/repos/{TARGET}", "target-token")


def test_target_default_branch_fails_closed_when_metadata_has_no_default():
    from unittest.mock import patch

    with patch(
        "scripts.agent_native_process_watchdog.request_json",
        return_value=({"default_branch": ""}, {}),
    ):
        try:
            target_default_branch("target-token")
        except RuntimeError as error:
            assert "did not expose a default branch" in str(error)
        else:
            raise AssertionError("missing default branch metadata must fail closed")


def test_recovery_dispatch_uses_the_discovered_default_branch():
    from unittest.mock import patch

    with patch("scripts.agent_native_process_watchdog.request_json") as request:
        dispatch_recovery(
            "target-token",
            "an-nightly-123-attempt-1-recovery-1",
            "a" * 40,
            "main",
        )
    request.assert_called_once_with(
        "POST",
        f"/repos/{TARGET}/actions/workflows/{RECOVERY_WORKFLOW}/dispatches",
        "target-token",
        {
            "ref": "main",
            "inputs": {
                "recovery_request_id": "an-nightly-123-attempt-1-recovery-1",
                "source_sha": "a" * 40,
            },
        },
    )


def test_zero_job_startup_failure_is_immediately_eligible():
    now = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
    run = {
        "id": 123,
        "run_attempt": 2,
        "conclusion": "startup_failure",
        "created_at": "2026-12-16T03:17:00Z",
    }
    assert decide_trigger(now, [run], 0) == ("startup_failure", run)
    assert request_identifier(run, now) == "an-nightly-123-attempt-2"


def test_failure_with_zero_jobs_is_eligible_but_job_failure_is_not():
    now = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
    run = {"id": 124, "run_attempt": 1, "conclusion": "failure",
           "created_at": "2026-12-16T03:17:00Z"}
    assert decide_trigger(now, [run], 0) == ("startup_failure", run)
    assert decide_trigger(now, [run], 3) is None


def test_missed_schedule_is_detected_after_grace_window():
    now = datetime(2026, 12, 16, 3, 48, tzinfo=timezone.utc)
    assert decide_trigger(now, [], None)[0] == "missed_schedule"
    early = datetime(2026, 12, 16, 3, 46, tzinfo=timezone.utc)
    assert decide_trigger(early, [], None) is None


def test_successful_or_already_started_nightly_is_not_recovered():
    now = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
    success = {"id": 125, "conclusion": "success",
               "created_at": "2026-12-16T03:17:00Z"}
    running = {"id": 126, "conclusion": None,
               "created_at": "2026-12-16T03:17:00Z"}
    assert decide_trigger(now, [success], 2) is None
    assert decide_trigger(now, [running], None) is None


def test_only_transient_platform_and_rate_limit_errors_are_retryable():
    assert is_transient(ApiError(503, {}, ""))
    assert is_transient(ApiError(429, {}, ""))
    assert is_transient(ApiError(403, {"X-RateLimit-Remaining": "0"}, ""))
    assert not is_transient(ApiError(403, {"X-RateLimit-Remaining": "12"}, ""))
    assert not is_transient(ApiError(422, {}, ""))


def test_watchdog_workflow_has_manual_gateway_correlation_input_and_app_scope():
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/agent-native-process-watchdog.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "gateway_request_id:" in workflow
    assert "permission-actions: write" in workflow
    assert "permission-contents: read" in workflow
    assert 'cron: "2-59/5 * * * *"' in workflow


def test_watchdog_run_name_exposes_the_gateway_injected_correlation_id():
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/agent-native-process-watchdog.yml").read_text(encoding="utf-8")
    assert "run-name: Agent Native process watchdog / ${{ github.event_name }} / ${{ github.run_id }}" in workflow



def test_audit_state_parser_handles_duplicate_and_out_of_order_events():
    comments = [
        {"body": "<!-- agent-native-watchdog:v1 request_id=req-12345678 status=accepted -->"},
        {"body": "<!-- agent-native-watchdog:v1 request_id=other-request status=attempt -->"},
        {"body": "<!-- agent-native-watchdog:v1 request_id=req-12345678 status=attempt -->"},
        {"body": "<!-- agent-native-watchdog:v1 request_id=req-12345678 status=recovery_succeeded -->"},
    ]
    states = parse_audit_states(comments, "req-12345678")
    assert states == ["accepted", "attempt", "recovery_succeeded"]
    assert dispatch_attempts_used(states) == 1


def test_recovery_attempt_ids_are_unique_and_correlated():
    assert recovery_dispatch_id("an-nightly-123-attempt-1", 1) == "an-nightly-123-attempt-1-recovery-1"
    assert recovery_dispatch_id("an-nightly-123-attempt-1", 2) != recovery_dispatch_id("an-nightly-123-attempt-1", 1)


def test_matching_recovery_run_selects_exact_correlation_and_latest_attempt():
    runs = [
        {"display_title": "Process recovery preflight / req-12345678-recovery-1",
         "created_at": "2026-12-16T10:00:00Z", "id": 10},
        {"display_title": "Process recovery preflight / req-12345678-recovery-10",
         "created_at": "2026-12-16T11:00:00Z", "id": 11},
    ]
    assert matching_recovery_run(runs, "req-12345678-recovery-1")["id"] == 10


def test_recovery_outcome_classification_retries_only_zero_job_startup_failures():
    assert classify_recovery_run({"status": "in_progress"}) == "running"
    assert classify_recovery_run({"status": "completed", "conclusion": "success"}) == "success"
    assert classify_recovery_run({"status": "completed", "conclusion": "startup_failure"}, 0) == "retryable_failure"
    assert classify_recovery_run({"status": "completed", "conclusion": "failure"}, 0) == "retryable_failure"
    assert classify_recovery_run({"status": "completed", "conclusion": "failure"}, 2) == "terminal_failure"
    assert classify_recovery_run({"status": "completed", "conclusion": "cancelled"}, 0) == "terminal_failure"


def test_recovery_retry_budget_is_bounded():
    assert dispatch_attempts_used(["attempt", "accepted", "recovery_retryable_failure"]) == 1
    assert dispatch_attempts_used(["attempt", "attempt", "attempt"]) == 3



def test_watchdog_health_monitor_alerts_on_its_own_failed_runs():
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/agent-native-process-watchdog-health.yml").read_text(encoding="utf-8")
    assert "workflow_run:" in workflow
    assert "Agent Native independent process watchdog" in workflow
    assert "types:\n      - completed" in workflow
    assert "github.event.workflow_run.conclusion != 'success'" in workflow
    assert "issues: write" in workflow
    assert "issues/7506/comments" in workflow
    assert "NEW_WORK_PAUSED" in workflow



def test_legacy_first_recovery_run_uses_the_pre_upgrade_correlation_id():
    request_id = "an-nightly-49818134403-attempt-1"
    runs = [
        {"display_title": f"Process recovery preflight / {request_id}",
         "created_at": "2026-12-16T14:00:00Z", "id": 49822899602}
    ]
    assert matching_recovery_run(runs, request_id)["id"] == 49822899602
    assert matching_recovery_run(runs, recovery_dispatch_id(request_id, 1)) is None



def test_watchdog_run_name_is_safe_for_schedule_and_manual_dispatch():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    workflow = (root / "agent-native-process-watchdog.yml").read_text(encoding="utf-8")
    scheduler = (root / "agent-native-process-watchdog-scheduler.yml").read_text(encoding="utf-8")
    assert "run-name: Agent Native process watchdog / ${{ github.event_name }} / ${{ github.run_id }}" in workflow
    run_name = next(line for line in workflow.splitlines() if line.startswith("run-name:"))
    assert "${{ inputs.gateway_request_id" not in run_name
    assert "github.event.inputs.gateway_request_id || github.run_id" in run_name
    assert 'cron: "2-59/5 * * * *"' in scheduler
    assert "  workflow_dispatch:" in workflow
    assert "gateway_request_id:" in workflow
    assert "  workflow_call:" in workflow


def test_gateway_request_correlation_is_validated_and_added_to_audit_comments():
    from unittest.mock import patch

    request_id = "gateway-watchdog-manual-recovery-20261219-01"
    with patch.dict("os.environ", {"GATEWAY_REQUEST_ID": request_id}):
        assert gateway_request_correlation() == request_id
        with patch("scripts.agent_native_process_watchdog.request_json") as request:
            audit("gateway-token", "an-nightly-123-attempt-1", "detected", "Detected startup failure.")
        body = request.call_args.args[3]["body"]
        assert f"Gateway dispatch request: {request_id}." in body
        assert "Detected startup failure." in body

    with patch.dict("os.environ", {"GATEWAY_REQUEST_ID": "invalid value"}):
        try:
            gateway_request_correlation()
        except RuntimeError as error:
            assert "failed validation" in str(error)
        else:
            raise AssertionError("invalid Gateway correlation IDs must fail closed")


def test_watchdog_has_event_driven_gateway_triggers_and_dedicated_schedule():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    workflow = (root / "agent-native-process-watchdog.yml").read_text(encoding="utf-8")
    scheduler = (root / "agent-native-process-watchdog-scheduler.yml").read_text(encoding="utf-8")
    assert "  push:" in workflow
    assert "  workflow_run:" in workflow
    assert "- Gateway target workflow lifecycle observer" in workflow
    assert "- Gateway Issue Inbox durable Apply queue" in workflow
    assert 'cron: "2-59/5 * * * *"' in scheduler


def test_watchdog_lifecycle_observer_completion_is_a_reconciliation_trigger():
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/agent-native-process-watchdog.yml").read_text(encoding="utf-8")
    lifecycle = workflow.split("  workflow_run:", 1)[1].split("  workflow_dispatch:", 1)[0]
    assert "types:" in lifecycle
    assert "- completed" in lifecycle


def test_watchdog_is_reusable_and_has_a_dedicated_five_minute_scheduler():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    watchdog = (root / "agent-native-process-watchdog.yml").read_text(encoding="utf-8")
    scheduler = (root / "agent-native-process-watchdog-scheduler.yml").read_text(encoding="utf-8")
    assert "  workflow_call:" in watchdog
    assert "  workflow_dispatch:" in watchdog
    assert "  workflow_run:" in watchdog
    assert "  push:" in watchdog
    assert "  schedule:" not in watchdog
    assert 'cron: "2-59/5 * * * *"' in scheduler
    assert "uses: ./.github/workflows/agent-native-process-watchdog.yml" in scheduler
    assert "secrets: inherit" in scheduler
    assert "issues: write" in scheduler


class TestScheduledWatchdogWorkflow(unittest.TestCase):
    def test_scheduler_invokes_reusable_watchdog_on_five_minute_cron(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        watchdog = (root / "agent-native-process-watchdog.yml").read_text(encoding="utf-8")
        scheduler = (root / "agent-native-process-watchdog-scheduler.yml").read_text(encoding="utf-8")
        self.assertIn("  workflow_call:", watchdog)
        self.assertIn("  workflow_dispatch:", watchdog)
        self.assertIn("  workflow_run:", watchdog)
        self.assertIn("  push:", watchdog)
        self.assertNotIn("  schedule:", watchdog)
        self.assertIn('cron: "2-59/5 * * * *"', scheduler)
        self.assertIn("uses: ./.github/workflows/agent-native-process-watchdog.yml", scheduler)
        self.assertIn("secrets: inherit", scheduler)
        self.assertIn("issues: write", scheduler)

    def test_scheduler_and_watchdog_keep_the_existing_agent_app_scope(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        watchdog = (root / "agent-native-process-watchdog.yml").read_text(encoding="utf-8")
        self.assertIn("permission-actions: write", watchdog)
        self.assertIn("permission-contents: read", watchdog)
        self.assertIn("repositories: agent-native", watchdog)


def test_direct_watchdog_execution_bootstraps_repository_root_before_gateway_import():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "scripts/agent_native_process_watchdog.py").read_text(encoding="utf-8")
    bootstrap = source.index("sys.path.insert(0, ROOT)")
    gateway_import = source.index("from gateway.api_usage")
    assert bootstrap < gateway_import
