"""Issue lifecycle policy for Gateway execution results."""
from __future__ import annotations

from typing import Final

from gateway.reconciliation import is_verified_no_reachable_change

_CLOSE_REASONS: Final[dict[str, str]] = {
    "ok": "completed",
    "success": "completed",
    # Exact run correlation proves Gateway delivery; target execution has its own lifecycle.
    "dispatched": "completed",
    # A prior run is returned as already_dispatched only after exact workflow,
    # repository, ref, and SHA correlation succeeds.
    "already_dispatched": "completed",
    "cancelled": "not_planned",
    "rejected": "not_planned",
    "duplicate": "not_planned",
}


def bootstrap_template_apply_waits_for_merge(result: object) -> bool:
    """Deprecated compatibility shim: consumer PR review is not the Gateway request lifecycle."""
    return False


def close_reason_for_result(status: object, result: object = None) -> str | None:
    """Return a GitHub close reason only when a published result is terminal.

    A dispatched result is terminal for Gateway delivery once the executor
    has uniquely correlated the exact target run; target execution status is
    independent. Ordinary execution errors, partial results, unmatched dispatches,
    and unknown statuses remain open. The sole error-status exception is a GH-021 Bootstrap
    Preview that explicitly proves it performed no writes and reached a
    terminal BLOCKED or non-retryable Preview-failure outcome. Closing that
    request tracker does not mean the target adoption succeeded. A GH-021
    self-adoption Preview with an explicit nested no-write result is also a
    terminal Preview operation, not evidence that adoption succeeded.
    """
    if not isinstance(status, str):
        return None
    ordinary_reason = _CLOSE_REASONS.get(status)
    if ordinary_reason:
        return ordinary_reason
    if (
        status == "RESULT_UNCONFIRMED"
        and isinstance(result, dict)
        and result.get("operation") == "workflow.dispatch"
        and result.get("error_category") == "DUPLICATE_IDEMPOTENCY_KEY"
        and result.get("executor_outcome") == "skipped"
        and result.get("stage") == "atomic_claim"
        and result.get("retryable") is False
        and not result.get("target_workflow_run")
    ):
        # Only the exact, verified wrapper proves this duplicate was rejected
        # before target dispatch. Generic unconfirmed mutations remain open.
        return "not_planned"
    if status != "error" or not isinstance(result, dict):
        return None
    data = result.get("data")
    if (
        isinstance(data, dict)
        and result.get("capability_id") == "GH-021"
        and result.get("operation") == "bootstrap.self_adoption"
    ):
        preview = data.get("result")
        mutation_evidence = result.get("mutation_evidence", data.get("mutation_evidence", []))
        if (
            isinstance(preview, dict)
            and preview.get("status") in {"BLOCKED", "PREVIEW_FAILED"}
            and preview.get("no_writes") is True
            and preview.get("writes_performed") is False
            and preview.get("operations") == []
            and preview.get("changed_paths") == []
            and (preview.get("status") != "PREVIEW_FAILED" or preview.get("retryable") is False)
            and mutation_evidence == []
        ):
            # A read-only self-adoption Preview has completed even when its
            # result is BLOCKED. This closes only the Gateway Preview receipt.
            return "completed"
    if isinstance(data, dict):
        errors = data.get("errors")
        if isinstance(errors, list):
            codes = {
                item.get("code") for item in errors
                if isinstance(item, dict) and isinstance(item.get("code"), str)
            }
            if codes & {
                "STALE_HEAD", "STALE_BRANCH_SHA", "STALE_DEFAULT_BRANCH_SHA",
                # These policy checks run before the requested Git ref mutation.
                # A corrected request requires explicit target-owner action; do
                # not retry or silently weaken the target repository policy.
                "COMMIT_IDENTITY_POLICY_REJECTED",
                "BOOTSTRAP_REQUIRES_TRUSTED_BASE_SUPPORT",
            }:
                return "not_planned"
            if (
                result.get("capability_id") == "GH-029"
                and result.get("operation") == "rest.pull_requests.auto_merge.enable"
                and codes == {"GRAPHQL_MUTATION_REJECTED"}
                and data.get("verified_no_change") is True
            ):
                readback = data.get("readback")
                errors = data.get("errors")
                graphql_rejection = False
                if isinstance(errors, list):
                    for error in errors:
                        details = error.get("details") if isinstance(error, dict) else None
                        graphql_errors = details.get("graphql_errors") if isinstance(details, dict) else None
                        if isinstance(graphql_errors, list) and any(
                            isinstance(item, dict)
                            and item.get("path") == ["enablePullRequestAutoMerge"]
                            for item in graphql_errors
                        ):
                            graphql_rejection = True
                            break
                if (
                    graphql_rejection
                    and isinstance(readback, dict)
                    and readback.get("repository") == result.get("repository")
                    and readback.get("pull_number") == data.get("pull_number")
                    and readback.get("state") == "open"
                    and readback.get("merged") is False
                    and readback.get("draft") is False
                    and readback.get("head_sha") == data.get("expected_head_sha")
                    and readback.get("auto_merge") is None
                ):
                    # The exact PR remained open at the admitted head and the
                    # REST read-back proves Auto-merge was not enabled. Close
                    # this rejected attempt as no-write; never replay it.
                    return "not_planned"
            if (
                "DUPLICATE_IDEMPOTENCY_KEY" in codes
                and result.get("operation") == "workflow.dispatch"
                and data.get("dispatch_accepted") is not True
                and not result.get("workflow_run")
                and not result.get("workflow_run_id")
            ):
                # The exact workflow/ref/input tuple was already admitted by
                # another request. The duplicate is rejected before a target
                # dispatch; preserve the atomic claim as an audit record.
                return "not_planned"
    if is_verified_no_reachable_change(result.get("capability_id"), result.get("operation"), data):
        # A registered verifier must bind the proof to an exact target read-back,
        # an immutable evidence digest, and zero reachable mutations.
        return "not_planned"
    if (
        result.get("capability_id") != "GH-021"
        or result.get("operation") != "bootstrap.adoption"
        or not isinstance(data, dict)
    ):
        return None
    adoption_status = data.get("adoption_status")
    reconciliation = data.get("reconciliation")
    if (
        adoption_status == "FAILED_NO_REACHABLE_CHANGE"
        and data.get("reconciliation_required") is False
        and data.get("writes_performed") is True
        and data.get("reachable_writes_performed") is False
        and isinstance(reconciliation, dict)
        and reconciliation.get("verified") is True
        and reconciliation.get("no_reachable_change") is True
        and reconciliation.get("automatic_replay_allowed") is False
    ):
        # Blob objects are unreachable and the default ref was read back at
        # the pinned SHA. Close the request without owner reconciliation;
        # never replay the original mutation automatically.
        return "not_planned"
    if data.get("no_writes") is not True or data.get("writes_performed") is not False:
        return None
    if adoption_status == "STALE_DESTINATION":
        return "not_planned"
    if data.get("template_update_mode") == "preview":
        if adoption_status == "BLOCKED":
            return "completed"
        if adoption_status == "TEMPLATE_UPDATE_PREVIEW_FAILED" and data.get("retryable") is False:
            return "completed"
    if (
        data.get("stage") == "bootstrap_preview"
        and adoption_status == "PREVIEW_FAILED"
        and data.get("retryable") is False
    ):
        # Initial-adoption Preview is read-only. An explicit no-write result
        # makes a non-retryable adapter failure terminal for the request
        # tracker; it does not mean adoption succeeded.
        return "completed"
    return None


