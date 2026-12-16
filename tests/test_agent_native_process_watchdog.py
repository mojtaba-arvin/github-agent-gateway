from datetime import datetime, timezone

from scripts.agent_native_process_watchdog import (
    ApiError,
    decide_trigger,
    is_transient,
    request_identifier,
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
    assert 'cron: "*/5 * * * *"' in workflow


def test_watchdog_run_name_exposes_the_gateway_injected_correlation_id():
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/agent-native-process-watchdog.yml").read_text(encoding="utf-8")
    assert "run-name: Agent Native process watchdog / ${{ inputs.gateway_request_id || github.run_id }}" in workflow
