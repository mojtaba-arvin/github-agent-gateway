"""CLI used only by Gateway-owned GitHub Actions workflows."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .api_contract import MARKER, PERMISSION_INPUTS, parse_request, permission_outputs, request_digest
from .api_executor import GitHubAPIError, execute
from .protocol import build_protocol_result
from .task import TaskError

def _safe_task_error(exc: TaskError) -> str:
    # TaskError messages are curated validation/guardrail reasons, not raw API
    # responses. Normalize control characters and cap output to avoid log injection.
    message = " ".join(str(exc).split())
    return message[:240]


def _safe_execution_error(exc: Exception) -> str:
    """Expose bounded API diagnostics without leaking response bodies or request data."""
    if isinstance(exc, GitHubAPIError):
        details = [f"HTTP {exc.status}"]
        if exc.stage:
            details.append(f"stage={exc.stage}")
        accepted = exc.headers.get("x-accepted-github-permissions")
        if accepted:
            details.append(f"accepted_permissions={' '.join(accepted.split())[:160]}")
        if exc.rate_limited:
            details.append("category=RATE_LIMITED")
        elif exc.status == 403:
            details.append("category=FORBIDDEN")
        return "GitHubAPIError (" + "; ".join(details) + ")"
    return type(exc).__name__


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

def validate(args: argparse.Namespace) -> int:
    body=Path(args.body_file).read_text(encoding="utf-8")
    request=parse_request(body)
    policy=json.loads(Path(args.policy_file).read_text(encoding="utf-8"))
    trusted=policy.get("trusted_actor_ids")
    if not isinstance(trusted,list) or not trusted or any(type(x) is not int or x<=0 for x in trusted):
        raise TaskError("Gateway API trusted_actor_ids policy is invalid")
    if type(args.actor_id) is not int or args.actor_id not in trusted:
        raise TaskError("authenticated GitHub actor is not trusted by Gateway policy")
    digest=request_digest(body)
    if args.expected_digest and digest != args.expected_digest:
        raise TaskError("request body changed after the preview event")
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
    for permission,value in permission_outputs(request).items():
        values["permission_"+PERMISSION_INPUTS[permission].replace("-","_")]=value
    _write_outputs(values)
    print(json.dumps({"request_id":request.request_id,"operation":request.operation,
        "repository":request.repository,"capability_id":request.spec.capability_id,
        "permissions":request.permissions,"explicit_intent_required":request.spec.high_risk},sort_keys=True))
    return 0

def run_execute(args: argparse.Namespace) -> int:
    body=Path(args.body_file).read_text(encoding="utf-8")
    request=parse_request(body)
    token=os.environ.get("GH_APP_TOKEN","")
    if not token:
        raise TaskError("GH_APP_TOKEN is unavailable")
    source_issue_number=os.environ.get("GATEWAY_SOURCE_ISSUE_NUMBER")
    actor_id=os.environ.get("GATEWAY_ACTOR_ID")
    actor_login=os.environ.get("GATEWAY_ACTOR_LOGIN")
    try:
        source_issue_number_int=int(source_issue_number) if source_issue_number else None
        actor_id_int=int(actor_id) if actor_id else None
    except ValueError as exc:
        raise TaskError("authenticated Gateway source Issue context is malformed") from exc
    result=build_protocol_result(request,execute(
        request,token,source_issue_number=source_issue_number_int,
        actor_id=actor_id_int,actor_login=actor_login,
    ))
    encoded=json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True)
    Path(args.output_file).write_text(encoded+"\n",encoding="utf-8")
    print(json.dumps({"request_id":request.request_id,"operation":request.operation,
        "status":result.get("status"),"result_file":args.output_file},sort_keys=True))
    return 0

def main() -> int:
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest="command",required=True)
    v=sub.add_parser("validate")
    v.add_argument("--body-file",required=True)
    v.add_argument("--policy-file",default=".github/control-plane-policy.json")
    v.add_argument("--actor-id",required=True,type=int)
    v.add_argument("--expected-digest")
    v.set_defaults(func=validate)
    e=sub.add_parser("execute")
    e.add_argument("--body-file",required=True)
    e.add_argument("--output-file",default="gateway-result.json")
    e.set_defaults(func=run_execute)
    args=parser.parse_args()
    try:
        return args.func(args)
    except TaskError as exc:
        print(f"GATEWAY_REQUEST_REJECTED: TaskError: {_safe_task_error(exc)}",file=sys.stderr)
        return 2
    except (OSError,ValueError,KeyError,TypeError) as exc:
        # Never echo request payloads or API response bodies to Actions logs.
        print(f"GATEWAY_REQUEST_REJECTED: {type(exc).__name__}",file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"GATEWAY_EXECUTION_FAILED: {_safe_execution_error(exc)}",file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