_FAILURE_NOT_PLANNED_CATEGORIES: Final[frozenset[str]] = frozenset({
    "DUPLICATE_IDEMPOTENCY_KEY",
    "DUPLICATE_REQUEST_ID",
})

_FAILURE_CLOSE_CATEGORIES: Final[frozenset[str]] = frozenset({
    "EXECUTOR_REJECTED",
    "VALIDATION_FAILED",
    "NOT_FOUND",
    "FORBIDDEN",
    "UNAUTHENTICATED",
    "CONFLICT",
    "PRE_EXECUTION_FAILURE",
})


_UNCONFIRMED_MUTATION_OUTCOMES: Final[frozenset[str]] = frozenset({
    "in_flight",
    "accepted",
    "accepted_unreadable",
    "unconfirmed_graphql_errors",
    "unconfirmed_transport_error",
    "unconfirmed_upstream_error",
})


def has_unconfirmed_mutation_evidence(evidence: object) -> bool:
    """Return true when a failed executor may have applied a mutation.

    Rejected writes are known not to have been accepted. Every other recorded
    mutation outcome is conservatively quarantined when the overall executor
    failed, because a later read-back or workflow step may have failed.
    """
    if not isinstance(evidence, list):
        return False
    for item in evidence:
        if not isinstance(item, dict):
            continue
        outcome = item.get("outcome")
        if outcome in _UNCONFIRMED_MUTATION_OUTCOMES:
            return True
        if item.get("accepted") is True:
            return True
    return False


def close_reason_for_failure(category: object, retryable: object) -> str | None:
    """Close a published deterministic non-retryable failure as not planned.

    This request attempt did not complete successfully; a corrected request may
    be submitted after its stale preconditions or invalid inputs are refreshed.
    Ambiguous post-write outcomes, transport failures, rate limits, and
    unclassified failures remain open for reconciliation. A classified,
    non-retryable pre-execution failure is terminal because the registered
    executor did not run and therefore could not have performed target writes.
    """
    if retryable is not False and retryable != "false":
        return None
    if not isinstance(category, str):
        return None
    if category in _FAILURE_NOT_PLANNED_CATEGORIES:
        return "not_planned"
    if category in _FAILURE_CLOSE_CATEGORIES:
        return "not_planned"
    return None

def close_reason_for_validation_rejection(stage: object, code: object) -> str | None:
    """Close only a published deterministic request-contract rejection.

    The caller must invoke this after the structured rejection comment has
    been successfully published. Executor outcomes and ambiguous failures
    use their separate lifecycle paths.
    """
    if stage != "request_validation":
        return None
    if not isinstance(code, str) or not code.strip():
        return None
    return "not_planned"
