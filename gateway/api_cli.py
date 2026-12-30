"""CLI used only by Gateway-owned GitHub Actions workflows."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import sys

from .api_contract import MARKER, PERMISSION_INPUTS, parse_request, permission_outputs, request_digest, workflow_dispatch_idempotency_key
from .branch_policy import (
    BranchPolicyError,
    github_api_json,
    is_target_branch_policy_repository,
    verify_target_branch_policy_source,
)
from .batch_request import BatchRequestError, parse_batch_body
from .api_executor import GitHubAPIError, GitHubClient, execute
from .api_usage import ApiUsageCollector, capture_api_usage, operation_variant_for_request
from .mutation_lifecycle import mutation_evidence_scope
from .owner_standing_authorization import owner_standing_authorization
from .rate_limit import retry_at_iso, safe_rate_limit_headers
from .protocol import build_protocol_result
from .task import TaskError

def _request_validation_diagnostic(exc: TaskError) -> tuple[str, str]:
    """Attach a stable field path and rejection class to request-validation errors."""
    message = " ".join(str(exc).split())
    lower = message.lower()
    field = str(getattr(exc, "field", "") or "")
    if not field:
        hints = [
            ("expected_default_branch_sha", "params.expected_default_branch_sha"),
            ("default branch's full lowercase sha", "params.expected_default_branch_sha"),
            ("destination_base_sha", "params.destination_base_sha"),
            ("source_commit", "params.source_commit"),
            ("candidate_commit", "params.candidate_commit"),
            ("plan_digest", "params.plan_digest"),
            ("idempotency_key", "params.idempotency_key"),
            ("required_permissions", "params.required_permissions"),
            ("existing_pr", "params.existing_pr"),
            ("instance_config", "params.instance_config"),
            ("gateway_repository_id", "params.instance_config.gateway_repository_id"),
            ("gateway_app_id", "params.instance_config.gateway_app_id"),
            ("gateway_ref", "params.instance_config.gateway_ref"),
            ("gateway_visibility", "params.instance_config.gateway_visibility"),
            ("gateway_skill_version", "params.instance_config.gateway_skill_version"),
            ("target.repository", "target.repository"),
            ("repository", "target.repository"),
            ("schema_version", "schema_version"),
            ("request_id", "request_id"),
            ("operation", "operation"),
            ("workflow", "params.workflow"),
            ("expected_sha", "params.expected_sha"),
            ("ref", "params.ref"),
            ("lifecycle_evidence", "params.lifecycle_evidence"),
            ("lifecycle_disposition", "params.lifecycle_disposition"),
            ("confirm_no_linked_issue_work", "params.confirm_no_linked_issue_work"),
            ("organization", "params.organization"),
            ("actor", "actor_id"),
        ]
        for token, path in hints:
            if token.lower() in lower:
                field = path
                break
        if not field:
            missing = re.search(r"(?:missing|required parameter|required field)[: ]+([a-zA-Z0-9_.]+)", message, re.IGNORECASE)
            if missing:
                token = missing.group(1)
                field = token if token in {"schema_version", "request_id", "operation"} else "params." + token
        if not field:
            field = "params" if "params" in lower else "$"
    code = str(getattr(exc, "code", "") or "")
    if not code:
        if "unsupported operation" in lower or "unsupported capability" in lower:
            code = "UNSUPPORTED_CAPABILITY"
        elif "permission" in lower:
            code = "PERMISSION_REQUIREMENT_INVALID"
        elif "target" in lower or "owner" in lower or "repository" in lower:
            code = "TARGET_NOT_ELIGIBLE"
        elif "changed after" in lower or "does not match the authenticated" in lower:
            code = "REQUEST_IDENTITY_MISMATCH"
        elif field in {"$", "params"}:
            code = "INVALID_REQUEST_CONTRACT"
        else:
            code = "INVALID_FIELD_VALUE"
    return field, code


def _safe_task_error(exc: TaskError) -> str:
    # TaskError messages are curated validation/guardrail reasons, not raw API
    # responses. Normalize control characters and cap output to avoid log injection.
    message = " ".join(str(exc).split())
    return message[:240]


def _execution_error_details(exc: Exception) -> dict[str, str]:
    """Return a stable, sanitized classification suitable for logs and Issue results."""
    details = {
        "category": "INTERNAL_ERROR", "error_code": "", "http_status": "", "stage": "",
        "retryable": "false", "accepted_permissions": "",
        "summary": "Gateway execution failed unexpectedly. Inspect the correlated workflow run.",
        "rate_limit_limit": "", "rate_limit_remaining": "", "rate_limit_used": "",
        "rate_limit_reset": "", "rate_limit_resource": "", "retry_after": "", "retry_at": "", "retry_safe": "false",
        "operation": str(getattr(exc, "operation", "") or ""),
        "capability_id": str(getattr(exc, "capability_id", "") or ""),
        "field": str(getattr(exc, "field", "") or ""),
        "mutation_evidence": json.dumps(getattr(exc, "mutation_evidence", []), ensure_ascii=False, sort_keys=True, separators=(",", ":")),
    }
    if type(exc).__name__ == "BootstrapAdapterError":
        details.update(
            category=getattr(exc, "category", "INTERNAL_ERROR"),
            error_code=getattr(exc, "error_code", ""),
            stage=getattr(exc, "stage", ""),
            retryable=str(getattr(exc, "retryable", False)).lower(),
            summary=getattr(exc, "summary", "Bootstrap adapter failed."),
            retry_safe=str(bool(getattr(exc, "retry_safe", False))).lower(),
        )
        if details["category"] == "RATE_LIMITED":
            details["retryable"] = details["retry_safe"]
    elif isinstance(exc, TaskError):
        details.update(category="EXECUTOR_REJECTED", error_code=getattr(exc, "code", None) or "EXECUTOR_GUARDRAIL", stage=getattr(exc, "stage", None) or "executor", field=getattr(exc, "field", None) or "", summary=_safe_task_error(exc))
    elif isinstance(exc, GitHubAPIError):
        status = exc.status
        details["http_status"] = str(status)
        details["stage"] = exc.stage or "github_api_request"
        details["error_code"] = {400: "GITHUB_BAD_REQUEST", 401: "GITHUB_UNAUTHENTICATED", 403: "GITHUB_FORBIDDEN", 404: "GITHUB_NOT_FOUND", 409: "GITHUB_CONFLICT", 422: "GITHUB_VALIDATION_FAILED"}.get(status, "GITHUB_UPSTREAM_ERROR" if status >= 500 else "GITHUB_API_ERROR")
        accepted = exc.headers.get("x-accepted-github-permissions", "")
        details["accepted_permissions"] = " ".join(accepted.split())[:160]
        rate_headers = safe_rate_limit_headers(exc.headers)
        details.update({
            "rate_limit_limit": rate_headers.get("x-ratelimit-limit", ""),
            "rate_limit_remaining": rate_headers.get("x-ratelimit-remaining", ""),
            "rate_limit_used": rate_headers.get("x-ratelimit-used", ""),
            "rate_limit_reset": rate_headers.get("x-ratelimit-reset", ""),
            "rate_limit_resource": rate_headers.get("x-ratelimit-resource", ""),
            "retry_after": rate_headers.get("retry-after", ""),
        })
        try:
            retry_attempt = max(1, int(os.environ.get("GATEWAY_QUEUE_ATTEMPT", "1")))
        except ValueError:
            retry_attempt = 1
        if exc.rate_limited or status == 429:
            retry_safe = bool(exc.retry_safe)
            details.update(category="RATE_LIMITED", retryable=str(retry_safe).lower(),
                retry_safe=str(retry_safe).lower(),
                retry_at=retry_at_iso(rate_headers, attempt=retry_attempt),
                summary=("GitHub rate limit rejected the request before any write succeeded; it is safe to queue."
                    if retry_safe else "GitHub rate limit occurred after a write may have succeeded. Automatic replay is withheld; inspect target state."))
        elif status == 401:
            details.update(category="UNAUTHENTICATED",
                summary="GitHub rejected the App token. Verify the App installation and token configuration.")
        elif status == 403:
            diagnostic = str(getattr(exc, "safe_message", "") or "").strip()
            summary = "GitHub denied this operation. Verify the exact App installation grant and repository policy; Gateway will not broaden permissions automatically."
            if diagnostic:
                summary += " Safe authorization detail: " + diagnostic[:200]
            details.update(category="FORBIDDEN", summary=summary[:420])
        elif status == 404:
            details.update(category="NOT_FOUND",
                summary="The requested resource or ref was not found or is not visible to this App installation. Verify the exact target and resource before creating a corrected request.")
        elif status == 409:
            details.update(category="CONFLICT",
                summary="The target changed or conflicts with the requested operation. Re-read the target and its preconditions before retrying.")
        elif status == 422:
            diagnostic = str(getattr(exc, "safe_message", "") or "").strip()
            summary = "GitHub rejected the request as invalid. Review the operation parameters and target state."
            if diagnostic:
                summary += " Safe validation detail: " + diagnostic
            details.update(category="VALIDATION_FAILED", summary=summary)
        elif status >= 500:
            retry_safe = bool(exc.retry_safe)
            details.update(category="UPSTREAM_ERROR", retryable=str(retry_safe).lower(), retry_safe=str(retry_safe).lower(),
                summary=("GitHub returned a transient server error on an explicitly retry-safe request." if retry_safe else "GitHub returned a server error during an operation whose outcome may be ambiguous. Read back target state; automatic replay is withheld."))
        else:
            details.update(category="GITHUB_API_ERROR",
                summary="GitHub rejected the API operation. Inspect the HTTP status and stage before deciding on a correction.")
    elif isinstance(exc, RuntimeError):
        details.update(category="TRANSPORT_ERROR", error_code="GITHUB_TRANSPORT_ERROR", stage="github_api_transport",
            summary="Gateway could not complete the GitHub API transport. Verify target state before retrying any mutation.")
    context = " ".join(part for part in (details.get("operation", ""), details.get("capability_id", "")) if part)
    if context:
        details["summary"] = "Operation/capability " + context + ": " + details["summary"]
    return details


def _safe_execution_error(exc: Exception) -> str:
    """Expose bounded API diagnostics without leaking response bodies or request data."""
    details = _execution_error_details(exc)
    parts = [f"category={details['category']}"]
    if details.get("error_code"):
        parts.append(f"code={details['error_code']}")
    if details["http_status"]:
        parts.append(f"HTTP {details['http_status']}")
    if details["stage"]:
        parts.append(f"stage={details['stage']}")
    if details.get("field"):
        parts.append("field=" + details["field"])
    parts.append(f"retryable={details['retryable']}")
    if details["accepted_permissions"]:
        parts.append("accepted_permissions=" + details["accepted_permissions"])
    for key in ("rate_limit_limit", "rate_limit_remaining", "rate_limit_used",
                "rate_limit_reset", "rate_limit_resource", "retry_after", "retry_at"):
        if details.get(key):
            parts.append(key + "=" + details[key])
    return "GatewayExecutionError (" + "; ".join(parts) + ")"



def _write_outputs(values: dict[str, object]) -> None:
    target=os.environ.get("GITHUB_OUTPUT")
    if not target:
        return
    with open(target,"a",encoding="utf-8") as handle:
        for key,value in values.items():
            text=str(value)
            if "\n" in text or "\r" in text:
                delimiter="GATEWAY_"+key.upper()+"_END"
                while delimiter in text:
                    delimiter += "_X"
                handle.write(f"{key}<<{delimiter}\n{text}\n{delimiter}\n")
            else:
                handle.write(f"{key}={text}\n")

def validate_contract(args: argparse.Namespace) -> int:
    """Validate the envelope, operation schema, and operation parameters without authorization or side effects."""
    body=Path(args.body_file).read_text(encoding="utf-8")
    request=parse_request(body)
    digest=request_digest(body)
    if args.expected_digest and digest != args.expected_digest:
        raise TaskError("request body changed after the preview event")
    if args.expected_request_id and request.request_id != args.expected_request_id:
        raise TaskError("request_id does not match the authenticated workflow input")
    if args.expected_repository and request.repository != args.expected_repository:
        raise TaskError("target.repository does not match the authenticated workflow input")
    # Do not expose a target locator or request identifier before the visibility preflight.
    print(json.dumps({"stage":"request_validation","status":"VALIDATED"},sort_keys=True))
    return 0


def validate(args: argparse.Namespace) -> int:
    body=Path(args.body_file).read_text(encoding="utf-8")
    request=parse_request(body)
    policy=json.loads(Path(args.policy_file).read_text(encoding="utf-8"))
    trusted=policy.get("trusted_actor_ids")
    if not isinstance(trusted,list) or not trusted or any(type(x) is not int or x<=0 for x in trusted):
        raise TaskError("Gateway API trusted_actor_ids policy is invalid")
    if type(args.actor_id) is not int or args.actor_id not in trusted:
        raise TaskError("authenticated GitHub actor is not trusted by Gateway policy")
    if request.operation == "rest.installation.repositories.list":
        actor_login = args.actor_login
        if not isinstance(actor_login, str) or request.params["owner_id"] != args.actor_id or request.params["owner_login"].casefold() != actor_login.casefold():
            raise TaskError("requested personal owner does not match the authenticated Gateway Issue actor")
    digest=request_digest(body)
    if args.expected_digest and digest != args.expected_digest:
        raise TaskError("request body changed after the preview event")
    branch_policy_evidence = None
    if (
        request.operation == "rest.request"
        and request.params.get("method") == "POST"
        and request.params.get("path") == "/git/refs"
        and is_target_branch_policy_repository(request.repository)
    ):
        branch_ref = request.params["body"]["ref"]
        branch_name = branch_ref[len("refs/heads/"):]
        try:
            branch_policy_evidence = verify_target_branch_policy_source(
                request.repository,
                branch_name,
                request.params.get("expected_policy_blob_sha"),
                request_json=lambda path: github_api_json(path, token=os.environ.get("GH_TOKEN")),
            )
        except BranchPolicyError as exc:
            raise TaskError(
                str(exc),
                stage="target_policy_verification",
                field="params.expected_policy_blob_sha",
                code="BRANCH_POLICY_SOURCE_UNVERIFIED",
            ) from exc
    standing_authorization = owner_standing_authorization(args.actor_id, args.actor_login, request.repository) if request.operation == "rest.refs.delete" else None
    if request.operation == "rest.refs.delete":
        if standing_authorization is None and request.params.get("confirm_no_linked_issue_work") is not True:
            raise TaskError("GH-005 requires the owner standing policy or explicit no-linked-work confirmation")
        if request.params.get("lifecycle_disposition") == "DISCARD" and request.params.get("confirm_unique_content_discard") is not True:
            raise TaskError("GH-005 DISCARD always requires explicit unique-content discard confirmation, including under owner standing authorization")
    values={
        "request_id":request.request_id,
        "operation":request.operation,
        "repository":request.repository,
        "repository_owner":request.repository.split("/",1)[0],
        "repository_name":request.repository.split("/",1)[1],
        "request_digest":digest,
        "explicit_intent_required":str(request.spec.high_risk).lower(),
        "capability_id":request.spec.capability_id,
    }
    if branch_policy_evidence is not None:
        values["branch_policy_evidence"] = json.dumps(
            branch_policy_evidence, sort_keys=True, separators=(",", ":")
        )
    if args.actor_login:
        values["actor_login"] = args.actor_login
    if standing_authorization is not None:
        values["owner_standing_authorization"] = json.dumps(standing_authorization, sort_keys=True, separators=(",", ":"))
    if request.operation == "rest.installation.repositories.list":
        values["installation_owner"] = request.params["owner_login"]
    if request.operation in {"bootstrap.adoption", "bootstrap.self_adoption"}:
        values["source_commit"] = request.params.get("source_commit", "")
        values["candidate_commit"] = request.params.get("candidate_commit", "")
        values["idempotency_key"] = request.params.get("idempotency_key", "")
        if request.operation == "bootstrap.adoption":
            values["bootstrap_mode"] = request.params.get("operation", "")
    elif request.operation == "workflow.dispatch":
        values["workflow"] = request.params["workflow"]
        values["ref"] = request.params["ref"]
        values["idempotency_key"] = workflow_dispatch_idempotency_key({
            "operation": request.operation,
            "target": {"repository": request.repository},
            "params": request.params,
        })
    elif request.operation in {"rest.releases.publish_bundle", "rest.releases.publish_from_workflow"}:
        values["idempotency_key"] = request.params.get("idempotency_key", "")
        if request.operation == "rest.releases.publish_from_workflow":
            values["retry_of_issue_number"] = request.params.get("retry_of_issue_number", "")
    for permission,value in permission_outputs(request).items():
        values["permission_"+PERMISSION_INPUTS[permission].replace("-","_")]=value
    _write_outputs(values)
    print(json.dumps({"status":"VALIDATED","request_id":request.request_id,"operation":request.operation,
        "repository":request.repository,"capability_id":request.spec.capability_id,
        "permissions":request.permissions,"explicit_intent_required":request.spec.high_risk,
        "branch_policy_evidence":branch_policy_evidence},sort_keys=True))
    return 0

def validate_batch(args: argparse.Namespace) -> int:
    """Validate a batch envelope and trusted actor without dispatching or mutating targets."""
    body = Path(args.body_file).read_text(encoding="utf-8")
    public_repositories = None
    if args.public_repositories_file:
        try:
            public_repositories = json.loads(Path(args.public_repositories_file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise TaskError("verified public repository inventory is invalid") from exc
        if not isinstance(public_repositories, list) or any(not isinstance(item, str) for item in public_repositories):
            raise TaskError("verified public repository inventory is invalid")
    try:
        batch = parse_batch_body(
            body,
            public_repositories=public_repositories,
            require_public_targets=bool(args.public_repositories_file),
        )
    except (BatchRequestError, TypeError, ValueError) as exc:
        raise TaskError("Gateway batch envelope is invalid") from exc
    policy = json.loads(Path(args.policy_file).read_text(encoding="utf-8"))
    trusted = policy.get("trusted_actor_ids")
    if not isinstance(trusted, list) or not trusted or any(type(x) is not int or x <= 0 for x in trusted):
        raise TaskError("Gateway API trusted_actor_ids policy is invalid")
    if type(args.actor_id) is not int or args.actor_id not in trusted:
        raise TaskError("authenticated GitHub actor is not trusted by Gateway policy")
    if args.expected_digest and batch.manifest_digest != args.expected_digest:
        raise TaskError("batch manifest changed after the admission event")
    values = {
        "batch_id": batch.batch_id,
        "manifest_digest": batch.manifest_digest,
        "subrequest_count": str(len(batch.subrequests)),
        "target_group_count": str(len(batch.target_groups())),
    }
    _write_outputs(values)
    print(json.dumps({
        "status": "VALIDATED",
        "batch_id": batch.batch_id,
        "subrequest_count": len(batch.subrequests),
        "target_group_count": len(batch.target_groups()),
    }, sort_keys=True))
    return 0


def write_usage_artifact(usage: ApiUsageCollector, path: str | Path | None = None) -> bool:
    """Persist only the collector's sanitized aggregate for workflow artifact upload."""
    target = Path(path or os.environ.get("GATEWAY_API_USAGE_FILE", "gateway-api-usage.json"))
    try:
        target.write_text(
            json.dumps(usage.snapshot(), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        return True
    except OSError:
        # Observability must never change the outcome of an API operation.
        return False


def run_execute(args: argparse.Namespace) -> int:
    body=Path(args.body_file).read_text(encoding="utf-8")
    try:
        request=parse_request(body)
    except TaskError as exc:
        if getattr(exc, "stage", None) is None:
            exc.stage = "request_validation"
        raise
    token=os.environ.get("GH_APP_TOKEN","")
    if not token:
        raise TaskError("GH_APP_TOKEN is unavailable")
    client=GitHubClient(token)
    source_issue_number=os.environ.get("GATEWAY_SOURCE_ISSUE_NUMBER")
    actor_id=os.environ.get("GATEWAY_ACTOR_ID")
    actor_login=os.environ.get("GATEWAY_ACTOR_LOGIN")
    try:
        source_issue_number_int=int(source_issue_number) if source_issue_number else None
        actor_id_int=int(actor_id) if actor_id else None
    except ValueError as exc:
        raise TaskError("authenticated Gateway source Issue context is malformed") from exc
    target_app_id = None
    target_installation_id = None
    if request.operation in {"gateway.instance.qualify", "bootstrap.adoption", "bootstrap.self_adoption", "rest.installation.repositories.list", "workflow.dispatch"}:
        try:
            target_app_id = int(os.environ.get("GATEWAY_APP_ID", ""))
            target_installation_id = int(os.environ.get("GATEWAY_INSTALLATION_ID", ""))
        except ValueError as exc:
            raise TaskError("Gateway App identity or installation ID output is unavailable") from exc
        if target_app_id <= 0 or target_installation_id <= 0:
            raise TaskError("Gateway App identity or installation ID output is invalid")
    standing_authorization = owner_standing_authorization(actor_id_int, actor_login, request.repository) if request.operation == "rest.refs.delete" else None
    usage = ApiUsageCollector(
        request.operation,
        request.spec.capability_id,
        operation_variant_for_request(
            request.operation,
            request.params,
            graphql_mutation=request.spec.graphql_mutation is True,
        ),
    )
    try:
        with capture_api_usage(usage), mutation_evidence_scope(client.mutation_evidence):
            try:
                execution_data=execute(
                    request,token,client=client,source_issue_number=source_issue_number_int,
                    actor_id=actor_id_int,actor_login=actor_login,
                    gateway_token=os.environ.get("GATEWAY_DISCOVERY_TOKEN"),
                    target_app_id=target_app_id,
                    target_installation_id=target_installation_id,
                    owner_standing_authorization=standing_authorization,
                )
                if client.mutation_evidence:
                    execution_data["mutation_evidence"] = client.mutation_evidence
                result=build_protocol_result(request,execution_data)
            except Exception as exc:
                exc.operation = request.operation
                exc.capability_id = request.spec.capability_id
                exc.mutation_evidence = client.mutation_evidence
                raise
    finally:
        write_usage_artifact(usage)
        summary_path=os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            try:
                with open(summary_path,"a",encoding="utf-8") as summary:
                    summary.write(usage.render_markdown())
            except Exception:
                # Observability must never change the outcome of an API operation.
                pass
    encoded=json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True)
    Path(args.output_file).write_text(encoded+"\n",encoding="utf-8")
    print(json.dumps({"request_id":request.request_id,"operation":request.operation,
        "status":result.get("status"),"result_file":args.output_file},sort_keys=True))
    return 0

def main() -> int:
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest="command",required=True)
    c=sub.add_parser("validate-contract")
    c.add_argument("--body-file",required=True)
    c.add_argument("--expected-digest")
    c.add_argument("--expected-request-id")
    c.add_argument("--expected-repository")
    c.set_defaults(func=validate_contract)
    v=sub.add_parser("validate")
    v.add_argument("--body-file",required=True)
    v.add_argument("--policy-file",default=".github/control-plane-policy.json")
    v.add_argument("--actor-id",required=True,type=int)
    v.add_argument("--actor-login")
    v.add_argument("--expected-digest")
    v.set_defaults(func=validate)
    b=sub.add_parser("validate-batch")
    b.add_argument("--body-file",required=True)
    b.add_argument("--policy-file",default=".github/control-plane-policy.json")
    b.add_argument("--actor-id",required=True,type=int)
    b.add_argument("--expected-digest")
    b.add_argument("--public-repositories-file")
    b.set_defaults(func=validate_batch)
    e=sub.add_parser("execute")
    e.add_argument("--body-file",required=True)
    e.add_argument("--output-file",default="gateway-result.json")
    e.set_defaults(func=run_execute)
    args=parser.parse_args()
    try:
        return args.func(args)
    except TaskError as exc:
        message = _safe_task_error(exc)
        context = " ".join(part for part in (getattr(exc, "operation", ""), getattr(exc, "capability_id", "")) if part)
        if context:
            message = "Operation/capability " + context + ": " + message
        stage = getattr(exc, "stage", None) or ("request_validation" if args.command in {"validate", "validate-contract", "validate-batch"} else "execution")
        field = getattr(exc, "field", "") or ""
        code = getattr(exc, "code", "") or ""
        if stage == "request_validation":
            field, code = _request_validation_diagnostic(exc)
        _write_outputs({
            "error_status": "REJECTED" if stage == "request_validation" else "ERROR",
            "error_stage": stage,
            "error_field": field,
            "error_code": code or ("INVALID_REQUEST" if stage == "request_validation" else "EXECUTION_FAILED"),
            "error_message": message,
            "error_category": "EXECUTOR_REJECTED" if args.command == "execute" else "REQUEST_REJECTED",
            "error_operation": getattr(exc, "operation", "") or "",
            "error_capability_id": getattr(exc, "capability_id", "") or "",
            "error_mutation_evidence": json.dumps(getattr(exc, "mutation_evidence", []), ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            "error_retryable": "false",
            "error_summary": message,
        })
        prefix = "GATEWAY_REQUEST_REJECTED" if stage == "request_validation" else "GATEWAY_EXECUTION_FAILED"
        print(prefix + ": " + json.dumps({
            "status": "REJECTED" if stage == "request_validation" else "ERROR",
            "stage": stage,
            "field": getattr(exc, "field", "") or "",
            "code": getattr(exc, "code", "") or ("INVALID_REQUEST" if stage == "request_validation" else "EXECUTION_FAILED"),
            "message": message,
        }, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 2
    except (OSError,ValueError,KeyError,TypeError) as exc:
        # Never echo request payloads or API response bodies to Actions logs.
        print(f"GATEWAY_REQUEST_REJECTED: {type(exc).__name__}",file=sys.stderr)
        return 2
    except Exception as exc:
        if args.command == "execute":
            details = _execution_error_details(exc)
            _write_outputs({
                "error_category": details["category"],
                "error_code": details["error_code"],
                "error_http_status": details["http_status"],
                "error_stage": details["stage"],
                "error_retryable": details["retryable"],
                "error_accepted_permissions": details["accepted_permissions"],
                "error_rate_limit_limit": details["rate_limit_limit"],
                "error_rate_limit_remaining": details["rate_limit_remaining"],
                "error_rate_limit_used": details["rate_limit_used"],
                "error_rate_limit_reset": details["rate_limit_reset"],
                "error_rate_limit_resource": details["rate_limit_resource"],
                "error_retry_after": details["retry_after"],
                "error_retry_at": details["retry_at"],
                "error_retry_safe": details["retry_safe"],
                "error_summary": details["summary"],
                "error_operation": details.get("operation", ""),
                "error_capability_id": details.get("capability_id", ""),
                "error_mutation_evidence": details.get("mutation_evidence", "[]"),
            })
        print(f"GATEWAY_EXECUTION_FAILED: {_safe_execution_error(exc)}",file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
