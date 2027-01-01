"""Dispatch due initial and rate-limited Gateway requests through one durable queue."""
from __future__ import annotations
import hashlib, json, os, re, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
from functools import wraps
from pathlib import Path
# Direct script execution starts in scripts/; restore the repository import root.
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from gateway.result_rendering import extract_result_json
from typing import Any
from gateway.rate_limit import is_rate_limit_response
from gateway.queue_config import queue_max_batch, dispatch_max_workers
from gateway.api_usage import ApiUsageCollector, capture_api_usage, operation_variant_for_request, record_api_request
from gateway.api_cli import write_usage_artifact
from gateway.issue_lifecycle import close_reason_for_result
from gateway.reconciliation import (
    REASON_REQUIRED_EVIDENCE, ReasonCode, build_reconciliation_notice,
    classify_reconciliation_reason, diagnose_read_only, merge_reconciliation_context,
    find_existing_reconciliation_notice, render_reconciliation_notice,
)
from gateway.mutation_lifecycle import (
    begin_mutation, finish_mutation, mutation_evidence_scope,
    mutation_evidence_summary, record_readback,
)
MUTATION_EVIDENCE: list[dict[str, Any]] = []
API="https://api.github.com"
MARKER="gateway-queue:v1"
INBOX_MARKER="gateway-inbox:v1"
TRUSTED_RESULT_AUTHORS={"github-actions[bot]","mojtaba-repository-automation[bot]"}
MAX_ISSUES=1000
MAX_MANUAL_REVIEW_CASES=MAX_ISSUES
MAX_BATCH=5
MAX_GRAPHQL_COMMENT_BATCH_ISSUES=10
MAX_GRAPHQL_COMMENT_WINDOW=20
QUEUE_LAG_WARNING_SECONDS=900
# Keep each Actions run-list response below the Gateway API's 1 MiB response limit.
ORPHAN_PREVIEW_RUN_PAGE_SIZE=20
MAX_WORKFLOW_RUN_PAGES=10
MAX_RECOVERY_RECONCILE_PAGES=2
MAX_RECOVERY_RECONCILE_ISSUES=100
MAX_RECOVERY_DISPATCHING_RECORDS=20
# Closed legacy inbox history can exceed the normal 1,000-record active scan cap.
MAX_TERMINAL_RECOVERY_PAGES=15
MAX_TERMINAL_RECOVERY_ISSUES=1500
# Inventory scans report bounded partial results instead of failing on large indexes.
MAX_INVENTORY_PAGES=10
MAX_INVENTORY_ISSUES=MAX_ISSUES
MAX_INVENTORY_TOTAL_ISSUES=MAX_INVENTORY_ISSUES*4
MANUAL_REVIEW_LABEL="gateway-reconciliation-required"
FINALIZED_UNCONFIRMED_LABEL="gateway-result-unconfirmed"
LEGACY_MANUAL_REVIEW_LABEL="gateway-manual-review"
LEGACY_AWAITING_MERGE_LABEL="gateway-awaiting-merge"
MANUAL_REVIEW_LABEL_READY=False
APPLY_TIMEOUT_MINUTES=20
LEASE_SLOT_MINUTES=APPLY_TIMEOUT_MINUTES+5
LEASE_SAFETY_MINUTES=15
METRICS={"api_calls":0,"api_reads":0,"api_writes":0,"api_errors":0,"http_error_responses":0,"handled_http_errors":0,"transport_errors":0,
    "rate_limit_responses":0,"actions_read_api_calls":0,"last_rate_limit_headers":{},
    "issues_pages":0,"comments_pages":0,"actions_run_lookups":0,
    "active_queue_issues_scanned":0,"manual_review_issues_scanned":0,"other_issues_scanned":0,
    "active_queue_comments_pages":0,"manual_review_comments_pages":0,"other_comments_pages":0,
    "active_queue_comments_elapsed_ms":0,"manual_review_comments_elapsed_ms":0,"other_comments_elapsed_ms":0,
    "graphql_comment_batches":0,"graphql_comment_cost":0,"graphql_comment_remaining":-1,"graphql_comment_fallback_issues":0,"graphql_comment_marker_fallback_issues":0,"graphql_comment_errors":0,"reconciliation_reason_counts":{},"reconciliation_unresolved_reason_counts":{},"reconciliation_resolution_counts":{},"reconciliation_resolutions_by_outcome":{},"reconciliation_false_positive_count":0,"reconciliation_cases_created":0,"reconciliation_owner_notifications":0,"reconciliation_duplicate_events_suppressed":0,"manual_review_age_seconds":[],"queue_batch_limit":MAX_BATCH,"dispatch_max_workers":1}
def has_reconciliation_label(labels:set[str])->bool:
    return bool({MANUAL_REVIEW_LABEL,LEGACY_MANUAL_REVIEW_LABEL,LEGACY_AWAITING_MERGE_LABEL}&labels)

def is_manual_review_candidate(issue:dict[str,Any],labels:set[str],targeted_issue_number:int|None=None)->bool:
    """Allow exact read-only re-diagnosis of a closed finalized-unconfirmed receipt."""
    targeted_finalized_receipt=(
        type(targeted_issue_number) is int
        and issue.get("number")==targeted_issue_number
        and issue.get("state")=="closed"
        and FINALIZED_UNCONFIRMED_LABEL in labels
    )
    if targeted_finalized_receipt:
        return True
    if "gateway-request" in labels:
        return False
    return issue.get("state")=="open" and has_reconciliation_label(labels)

def add_manual_review(items:list[dict[str,Any]],issue:dict[str,Any],record:dict[str,Any])->None:
    number=issue.get("number")
    if type(number) is not int or any(item.get("issue_number")==number for item in items): return
    reason=" ".join(str(record.get("reason") or "reconciliation required").split()).replace("|","/")[:180]
    due=str(record.get("reconciliation_due_at") or "")
    owner=str(record.get("reconciliation_owner") or "")
    reason_code=str(record.get("reconciliation_reason_code") or classify_reconciliation_reason(record))
    age_seconds=0
    created_at=issue.get("created_at")
    if isinstance(created_at,str):
        try:
            created=datetime.fromisoformat(created_at.replace("Z","+00:00"))
            age_seconds=max(0,int((datetime.now(timezone.utc)-created).total_seconds()))
        except (ValueError,OverflowError):
            age_seconds=0
    for metric_name in ("reconciliation_reason_counts", "reconciliation_unresolved_reason_counts"):
        counts = METRICS.get(metric_name)
        if not isinstance(counts, dict):
            counts = {}
            METRICS[metric_name] = counts
        counts[reason_code] = int(counts.get(reason_code, 0)) + 1
    ages = METRICS.get("manual_review_age_seconds")
    if not isinstance(ages, list):
        ages = []
        METRICS["manual_review_age_seconds"] = ages
    ages.append(age_seconds)
    items.append({"issue_number":number,"request_id":str(record.get("request_id") or "")[:128],
        "reason_code":reason_code,"age_seconds":age_seconds,"owner":owner,"due_at":due,"reason":reason,
        "issue_url":f"https://github.com/{os.environ.get('GITHUB_REPOSITORY','')}/issues/{number}"})

def manual_review_report(items:list[dict[str,Any]])->list[str]:
    if not items: return ["No requests currently require bounded reconciliation."]
    lines=["| Issue | Reason code | Age (s) | Owner | Due (UTC) | Request ID | Reason |","|---|---|---:|---|---|---|---|"]
    for item in sorted(items,key=lambda x:x["issue_number"]):
        reason=" ".join(str(item.get("reason") or "").split()).replace("|","/")[:180]
        lines.append(f"| [#{item['issue_number']}]({item['issue_url']}) | {item.get('reason_code') or 'UNKNOWN_MUTATION_OUTCOME'} | {item.get('age_seconds',0)} | @{item.get('owner') or 'unassigned'} | {item.get('due_at') or 'not recorded'} | {item['request_id']} | {reason} |")
    return lines

def index_manual_review(token:str,owner:str,name:str,repository:str,repository_id:str,
        issue:dict[str,Any],record:dict[str,Any],items:list[dict[str,Any]],
        comments:list[dict[str,Any]]|None=None,diagnosis:dict[str,Any]|None=None)->None:
    """Persist an unresolved Gateway outcome as a closed audit receipt, never an open human task."""
    number=issue.get("number")
    if type(number) is not int: raise ValueError("unconfirmed Gateway receipt Issue number is invalid")
    record["reconciliation_owner"]=""
    record["reconciliation_due_at"]=""
    request_id=str(record.get("request_id") or f"issue-{number}")
    request_digest=str(record.get("request_digest") or "")
    record["reconciliation_reason_code"]=str(record.get("reconciliation_reason_code") or classify_reconciliation_reason(record))
    # Verify the complete comment history before the first write. An incomplete
    # inventory must never leave a half-finalized receipt or duplicate notice.
    if comments is None or len(comments) >= 50:
        complete_comments, inventory_complete = bounded_pages(
            token,
            f"/repos/{owner}/{name}/issues/{number}/comments?per_page=100",
            repository,
            repository_id,
            max_pages=10,
            max_records=MAX_ISSUES,
        )
        if not inventory_complete:
            raise RuntimeError(
                "reconciliation comment history is incomplete; refusing to create a potentially duplicate notice"
            )
        comments = complete_comments
    existing=find_existing_reconciliation_notice(comments,request_id,request_digest)
    terminal_payload=record.get("terminal_result_payload")
    reconciliation_result=(
        {"status":record.get("terminal_status") or "", "payload":terminal_payload}
        if isinstance(terminal_payload,dict) else None
    )
    final_diagnosis={
        **(diagnosis or {}),
        "status":"finalized_unresolved",
        "reason":str((diagnosis or {}).get("reason") or record.get("reason") or "Gateway could not safely resolve the operation outcome."),
        "resolution":"terminal_unresolved_no_replay",
        "close_reason":"not_planned",
        "retry_authorized":False,
    }
    notice=build_reconciliation_notice(
        number,record,"","",result=reconciliation_result,diagnosis=final_diagnosis
    )
    notice["policy"]="Gateway request lifecycle is finalized; unresolved outcome is preserved for explicit future inspection; never replay an ambiguous mutation."
    body=render_reconciliation_notice(notice)

    # The label is a historical classification on a closed receipt, not a task queue.
    global MANUAL_REVIEW_LABEL_READY
    if not MANUAL_REVIEW_LABEL_READY:
        try:
            api(token,"POST",f"/repos/{owner}/{name}/labels",{
                "name":FINALIZED_UNCONFIRMED_LABEL,"color":"b60205",
                "description":"Closed Gateway request receipt with an unconfirmed outcome; no automatic replay or open manual-review task"})
        except QueueAPIError as exc:
            if exc.status!=422: raise
            mark_handled_http_error(exc,422)
        MANUAL_REVIEW_LABEL_READY=True
    labels={item.get("name") for item in (issue.get("labels") or []) if isinstance(item,dict)}
    if FINALIZED_UNCONFIRMED_LABEL not in labels:
        api(token,"POST",f"/repos/{owner}/{name}/issues/{number}/labels",{"labels":[FINALIZED_UNCONFIRMED_LABEL]})
    for stale in (MANUAL_REVIEW_LABEL,LEGACY_MANUAL_REVIEW_LABEL,LEGACY_AWAITING_MERGE_LABEL,"gateway-request"):
        if stale in labels:
            try: api(token,"DELETE",f"/repos/{owner}/{name}/issues/{number}/labels/{stale}")
            except QueueAPIError as exc:
                if exc.status!=404: raise
                mark_handled_http_error(exc,404)
    if existing:
        if existing[1]!=notice:
            api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{existing[0]['id']}",{"body":body})
        METRICS["reconciliation_duplicate_events_suppressed"] = int(
            METRICS.get("reconciliation_duplicate_events_suppressed", 0)
        ) + 1
    else:
        api(token,"POST",f"/repos/{owner}/{name}/issues/{number}/comments",{"body":body})
        METRICS["reconciliation_cases_created"] = int(METRICS.get("reconciliation_cases_created", 0)) + 1
    # The Issue is a Gateway-operation receipt, not a human task queue.
    # Preserve an existing terminal close reason, but never leave a stale assignee.
    if issue.get("state") != "closed":
        api(token,"PATCH",f"/repos/{owner}/{name}/issues/{number}",{"state":"closed","state_reason":"not_planned","assignees":[]})
    else:
        api(token,"PATCH",f"/repos/{owner}/{name}/issues/{number}",{"assignees":[]})
    add_manual_review(items,issue,record)


def read_public_target(repository:str,path:str)->tuple[int|None,Any]:
    """Perform a bounded unauthenticated GET only after the caller verifies public visibility."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repository):
        return None,None
    if (
        not isinstance(path,str)
        or (path!=f"/repos/{repository}" and not path.startswith(f"/repos/{repository}/"))
        or ".." in path.split("/")
    ):
        return None,None
    headers={
        "Accept":"application/vnd.github+json",
        "User-Agent":"github-agent-gateway-reconciliation",
        "X-GitHub-Api-Version":"2022-11-28",
    }
    target_token=os.environ.get("GATEWAY_TARGET_READ_TOKEN","")
    allowed_targets={
        item.strip().casefold()
        for item in os.environ.get("GATEWAY_TARGET_READ_REPOSITORIES","").split(",")
        if item.strip()
    }
    if target_token and repository.casefold() in allowed_targets:
        headers["Authorization"]="Bearer "+target_token
    request=urllib.request.Request(API+path,method="GET",headers=headers)
    try:
        with urllib.request.urlopen(request,timeout=8) as response:
            final=urllib.parse.urlsplit(response.geturl())
            expected=urllib.parse.urlsplit(API+path)
            if final.scheme!="https" or final.hostname!="api.github.com" or final.path!=expected.path:
                return None,None
            raw=response.read(1_000_001)
            if len(raw)>1_000_000: return 413,None
            return response.status,json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        final=urllib.parse.urlsplit(exc.geturl())
        expected=urllib.parse.urlsplit(API+path)
        if final.scheme!="https" or final.hostname!="api.github.com" or final.path!=expected.path:
            return None,None
        raw=exc.read(2048)
        try: payload=json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError,UnicodeDecodeError): payload={}
        return exc.code,payload
    except (urllib.error.URLError,TimeoutError,ValueError,UnicodeDecodeError):
        return None,None


def publish_reconciliation_resolution(token:str,owner:str,name:str,repository:str,
        issue:dict[str,Any],queue_comment:dict[str,Any]|None,record:dict[str,Any],
        comments:list[dict[str,Any]],diagnosis:dict[str,Any])->bool:
    """Publish an idempotent audit and close only a read-only verified disposition."""
    retry_authorized=diagnosis.get("retry_authorized") is True
    if diagnosis.get("status")!="resolved":
        return False
    if retry_authorized and not (
        diagnosis.get("reason_code")=="RELEASE_WORKFLOW_SAFE_TO_RETRY"
        and diagnosis.get("resolution")=="safe_to_retry"
        and record.get("operation")=="rest.releases.publish_from_workflow"
        and diagnosis.get("close_reason")=="not_planned"
    ):
        return False
    if not retry_authorized and diagnosis.get("retry_authorized") is not False:
        return False
    close_reason=diagnosis.get("close_reason")
    if close_reason not in {"completed","not_planned"}:
        return False
    number=issue.get("number")
    if type(number) is not int or number<=0: return False
    request_id=str(record.get("request_id") or f"issue-{number}")
    request_digest=str(record.get("request_digest") or "")
    diagnosis_evidence=diagnosis.get("evidence") if isinstance(diagnosis.get("evidence"),dict) else {}
    verified_published_release=(
        record.get("operation")=="rest.releases.publish_from_workflow"
        and diagnosis.get("reason_code")==ReasonCode.SEMANTIC_POSTCONDITION_VERIFIED.value
        and diagnosis.get("resolution")=="published"
    )
    if verified_published_release:
        verified_count=diagnosis_evidence.get("mutation_count")
        verified_digest=diagnosis_evidence.get("mutation_evidence_sha256")
        if (
            type(verified_count) is not int or verified_count != 3
            or not isinstance(verified_digest,str) or len(verified_digest)!=64
            or any(char not in "0123456789abcdef" for char in verified_digest)
            or (record.get("mutation_count") is not None and record.get("mutation_count") != verified_count)
            or (record.get("mutation_evidence_sha256") and record.get("mutation_evidence_sha256") != verified_digest)
        ):
            return False
        record["mutation_count"]=verified_count
        record["mutation_evidence_sha256"]=verified_digest
        previous_terminal_status=str(record.get("terminal_status") or "RESULT_UNCONFIRMED")
        if previous_terminal_status!="SUCCESS":
            record["original_terminal_status"]=record.get("original_terminal_status") or previous_terminal_status
        record["terminal_status"]="ok"
    due=str(record.get("reconciliation_due_at") or "")
    if not due:
        due=(datetime.now(timezone.utc)+timedelta(minutes=60)).replace(microsecond=0).isoformat().replace("+00:00","Z")
    source_reason_code=str(record.get("reconciliation_reason_code") or classify_reconciliation_reason(record,record.get("terminal_result_payload")))
    record["reconciliation_source_reason_code"]=source_reason_code
    record["reconciliation_reason_code"]=str(diagnosis.get("reason_code") or ReasonCode.UNKNOWN_MUTATION_OUTCOME.value)
    notice=build_reconciliation_notice(number,record,owner,due,diagnosis=diagnosis)
    if notice.get("evidence_complete") is not True or notice.get("missing_evidence") != []:
        return False
    existing=find_existing_reconciliation_notice(comments,request_id,request_digest)
    if existing:
        if existing[1]!=notice:
            api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{existing[0]['id']}",{"body":render_reconciliation_notice(notice)})
    else:
        api(token,"POST",f"/repos/{owner}/{name}/issues/{number}/comments",{"body":render_reconciliation_notice(notice)})
    resolved_inbox_exists=False
    for comment in comments:
        if (comment.get("user") or {}).get("login") not in TRUSTED_RESULT_AUTHORS: continue
        body=str(comment.get("body") or "")
        if not body.startswith(INBOX_MARKER): continue
        try: payload=json.loads(body[len(INBOX_MARKER):].strip())
        except (ValueError,TypeError): continue
        if isinstance(payload,dict) and payload.get("request_id")==request_id and payload.get("status")=="RESOLVED" and payload.get("resolution")==diagnosis.get("resolution"):
            resolved_inbox_exists=True
            break
    observed_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z")
    inbox_diagnosis={**diagnosis,"status":"RESOLVED","failure_code":diagnosis.get("reason_code",""),
        "terminal_status":record.get("terminal_status") or ("ok" if close_reason=="completed" else "rejected"),
        "terminal_result_comment_id":record.get("terminal_result_comment_id") or ""}
    if not resolved_inbox_exists:
        api(token,"POST",f"/repos/{owner}/{name}/issues/{number}/comments",{
            "body":render_inbox_diagnosis(number,request_id,inbox_diagnosis,observed_at)})
    record.update(status="completed" if close_reason=="completed" else "failed",
        reconciliation_reason_code=str(diagnosis.get("reason_code") or ReasonCode.UNKNOWN_MUTATION_OUTCOME.value),
        reconciliation_resolution=str(diagnosis.get("resolution") or ""),
        reconciliation_evidence=diagnosis.get("evidence") or {},
        reconciliation_close_reason=close_reason,
        reconciliation_resolved_at=observed_at,
        retry_authorized=retry_authorized)
    record.setdefault("terminal_status","ok" if close_reason=="completed" else "rejected")
    record.setdefault("terminal_at",observed_at)
    if queue_comment and type(queue_comment.get("id")) is int:
        api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{queue_comment['id']}",{"body":render(record)})
    api(token,"PATCH",f"/repos/{owner}/{name}/issues/{number}",{"state":"closed","state_reason":close_reason,"assignees":[]})
    labels={item.get("name") for item in (issue.get("labels") or []) if isinstance(item,dict)}
    stale_labels=["gateway-request",MANUAL_REVIEW_LABEL,LEGACY_MANUAL_REVIEW_LABEL,LEGACY_AWAITING_MERGE_LABEL]
    if verified_published_release:
        stale_labels.append(FINALIZED_UNCONFIRMED_LABEL)
    for stale in stale_labels:
        if stale in labels:
            try: api(token,"DELETE",f"/repos/{owner}/{name}/issues/{number}/labels/{stale}")
            except QueueAPIError as exc:
                if exc.status!=404: raise
                mark_handled_http_error(exc,404)
    key=str(diagnosis.get("resolution") or "unresolved")
    METRICS["reconciliation_resolution_counts"][key]=METRICS["reconciliation_resolution_counts"].get(key,0)+1
    outcomes = METRICS.get("reconciliation_resolutions_by_outcome")
    if not isinstance(outcomes, dict):
        outcomes = {}
        METRICS["reconciliation_resolutions_by_outcome"] = outcomes
    outcomes[key] = int(outcomes.get(key, 0)) + 1
    if key in {"no_reachable_change", "semantic_postcondition_verified"}:
        METRICS["reconciliation_false_positive_count"] = int(
            METRICS.get("reconciliation_false_positive_count", 0)
        ) + 1
    for reason_code in {source_reason_code,str(diagnosis.get("reason_code") or ReasonCode.UNKNOWN_MUTATION_OUTCOME.value)}:
        METRICS["reconciliation_reason_counts"][reason_code]=METRICS["reconciliation_reason_counts"].get(reason_code,0)+1
    return True

class QueueAPIError(RuntimeError):
    def __init__(self,status:int,headers:Any,message:str=""):
        self.status=status
        self.headers={str(k).lower():str(v) for k,v in (headers or {}).items()}
        self.message=message[:2000]
        super().__init__(f"GitHub queue API returned HTTP {status}")

def mark_handled_http_error(exc:QueueAPIError,expected_status:int)->None:
    """Count a narrowly expected HTTP response only where the caller handles it."""
    if exc.status==expected_status:
        METRICS["handled_http_errors"]+=1
def record_rate_limit_metrics(status:int,headers:Any,detail:str)->None:
    if not is_rate_limit_response(status,headers,detail): return
    METRICS["rate_limit_responses"]+=1
    normalized={str(key).lower():str(value) for key,value in (headers or {}).items()}
    allowed={
        "limit":"x-ratelimit-limit",
        "remaining":"x-ratelimit-remaining",
        "reset":"x-ratelimit-reset",
        "resource":"x-ratelimit-resource",
        "retry_after":"retry-after",
    }
    METRICS["last_rate_limit_headers"]={
        name:normalized[header][:64] for name,header in allowed.items() if header in normalized
    }

def api(token:str,method:str,path:str,payload:Any=None)->tuple[Any,dict[str,str]]:
    METRICS["api_calls"]+=1
    if method.upper()=="GET": METRICS["api_reads"]+=1
    else: METRICS["api_writes"]+=1
    if not path.startswith("/") or path.startswith("//") or ".." in path.split("/"): raise ValueError("unsafe queue API path")
    effective_token=token
    credential_kind=os.environ.get("GATEWAY_GH_TOKEN_CREDENTIAL_KIND","unknown")
    gateway_repository=os.environ.get("GITHUB_REPOSITORY","")
    gateway_repository_id=os.environ.get("GATEWAY_REPOSITORY_ID","")
    gateway_actions_prefixes=[]
    if gateway_repository: gateway_actions_prefixes.append(f"/repos/{gateway_repository}/actions/")
    if gateway_repository_id: gateway_actions_prefixes.append(f"/repositories/{gateway_repository_id}/actions/")
    request_path=path.split("?",1)[0]
    if (os.environ.get("GATEWAY_FORCE_JOB_TOKEN_ACTIONS_READ") != "true"
            and method.upper()=="GET"
            and any(request_path.startswith(prefix) for prefix in gateway_actions_prefixes)):
        actions_read_token=os.environ.get("GATEWAY_ACTIONS_READ_TOKEN","")
        if actions_read_token:
            effective_token=actions_read_token
            credential_kind="installation"
            METRICS["actions_read_api_calls"]+=1
    data=None if payload is None else json.dumps(payload,separators=(",",":")).encode()
    headers={"Accept":"application/vnd.github+json","Authorization":"Bearer "+effective_token,"X-GitHub-Api-Version":"2022-11-28","User-Agent":"github-agent-gateway-queue"}
    if data is not None: headers["Content-Type"]="application/json"
    req=urllib.request.Request(API+path,data=data,method=method,headers=headers)
    started=time.monotonic()
    with mutation_evidence_scope(MUTATION_EVIDENCE,client_family="queue_worker"):
        mutation=begin_mutation(method,path,payload,client_family="queue_worker")
        try:
            with urllib.request.urlopen(req,timeout=20) as response:
                raw=response.read(1_000_001)
                elapsed=int((time.monotonic()-started)*1000)
                record_api_request(credential_kind=credential_kind,
                    api_family="graphql" if request_path.rstrip("/").endswith("/graphql") else "rest",
                    method=method,endpoint=request_path,status_code=response.status,
                    elapsed_ms=elapsed,headers=response.headers)
                if len(raw)>1_000_000:
                    finish_mutation(mutation,status=response.status,response=raw,elapsed_ms=elapsed,
                                    response_unreadable=True)
                    raise ValueError("queue API response exceeded safety limit")
                finish_mutation(mutation,status=response.status,response=raw,elapsed_ms=elapsed)
                if mutation is None:
                    record_readback(method,path,status=response.status,response=raw,related_to=path.split("?",1)[0])
                return (json.loads(raw.decode()) if raw else None),{k.lower():v for k,v in response.headers.items()}
        except urllib.error.HTTPError as exc:
            detail=exc.read(2048).decode("utf-8","replace")
            elapsed=int((time.monotonic()-started)*1000)
            record_api_request(credential_kind=credential_kind,
                api_family="graphql" if request_path.rstrip("/").endswith("/graphql") else "rest",
                method=method,endpoint=request_path,status_code=exc.code,
                elapsed_ms=elapsed,headers=exc.headers)
            finish_mutation(mutation,status=exc.code,response=detail.encode("utf-8"),
                            elapsed_ms=elapsed,error=exc)
            if mutation is None:
                record_readback(method,path,status=exc.code,response=detail.encode("utf-8"),error=exc,related_to=path.split("?",1)[0])
            METRICS["api_errors"]+=1
            METRICS["http_error_responses"]+=1
            record_rate_limit_metrics(exc.code,exc.headers,detail)
            raise QueueAPIError(exc.code,exc.headers,detail) from exc
        except urllib.error.URLError as exc:
            elapsed=int((time.monotonic()-started)*1000)
            record_api_request(credential_kind=credential_kind,
                api_family="graphql" if request_path.rstrip("/").endswith("/graphql") else "rest",
                method=method,endpoint=request_path,status_code=None,elapsed_ms=elapsed)
            finish_mutation(mutation,status=None,response=None,
                            elapsed_ms=elapsed,error=exc)
            if mutation is None:
                record_readback(method,path,status=None,error=exc,related_to=path.split("?",1)[0])
            METRICS["api_errors"]+=1
            METRICS["transport_errors"]+=1
            raise
def api_with_workflow_job_token(token:str,method:str,path:str,payload:Any=None)->tuple[Any,dict[str,str]]:
    """Use the repository-scoped workflow token for one Actions read, bypassing the App token."""
    previous=os.environ.get("GATEWAY_FORCE_JOB_TOKEN_ACTIONS_READ")
    os.environ["GATEWAY_FORCE_JOB_TOKEN_ACTIONS_READ"]="true"
    try:
        return api(token,method,path,payload)
    finally:
        if previous is None:
            os.environ.pop("GATEWAY_FORCE_JOB_TOKEN_ACTIONS_READ",None)
        else:
            os.environ["GATEWAY_FORCE_JOB_TOKEN_ACTIONS_READ"]=previous


def next_page_path(link_header:str,repository:str,repository_id:str)->str|None:
    import re
    match=re.search(r'<([^>]+)>;\s*rel="next"',link_header or "")
    if not match: return None
    parsed=urllib.parse.urlparse(match.group(1))
    if parsed.scheme!="https" or parsed.netloc!="api.github.com": raise ValueError("queue pagination returned an unexpected API URL")
    owner,name=repository.split("/",1)
    allowed=(f"/repos/{owner}/{name}/",f"/repositories/{repository_id}/")
    if not any(parsed.path.startswith(prefix) for prefix in allowed): raise ValueError("queue pagination escaped the exact Gateway repository")
    return parsed.path+("?"+parsed.query if parsed.query else "")

def pages(token:str,path:str,repository:str,repository_id:str,*,max_pages:int=10,max_records:int=MAX_ISSUES)->list[dict[str,Any]]:
    if type(max_pages) is not int or max_pages<1 or type(max_records) is not int or max_records<1:
        raise ValueError("queue pagination limits must be positive integers")
    result=[]; next_path=path
    for _ in range(max_pages):
        if "/comments?" in path: METRICS["comments_pages"]+=1
        elif "/issues?" in path: METRICS["issues_pages"]+=1
        page,headers=api(token,"GET",next_path)
        if not isinstance(page,list): raise ValueError("queue API returned an unexpected collection")
        result.extend(x for x in page if isinstance(x,dict))
        if len(result)>max_records: raise ValueError(f"queue scan exceeded its {max_records}-record safety limit")
        next_path=next_page_path(headers.get("link",""),repository,repository_id)
        if not next_path: return result
    raise ValueError(f"queue pagination exceeded {max_pages} pages")

def bounded_pages(token:str,path:str,repository:str,repository_id:str,*,max_pages:int,max_records:int)->tuple[list[dict[str,Any]],bool]:
    """Read a bounded collection and report whether the complete inventory was observed."""
    if type(max_pages) is not int or max_pages<1 or type(max_records) is not int or max_records<1:
        raise ValueError("bounded queue pagination limits must be positive integers")
    result=[]; next_path=path
    for _ in range(max_pages):
        if "/comments?" in path: METRICS["comments_pages"]+=1
        elif "/issues?" in path: METRICS["issues_pages"]+=1
        page,headers=api(token,"GET",next_path)
        if not isinstance(page,list): raise ValueError("queue API returned an unexpected collection")
        items=[item for item in page if isinstance(item,dict)]
        remaining=max_records-len(result)
        result.extend(items[:remaining])
        next_path=next_page_path(headers.get("link",""),repository,repository_id)
        if len(items)>remaining:
            return result,False
        if not next_path:
            return result,True
        if len(result)>=max_records:
            return result,False
    return result,not bool(next_path)

def inventory_issue_indexes(token:str,owner:str,name:str,repository:str,repository_id:str)->tuple[list[dict[str,Any]],dict[str,list[dict[str,Any]]],dict[str,Any]]:
    """Read bounded queue/review indexes and preserve exact completeness evidence."""
    def read_index(path:str)->tuple[list[dict[str,Any]],dict[str,Any]]:
        before=METRICS["issues_pages"]
        items,complete=bounded_pages(token,path,repository,repository_id,
            max_pages=MAX_INVENTORY_PAGES,max_records=MAX_INVENTORY_ISSUES)
        return items,{"pages":METRICS["issues_pages"]-before,"records":len(items),"complete":complete}
    queue_issues,queue_meta=read_index(
        f"/repos/{owner}/{name}/issues?state=all&labels=gateway-request&per_page=100"
    )
    review_indexes={}
    review_meta={}
    for label in (MANUAL_REVIEW_LABEL,LEGACY_MANUAL_REVIEW_LABEL,LEGACY_AWAITING_MERGE_LABEL):
        items,meta=read_index(
            f"/repos/{owner}/{name}/issues?state=all&labels={label}&per_page=100"
        )
        review_indexes[label]=items
        review_meta[label]=meta
    unique_review_numbers={
        item["number"] for items in review_indexes.values() for item in items
        if type(item.get("number")) is int
    }
    truncated=[]
    if not queue_meta["complete"]: truncated.append("queue")
    truncated.extend(f"review:{label}" for label,meta in review_meta.items() if not meta["complete"])
    metadata={
        "complete":not truncated,"truncated_indexes":truncated,
        "queue":queue_meta,"review_labels":review_meta,
        "manual_review_indexed_issues":len(unique_review_numbers),
        "limits":{"max_pages_per_index":MAX_INVENTORY_PAGES,
            "max_records_per_index":MAX_INVENTORY_ISSUES,
            "max_total_unique_issues":MAX_INVENTORY_TOTAL_ISSUES},
    }
    return queue_issues,review_indexes,metadata

def next_scheduled_queue_scan(now:int)->str:
    current=datetime.fromtimestamp(now,timezone.utc)
    schedule_minutes=sorted(set(range(2,60,5))|{13,43})
    candidates=[current.replace(minute=minute,second=0,microsecond=0)
        for minute in schedule_minutes if minute>current.minute]
    if not candidates:
        next_hour=current.replace(minute=0,second=0,microsecond=0)+timedelta(hours=1)
        candidates=[next_hour.replace(minute=schedule_minutes[0])]
    scheduled=min(candidates)
    return scheduled.replace(microsecond=0).isoformat().replace("+00:00","Z")

def queue_lag_warning(oldest_queued_age_seconds:int|None)->str|None:
    """Return a sanitized alert when the oldest queued request exceeds the operational threshold."""
    if type(oldest_queued_age_seconds) is not int or oldest_queued_age_seconds<QUEUE_LAG_WARNING_SECONDS:
        return None
    return (f"Oldest due Gateway Apply request has waited {oldest_queued_age_seconds}s "
        f"(warning threshold {QUEUE_LAG_WARNING_SECONDS}s). Inspect runner_state and per-target deferral reasons; "
        "do not bypass target serialization or dispatch overlapping mutations.")

def queue_lag_summary_lines(warning:str|None)->list[str]:
    """Return report lines for a queue-lag alert without mutating report state."""
    if not warning:
        return []
    return ["## Queue lag alert","", "- WARNING: "+warning, ""]

def write_queue_step_summary(report_lines:list[str])->None:
    """Write the completed queue report once, after all summary sections are assembled."""
    target=os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        Path(target).write_text("\n".join(report_lines)+"\n",encoding="utf-8")

def queue_continuation_decision(queue:list[dict[str,Any]],discover_result:str,
        same_group_self_dispatch:bool=False,recovery_job_status:str|None=None)->dict[str,Any]:
    """Decide one continuation; recovery status is intentionally not a dependency."""
    _=recovery_job_status
    if discover_result!="success":
        return {"dispatch":False,"reason":"discovery did not complete successfully"}
    if not queue:
        return {"dispatch":False,"reason":"no admitted requests"}
    if same_group_self_dispatch:
        return {"dispatch":False,"reason":"a same-group inbox dispatch is already pending"}
    return {"dispatch":True,"reason":"dispatch one next scan after the Apply batch"}

def queue_issue_order_key(issue:dict[str,Any],comments_by_issue:dict[int,list[dict[str,Any]]])->tuple[int,int,int]:
    """Prioritize queued requests by admission time; manual-review/history records cannot starve them."""
    number=issue.get("number") if type(issue.get("number")) is int else 0
    comments=comments_by_issue.get(number,[])
    latest_record=None
    for comment in comments:
        if (comment.get("user") or {}).get("login")!="github-actions[bot]":
            continue
        body=str(comment.get("body") or "")
        if body.startswith(MARKER):
            parsed=parse_marker(body)
            if parsed is not None:
                latest_record=parsed
    if issue.get("state")=="open" and isinstance(latest_record,dict) and latest_record.get("status")=="queued":
        queued_at=latest_record.get("queued_at") or latest_record.get("admitted_at") or issue.get("created_at","")
        try:
            return (0,epoch(str(queued_at)),number)
        except (ValueError,OverflowError):
            pass
    try:
        created_at=epoch(str(issue.get("created_at") or ""))
    except (ValueError,OverflowError):
        created_at=0
    return (1,created_at,number)


def queue_decision_record(issue:dict[str,Any],reason:str,retry_at:Any=None)->dict[str,Any]|None:
    number=issue.get("number")
    if type(number) is not int or number<=0:
        return None
    clean_reason=" ".join(str(reason).split()).replace("|","/")[:200]
    item={"issue_number":number,"reason":clean_reason}
    if isinstance(retry_at,str) and len(retry_at)<=64:
        item["retry_at"]=" ".join(retry_at.split()).replace("|","/")[:64]
    return item

def runner_state_snapshot()->dict[str,str]:
    names=("GITHUB_RUN_ID","GITHUB_RUN_ATTEMPT","GITHUB_RUN_NUMBER","GITHUB_WORKFLOW",
        "GITHUB_EVENT_NAME","GITHUB_EVENT_SCHEDULE","GITHUB_REF","GITHUB_JOB","RUNNER_NAME","RUNNER_OS")
    return {name.lower():os.environ.get(name,"") for name in names}

MAX_ADMISSION_SHADOW_CANDIDATES=100
MAX_REPOSITORY_QUEUED_RUNS=100
MAX_REPOSITORY_RUN_INVENTORY=10
MAX_STALE_RUN_SOURCE_LOOKUPS=3
STALE_QUEUED_RUN_AGE_SECONDS=300
CONTROL_PLANE_WORKFLOW_PREFIXES=("Gateway Issue Inbox Apply queue","Gateway Issue Inbox lease recovery","Gateway manual review")

def classify_queued_workflow_run(age_seconds:int,event:str,source_issues:list[dict[str,Any]],
        source_prs:list[dict[str,Any]],branch_exists:bool|None,
        cancel_requests:list[dict[str,Any]])->str:
    if age_seconds<STALE_QUEUED_RUN_AGE_SECONDS:
        return "recent_queue_wait"
    if cancel_requests and (
        any(item.get("state")!="closed" for item in cancel_requests)
        or len(cancel_requests)>1
    ):
        return "manual_review_required"
    if event=="pull_request":
        if source_prs:
            if any(item.get("state")=="open" for item in source_prs):
                return "active"
            if all(item.get("state")=="closed" for item in source_prs):
                return "stale_candidate"
            return "ambiguous"
        if branch_exists is False:
            return "stale_candidate"
        return "ambiguous"
    if source_issues:
        if any(item.get("state")=="open" for item in source_issues):
            return "active"
        if all(item.get("state")=="closed" for item in source_issues):
            return "stale_candidate"
    return "ambiguous"

def _search_queued_run_issues(token:str,owner:str,name:str,query:str)->list[dict[str,Any]]:
    encoded=urllib.parse.quote_plus(f"repo:{owner}/{name} is:issue {query}")
    payload,_=api(token,"GET",f"/search/issues?q={encoded}&per_page=10")
    items=payload.get("items") if isinstance(payload,dict) else None
    if not isinstance(items,list):
        raise ValueError("queued-run source search is malformed")
    return [item for item in items if isinstance(item,dict)]

def _queued_run_issue_summary(item:dict[str,Any])->dict[str,Any]:
    return {"number":item.get("number"),"title":" ".join(str(item.get("title") or "").split()).replace("|","/")[:120],
        "state":item.get("state") if item.get("state") in {"open","closed"} else "unknown",
        "is_pull_request":isinstance(item.get("pull_request"),dict)}

def cancel_verified_stale_queued_run(token:str,owner:str,name:str,run:dict[str,Any],now:int,allow_delete:bool=False)->str:
    run_id=run.get("id")
    if type(run_id) is not int or run_id<=0 or run.get("status")!="queued":
        return "invalid_or_nonqueued"
    created_at=run.get("created_at")
    if not isinstance(created_at,str) or now-epoch(created_at)<STALE_QUEUED_RUN_AGE_SECONDS:
        return "recent_or_unknown_age"
    jobs_payload,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=100")
    jobs=jobs_payload.get("jobs") if isinstance(jobs_payload,dict) else None
    jobs_total=jobs_payload.get("total_count") if isinstance(jobs_payload,dict) else None
    if not isinstance(jobs,list) or type(jobs_total) is not int or jobs_total!=len(jobs):
        raise ValueError("stale queued run job inventory is incomplete")
    if jobs:
        return "assigned_jobs"
    live,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
    identity=("workflow_id","path","event","head_branch","created_at")
    if live.get("status")!="queued" or any(live.get(key)!=run.get(key) for key in identity):
        return "state_changed"
    if now-epoch(str(live.get("created_at") or ""))<STALE_QUEUED_RUN_AGE_SECONDS:
        return "recent_after_recheck"
    try:
        api(token,"POST",f"/repos/{owner}/{name}/actions/runs/{run_id}/cancel")
    except QueueAPIError as exc:
        if exc.status!=409:
            raise
        latest,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if latest.get("status")=="completed":
            return "terminal_race"
        if latest.get("status")!="queued" or any(latest.get(key)!=run.get(key) for key in identity):
            return "state_changed"
        retry_jobs_payload,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=100")
        retry_jobs=retry_jobs_payload.get("jobs") if isinstance(retry_jobs_payload,dict) else None
        retry_total=retry_jobs_payload.get("total_count") if isinstance(retry_jobs_payload,dict) else None
        if not isinstance(retry_jobs,list) or type(retry_total) is not int or retry_total!=len(retry_jobs):
            raise ValueError("stale queued run job inventory is incomplete after 409")
        if retry_jobs:
            return "assigned_jobs"
        if not allow_delete:
            return "conflict_revalidated_manual_review"
        # The source PR must already be closed and its head branch absent before
        # the caller enables this last-resort deletion path. Revalidate exact run
        # identity and zero jobs immediately before DELETE; verify absence after.
        latest,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if latest.get("status")!="queued" or any(latest.get(key)!=run.get(key) for key in identity):
            return "state_changed"
        final_jobs_payload,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=100")
        final_jobs=final_jobs_payload.get("jobs") if isinstance(final_jobs_payload,dict) else None
        final_total=final_jobs_payload.get("total_count") if isinstance(final_jobs_payload,dict) else None
        if not isinstance(final_jobs,list) or type(final_total) is not int or final_total!=len(final_jobs):
            raise ValueError("stale queued run job inventory is incomplete before delete")
        if final_jobs:
            return "assigned_jobs"
        try:
            api(token,"DELETE",f"/repos/{owner}/{name}/actions/runs/{run_id}")
        except QueueAPIError as delete_exc:
            if delete_exc.status==404:
                try:
                    api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
                except QueueAPIError as read_exc:
                    if read_exc.status==404:
                        return "deleted_verified"
                    raise
                return "delete_unverified"
            if delete_exc.status in {403,409}:
                return "delete_conflict_manual_review"
            raise
        try:
            api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
        except QueueAPIError as read_exc:
            if read_exc.status==404:
                return "deleted_verified"
            raise
        return "delete_unverified"
    for _ in range(6):
        latest,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
        if latest.get("status")=="completed":
            return "cancelled_verified" if latest.get("conclusion")=="cancelled" else "terminal_race"
        if latest.get("status")!="queued":
            return "state_changed"
        time.sleep(1)
    raise ValueError("stale queued run cancellation was not verified")


def repository_queued_run_inventory(token:str,owner:str,name:str,now:int,cancel_stale:bool=False)->dict[str,Any]:
    """Bounded inventory; optional cancellation requires terminal source evidence and zero assigned jobs."""
    try:
        repository_id=os.environ.get("GATEWAY_REPOSITORY_ID","")
        path=f"/repos/{owner}/{name}/actions/runs?status=queued&per_page={MAX_REPOSITORY_QUEUED_RUNS}"
        runs=[]; total=None; pages_observed=0; pagination_complete=False
        total_consistent=True; duplicate_run_ids=False; seen_run_ids=set()
        for _ in range(MAX_WORKFLOW_RUN_PAGES):
            payload,headers=api_with_workflow_job_token(token,"GET",path)
            page_runs=payload.get("workflow_runs") if isinstance(payload,dict) else None
            page_total=payload.get("total_count") if isinstance(payload,dict) else None
            if not isinstance(page_runs,list) or any(not isinstance(run,dict) for run in page_runs):
                raise ValueError("repository queued-run inventory is malformed")
            if pages_observed==0:
                total=page_total
            elif page_total!=total:
                total_consistent=False
            for run in page_runs:
                run_id=run.get("id")
                if type(run_id) is int:
                    if run_id in seen_run_ids:
                        duplicate_run_ids=True
                        continue
                    seen_run_ids.add(run_id)
                runs.append(run)
            pages_observed+=1
            if len(runs)>MAX_ISSUES:
                raise ValueError("repository queued-run inventory exceeded its safety limit")
            next_path=next_page_path(headers.get("link",""),f"{owner}/{name}",repository_id)
            if not next_path:
                pagination_complete=True
                break
            path=next_path
        observed=[]
        for run in runs:
            try: age=max(0,now-epoch(str(run.get("created_at") or "")))
            except Exception: age=None
            observed.append((age,run))
        observed.sort(key=lambda item:item[0] if item[0] is not None else -1,reverse=True)
        inventory=[]
        source_lookups=0
        for age,run in observed[:MAX_REPOSITORY_RUN_INVENTORY]:
            run_id=run.get("id") if type(run.get("id")) is int else None
            event=str(run.get("event") or "")[:40]
            workflow=" ".join(str(run.get("name") or "").split()).replace("|","/")[:120]
            branch=" ".join(str(run.get("head_branch") or "").split()).replace("|","/")[:120]
            entry={"run_id":run_id,"workflow":workflow,"event":event,"branch":branch,
                "display_title":" ".join(str(run.get("display_title") or "").split()).replace("|","/")[:160],
                "created_at":str(run.get("created_at") or "")[:40],"age_seconds":age,
                "classification":"ambiguous","source_issues":[],"source_prs":[],"cancel_requests":[]}
            if any(workflow.startswith(prefix) for prefix in CONTROL_PLANE_WORKFLOW_PREFIXES):
                entry["classification"]="control_plane_wait"
            elif age is None:
                entry["classification"]="unknown_age"
            elif age<STALE_QUEUED_RUN_AGE_SECONDS:
                entry["classification"]="recent_queue_wait"
            elif source_lookups>=MAX_STALE_RUN_SOURCE_LOOKUPS:
                entry["classification"]="source_lookup_limit"
            else:
                source_lookups+=1
                source_issues=[];source_prs=[];cancel_requests=[];branch_exists=None;matches=[]
                run_id_query=str(run_id) if run_id is not None else ""
                if run_id_query:
                    matches=_search_queued_run_issues(token,owner,name,run_id_query)
                    cancel_matches=_search_queued_run_issues(token,owner,name,f'"workflow.run.cancel" {run_id_query}')
                    cancel_requests=[_queued_run_issue_summary(item) for item in cancel_matches
                        if is_gateway_request_issue(item)]
                cancel_numbers={item.get("number") for item in cancel_requests}
                if event=="workflow_dispatch" and run_id_query:
                    source_issues=[_queued_run_issue_summary(item) for item in matches
                        if is_gateway_request_issue(item) and item.get("number") not in cancel_numbers]
                elif event=="issue_comment" and entry["display_title"]:
                    title_query=urllib.parse.quote_plus(f'repo:{owner}/{name} is:issue in:title "{entry["display_title"]}"')
                    payload,_=api(token,"GET",f"/search/issues?q={title_query}&per_page=10")
                    matches=payload.get("items") if isinstance(payload,dict) else None
                    if not isinstance(matches,list): raise ValueError("issue-comment source search is malformed")
                    source_issues=[_queued_run_issue_summary(item) for item in matches
                        if isinstance(item,dict) and item.get("title")==entry["display_title"]]
                elif event=="pull_request" and branch:
                    head_query=urllib.parse.quote_plus(f"{owner}:{branch}")
                    prs,_=api(token,"GET",f"/repos/{owner}/{name}/pulls?state=all&head={head_query}&per_page=20")
                    if not isinstance(prs,list): raise ValueError("pull-request source inventory is malformed")
                    source_prs=[{"number":item.get("number"),"title":" ".join(str(item.get("title") or "").split()).replace("|","/")[:120],
                        "state":item.get("state") if item.get("state") in {"open","closed"} else "unknown",
                        "merged":bool(item.get("merged_at"))} for item in prs if isinstance(item,dict)]
                    if not source_prs or all(item.get("state")=="closed" for item in source_prs):
                        try:
                            api(token,"GET",f"/repos/{owner}/{name}/branches/{urllib.parse.quote(branch,safe='')}")
                            branch_exists=True
                        except QueueAPIError as exc:
                            if exc.status==404:
                                mark_handled_http_error(exc,404);branch_exists=False
                            else: raise
                entry["source_issues"]=source_issues[:10]
                entry["source_prs"]=source_prs[:10]
                entry["cancel_requests"]=cancel_requests[:10]
                entry["prior_cancel_request_numbers"]=[item.get("number") for item in cancel_requests if item.get("state")=="closed"]
                entry["branch_exists"]=branch_exists
                entry["classification"]=classify_queued_workflow_run(
                    age or 0,event,source_issues,source_prs,branch_exists,cancel_requests)
                if cancel_stale and entry["classification"]=="stale_candidate" and run_id is not None:
                    closed_source_prs=bool(source_prs) and all(item.get("state")=="closed" for item in source_prs)
                    allow_delete=event=="pull_request" and closed_source_prs and branch_exists is False
                    entry["cancellation"]=cancel_verified_stale_queued_run(
                        token,owner,name,run,now,allow_delete=allow_delete)
                    if entry["cancellation"]=="cancelled_verified":
                        entry["classification"]="stale_cancelled"
                    elif entry["cancellation"]=="deleted_verified":
                        entry["classification"]="stale_deleted"
                    elif entry["cancellation"] in {"conflict_revalidated_manual_review","delete_conflict_manual_review"}:
                        entry["classification"]="manual_review_required"
            inventory.append(entry)
        ages=[age for age,_ in observed if age is not None]
        oldest=max(ages) if ages else None
        oldest_run=next((run.get("id") for age,run in observed if age==oldest),None) if oldest is not None else None
        sample_limited=(not pagination_complete or not total_consistent or duplicate_run_ids
            or type(total) is not int or total!=len(runs))
        return {"available":True,"observed_runs":len(runs),"total_count":total if type(total) is int else None,
            "sample_limited":sample_limited,"pagination_complete":pagination_complete,
            "pages_observed":pages_observed,"total_count_consistent":total_consistent,
            "duplicate_run_ids":duplicate_run_ids,"cleanup_deferred":bool(cancel_stale and sample_limited),
            "oldest_queued_age_seconds":oldest,"oldest_queued_run_id":oldest_run,"inventory":inventory,
            "cancelled_run_ids":[item["run_id"] for item in inventory if item.get("cancellation")=="cancelled_verified"],
            "deleted_run_ids":[item["run_id"] for item in inventory if item.get("cancellation")=="deleted_verified"],
            "inventory_limit":MAX_REPOSITORY_RUN_INVENTORY,"source_lookup_limit":MAX_STALE_RUN_SOURCE_LOOKUPS,
            "credential_kind":"workflow_job_token"}
    except QueueAPIError as exc:
        rate_limited=is_rate_limit_response(exc.status,exc.headers,exc.message)
        accepted=exc.headers.get("x-accepted-github-permissions","")
        return {"available":False,"http_status":exc.status,
            "error_code":"RATE_LIMITED" if rate_limited else "APP_PERMISSION_DENIED" if exc.status==403 and "Resource not accessible by integration" in exc.message else "HTTP_ERROR",
            "credential_kind":"workflow_job_token",
            "accepted_permissions":accepted[:200],
            "rate_limit_resource":exc.headers.get("x-ratelimit-resource","")[:40],
            "retry_after":exc.headers.get("retry-after","")[:40],
            "error":"repository queued-run inventory unavailable"}
    except Exception as exc:
        return {"available":False,"error_type":type(exc).__name__,"error":"repository queued-run inventory unavailable"}

def repository_queued_run_report(state:dict[str,Any])->list[str]:
    if state.get("not_requested"):
        return ["", "## Repository queued workflow runs", "",
            "Not sampled on the active-queue hot path; dedicated inventory/recovery scans retain this diagnostic."]
    if not state.get("available"):
        return ["", "## Repository queued workflow runs", "",
            f"Repository-wide queued-run inventory unavailable ({state.get('error','unknown error')})."]
    inventory=state.get("inventory") if isinstance(state.get("inventory"),list) else []
    lines=["", "## Repository queued workflow runs",
        f"Observed {state.get('observed_runs',0)}/{state.get('total_count') if state.get('total_count') is not None else 'unknown'} queued runs; oldest age={state.get('oldest_queued_age_seconds')}s (run #{state.get('oldest_queued_run_id')}).",
        "| Run | Workflow | Event | Branch | Age (s) | Classification | Sources | Cancel requests |",
        "|---:|---|---|---|---:|---|---|---|"]
    if not inventory:
        lines.append("| — | — | — | — | — | No queued runs observed | — | — |")
        return lines
    for item in inventory:
        sources=[f"#{x.get('number')} {x.get('state')}" for x in item.get("source_issues",[])+item.get("source_prs",[])]
        cancels=[f"#{x.get('number')} {x.get('state')}" for x in item.get("cancel_requests",[])]
        lines.append(f"| {item.get('run_id')} | {item.get('workflow','')} | {item.get('event','')} | {item.get('branch','')} | {item.get('age_seconds')} | {item.get('classification','')} | {', '.join(sources) or '—'} | {', '.join(cancels) or '—'} |")
    return lines

def queue_workflow_state(token:str,owner:str,name:str,now:int,*,include_inventory:bool=True)->dict[str,Any]:
    """Return bounded diagnostic run observations; never use them to authorize Apply.

    The active-queue hot path may omit these report-only reads. Dedicated inventory
    and recovery scans retain the full observations.
    """
    if not include_inventory:
        not_requested={"available":False,"not_requested":True,
            "error":"deferred to dedicated inventory/recovery scan"}
        return {"queue":dict(not_requested),"recovery":dict(not_requested),
            "repository_queued_runs":dict(not_requested)}
    def observe(workflow_file:str)->dict[str,Any]:
        try:
            payload,_=api(token,"GET",f"/repos/{owner}/{name}/actions/workflows/{workflow_file}/runs?per_page=20")
            runs=payload.get("workflow_runs") if isinstance(payload,dict) else None
            total=payload.get("total_count") if isinstance(payload,dict) else None
            if not isinstance(runs,list) or any(not isinstance(run,dict) for run in runs):
                raise ValueError("workflow-run inventory is malformed")
            counts={status:sum(run.get("status")==status for run in runs)
                for status in ("queued","in_progress","waiting","pending","requested")}
            return {"available":True,"observed_runs":len(runs),
                "total_count":total if type(total) is int else None,
                "sample_limited":type(total) is int and total>len(runs),
                "statuses":counts,"observation_limit":20}
        except QueueAPIError as exc:
            return {"available":False,"http_status":exc.status,"error":"workflow-run inventory unavailable"}
        except Exception as exc:
            return {"available":False,"error_type":type(exc).__name__,"error":"workflow-run inventory unavailable"}
    return {"queue":observe("gateway-inbox-queue.yml"),
        "recovery":observe("gateway-inbox-recovery.yml"),
        "repository_queued_runs":repository_queued_run_inventory(token,owner,name,now)}

def workflow_run_pages(token:str,path:str,repository:str,repository_id:str,
        expected_issue_numbers:set[int]|None=None)->tuple[list[dict[str,Any]],bool]:
    """Read a bounded Preview-run window; report incomplete history without failing the scan."""
    if expected_issue_numbers is not None and not expected_issue_numbers:
        return [],True
    result=[]; next_path=path
    for _ in range(MAX_WORKFLOW_RUN_PAGES):
        page,headers=api(token,"GET",next_path)
        runs=page.get("workflow_runs") if isinstance(page,dict) else None
        if not isinstance(runs,list):
            raise ValueError("workflow-run inventory response is malformed")
        result.extend(item for item in runs if isinstance(item,dict))
        if len(result)>MAX_ISSUES:
            raise ValueError("workflow-run inventory exceeded its safety limit")
        if expected_issue_numbers is not None and all(
            correlated_preview_run(number,result,repository) is not None
            for number in expected_issue_numbers
        ):
            return result,True
        next_path=next_page_path(headers.get("link",""),repository,repository_id)
        if not next_path: return result,True
    return result,False


def graphql_comment_batch(token:str,owner:str,name:str,issues:list[dict[str,Any]])->dict[int,tuple[list[dict[str,Any]],bool]]:
    """Read bounded recent comment windows for several exact Issues in one fixed GraphQL query."""
    if not issues or len(issues)>MAX_GRAPHQL_COMMENT_BATCH_ISSUES or any(type(item.get("number")) is not int or item["number"]<=0 for item in issues):
        raise ValueError("GraphQL comment batch is outside its bounded Issue contract")
    variables={"owner":owner,"name":name}
    selections=[]
    for index,item in enumerate(issues):
        variable=f"n{index}"
        variables[variable]=item["number"]
        selections.append(
            f"issue_{index}: issue(number: $" + variable + f") {{ comments(last: {MAX_GRAPHQL_COMMENT_WINDOW}) {{ "
            "nodes { databaseId body createdAt url author { login } } "
            "pageInfo { hasPreviousPage } } }"
        )
    declarations=", ".join("$n" + str(index) + ": Int!" for index in range(len(issues)))
    query=(f"query($owner: String!, $name: String!, {declarations}) {{ "
           "repository(owner: $owner, name: $name) { " + " ".join(selections) +
           " } rateLimit { cost remaining } }")
    payload=json.dumps({"query":query,"variables":variables},separators=(",",":")).encode()
    METRICS["api_calls"]+=1
    METRICS["api_reads"]+=1
    METRICS["graphql_comment_batches"]+=1
    request=urllib.request.Request(
        API+"/graphql",data=payload,method="POST",
        headers={"Accept":"application/vnd.github+json","Authorization":"Bearer "+token,
            "Content-Type":"application/json","User-Agent":"github-agent-gateway-queue"})
    with mutation_evidence_scope(MUTATION_EVIDENCE,client_family="queue_worker"):
        try:
            with urllib.request.urlopen(request,timeout=20) as response:
                raw=response.read(1_000_001)
                if len(raw)>1_000_000: raise ValueError("GraphQL comment response exceeded safety limit")
                record_readback("POST","graphql",status=response.status,response=raw)
                document=json.loads(raw.decode())
        except urllib.error.HTTPError as exc:
            detail=exc.read(2048).decode("utf-8","replace")
            METRICS["api_errors"]+=1
            METRICS["http_error_responses"]+=1
            record_rate_limit_metrics(exc.code,exc.headers,detail)
            METRICS["graphql_comment_errors"]+=1
            raise
        except urllib.error.URLError:
            METRICS["api_errors"]+=1
            METRICS["transport_errors"]+=1
            METRICS["graphql_comment_errors"]+=1
            raise
        except (ValueError,json.JSONDecodeError):
            METRICS["graphql_comment_errors"]+=1
            raise
    if not isinstance(document,dict) or document.get("errors"):
        METRICS["graphql_comment_errors"]+=1
        raise ValueError("GraphQL comment batch was incomplete")
    data=document.get("data")
    repository=data.get("repository") if isinstance(data,dict) else None
    if not isinstance(repository,dict):
        METRICS["graphql_comment_errors"]+=1
        raise ValueError("GraphQL comment batch did not return the exact repository")
    rate_limit=data.get("rateLimit") or {}
    if isinstance(rate_limit,dict):
        if type(rate_limit.get("cost")) is int: METRICS["graphql_comment_cost"]+=rate_limit["cost"]
        if type(rate_limit.get("remaining")) is int: METRICS["graphql_comment_remaining"]=rate_limit["remaining"]
    result={}
    for index,item in enumerate(issues):
        connection=(repository.get(f"issue_{index}") or {}).get("comments")
        if not isinstance(connection,dict) or type((connection.get("pageInfo") or {}).get("hasPreviousPage")) is not bool:
            METRICS["graphql_comment_errors"]+=1
            raise ValueError("GraphQL comment connection is incomplete")
        nodes=connection.get("nodes")
        if not isinstance(nodes,list) or len(nodes)>MAX_GRAPHQL_COMMENT_WINDOW:
            METRICS["graphql_comment_errors"]+=1
            raise ValueError("GraphQL comment window is malformed")
        comments=[]
        for node in nodes:
            if not isinstance(node,dict) or type(node.get("databaseId")) is not int or not isinstance(node.get("body"),str):
                METRICS["graphql_comment_errors"]+=1
                raise ValueError("GraphQL comment identity or body is incomplete")
            author=node.get("author")
            login=author.get("login") if isinstance(author,dict) else None
            # GraphQL Actor.login omits the REST API's [bot] suffix for GitHub Actions.
            if login=="github-actions": login="github-actions[bot]"
            elif login=="mojtaba-repository-automation": login="mojtaba-repository-automation[bot]"
            comments.append({"id":node["databaseId"],"body":node["body"],
                "created_at":node.get("createdAt",""),"html_url":node.get("url",""),
                "user":{"login":login} if isinstance(login,str) else None})
        result[item["number"]]=(comments,connection["pageInfo"]["hasPreviousPage"])
    return result

def load_issue_comments(token:str,owner:str,name:str,repository:str,repository_id:str,
        issues:list[dict[str,Any]])->dict[int,list[dict[str,Any]]]:
    """Batch recent comments; fall back to complete REST pagination whenever history is older."""
    result={}
    for offset in range(0,len(issues),MAX_GRAPHQL_COMMENT_BATCH_ISSUES):
        batch=issues[offset:offset+MAX_GRAPHQL_COMMENT_BATCH_ISSUES]
        try:
            windows=graphql_comment_batch(token,owner,name,batch)
        except Exception:
            windows={}
        for issue in batch:
            number=issue["number"]
            group=comment_scan_group(issue)
            started=time.monotonic()
            window=windows.get(number)
            if window is not None:
                comments,has_previous_page=window
                marker_present=any(
                    (comment.get("user") or {}).get("login")=="github-actions[bot]"
                    and str(comment.get("body") or "").startswith(MARKER)
                    for comment in comments
                )
                # A marker in the newest window is the latest marker; a complete window
                # with no marker proves there is no older marker to find.
                if marker_present or not has_previous_page:
                    result[number]=comments
                    continue
                METRICS["graphql_comment_marker_fallback_issues"]+=1
            METRICS["graphql_comment_fallback_issues"]+=1
            before=METRICS["comments_pages"]
            result[number]=pages(token,f"/repos/{owner}/{name}/issues/{number}/comments?per_page=100",repository,repository_id)
            METRICS[f"{group}_comments_pages"]+=METRICS["comments_pages"]-before
            METRICS[f"{group}_comments_elapsed_ms"]+=int((time.monotonic()-started)*1000)
    return result

def is_gateway_request_issue(issue:dict[str,Any])->bool:
    body=issue.get("body")
    return "pull_request" not in issue and isinstance(body,str) and body.startswith("gateway-request:v1")

def comment_scan_group(issue:dict[str,Any])->str:
    labels={item.get("name") for item in (issue.get("labels") or []) if isinstance(item,dict)}
    if "gateway-request" in labels: return "active_queue"
    if has_reconciliation_label(labels): return "manual_review"
    return "other"

def should_load_issue_comments(
    issue:dict[str,Any],scan_mode:str,targeted_issue_number:int|None=None
)->bool:
    """Load only the exact closed finalized receipt when manual-review targeting requests it."""
    labels={item.get("name") for item in (issue.get("labels") or []) if isinstance(item,dict)}
    if scan_mode=="active_queue":
        return "gateway-request" in labels
    if scan_mode=="orphan_reconcile":
        return bool({"gateway-request",MANUAL_REVIEW_LABEL,LEGACY_MANUAL_REVIEW_LABEL,LEGACY_AWAITING_MERGE_LABEL}&labels)
    if scan_mode=="manual_review":
        targeted_closed_receipt=(
            type(targeted_issue_number) is int
            and issue.get("number")==targeted_issue_number
            and issue.get("state")=="closed"
            and FINALIZED_UNCONFIRMED_LABEL in labels
        )
        return targeted_closed_receipt or (
            issue.get("state")=="open"
            and has_reconciliation_label(labels)
            and "gateway-request" not in labels
        )
    return True

def should_run_manual_review_diagnosis(scan_mode:str,status:str)->bool:
    """Targeted reconciliation is a read-only manual-review scan for one exact Issue."""
    return scan_mode in {"manual_review","targeted_reconcile"} and status=="manual_review"


def targeted_reconciliation_issue(token:str,owner:str,name:str,issue_number:str)->dict[str,Any]|None:
    if not isinstance(issue_number,str) or not issue_number.isdigit() or int(issue_number)<=0:
        raise ValueError("targeted reconciliation issue number is invalid")
    candidate,_headers=api(token,"GET",f"/repos/{owner}/{name}/issues/{int(issue_number)}")
    if not isinstance(candidate,dict) or not is_gateway_request_issue(candidate):
        return None
    labels={item.get("name") for item in (candidate.get("labels") or []) if isinstance(item,dict)}
    if not ({"gateway-request"} & labels or has_reconciliation_label(labels) or "gateway-result-unconfirmed" in labels):
        return None
    return candidate

def is_serialized_inbox_self_dispatch(request:Any,repository:str)->bool:
    """Identify dispatches to workflows sharing the inbox reconciliation concurrency group."""
    if getattr(request,"operation",None)!="workflow.dispatch": return False
    if str(getattr(request,"repository","")).casefold()!=repository.casefold(): return False
    params=getattr(request,"params",{})
    if not isinstance(params,dict): return False
    workflow=str(params.get("workflow","")).rsplit("/",1)[-1]
    return workflow in {"gateway-inbox-queue.yml","gateway-inbox-manual-review.yml"} and params.get("ref")=="main"

def should_archive_closed_manual_review(issue:dict[str,Any],status:str,labels:set[str],scan_mode:str)->bool:
    """A closed, already-manual-review Issue is not active work; retain its marker but retire its index label."""
    return (
        scan_mode=="all"
        and issue.get("state")=="closed"
        and status=="manual_review"
        and has_reconciliation_label(labels)
        and "gateway-request" not in labels
    )

def parse_marker(body:str)->dict[str,Any]|None:
    if not isinstance(body,str) or not body.startswith(MARKER): return None
    try: value=json.loads(body[len(MARKER):].strip())
    except (ValueError,TypeError): return None
    return value if isinstance(value,dict) else None
def render(record:dict[str,Any])->str: return MARKER+"\n"+json.dumps(record,ensure_ascii=False,sort_keys=True,indent=2)
IMMUTABLE_QUEUE_FIELDS=("request_id","request_digest","actor_id","repository","gateway_sha","preview_run","idempotency_key","operation")


def request_identity_mismatch_fields(request: Any, digest: str, record: dict[str, Any]) -> list[str]:
    """Name only the immutable admission fields that differ from the current source Issue."""
    observed = {
        "request_id": getattr(request, "request_id", None),
        "request_digest": digest,
        "repository": getattr(request, "repository", None),
    }
    return [
        field for field, value in observed.items()
        if str(value or "") != str(record.get(field) or "")
    ]


def merge_queue_marker_history(markers:list[tuple[dict[str,Any],dict[str,Any]]])->dict[str,Any]:
    """Restore omitted immutable admission fields while retaining latest retry state."""
    if not markers:
        raise ValueError("queue marker history is empty")
    merged=dict(markers[-1][1])
    observed:dict[str,Any]={}
    for _comment,record in markers:
        for field in IMMUTABLE_QUEUE_FIELDS:
            value=record.get(field)
            if value in (None,""):
                continue
            if field in observed and observed[field]!=value:
                raise ValueError(f"queue marker history conflicts on immutable field {field}")
            observed[field]=value
    for field,value in observed.items():
        if merged.get(field) in (None,""):
            merged[field]=value
    return merged


class RetryAdmissionNotAuthorized(ValueError):
    """An existing queue/terminal state forbids retry; preserve the original Issue lifecycle."""


def restore_retry_admission_record(markers:list[tuple[dict[str,Any],dict[str,Any]]],
        expected_identity:dict[str,str],retry_preview_run:str,retry_gateway_sha:str,
        retry_at:str,inbox_records:list[dict[str,Any]],repository:str,
        server_url:str="https://github.com")->dict[str,Any]:
    """Restore a prior admission, or start fresh when retry follows pre-admission rejection."""
    request_id=str(expected_identity.get("request_id") or "")
    for diagnosis in inbox_records:
        if str(diagnosis.get("request_id") or "")!=request_id:
            continue
        if diagnosis.get("status") in {"MANUAL_REVIEW_REQUIRED","RESOLVED"} or diagnosis.get("retry_authorized") is False:
            raise RetryAdmissionNotAuthorized("request is quarantined or terminal; explicit retry is not authorized")
    if not markers:
        for field in ("request_id","request_digest","actor_id","repository","operation"):
            if not str(expected_identity.get(field) or ""):
                raise ValueError(f"retry request identity is missing {field}")
        if not parse_actions_run_id(retry_preview_run,repository,server_url):
            raise ValueError("retry preview run is missing or invalid")
        if not re.fullmatch(r"[0-9a-f]{40}",retry_gateway_sha):
            raise ValueError("retry execution Gateway SHA is invalid")
        if not isinstance(retry_at,str) or not retry_at:
            raise ValueError("retry timestamp is missing")
        return {
            **expected_identity,
            "status":"queued",
            "dispatch_authorized":True,
            "attempt":0,
            "queue_reason":"initial_admission",
            "retry_at":retry_at,
            "gateway_sha":retry_gateway_sha,
            "preview_run":retry_preview_run,
        }
    try:
        merged=merge_queue_marker_history(markers)
        for field in ("request_id","request_digest","actor_id","repository","idempotency_key","operation"):
            expected=expected_identity.get(field,"")
            if str(merged.get(field) or "")!=str(expected):
                raise ValueError(f"retry request identity conflicts on {field}")
        if merged.get("status")!="queued":
            raise ValueError("only a queued request may be explicitly retried")
        if merged.get("queue_run_id") or merged.get("lease_until"):
            raise ValueError("request still has a queue dispatch lease; explicit retry is not authorized")
        admitted_gateway_revision(merged)
        if not parse_actions_run_id(str(merged.get("preview_run") or ""),repository,server_url):
            raise ValueError("original admission preview run is missing")
        if not parse_actions_run_id(retry_preview_run,repository,server_url):
            raise ValueError("retry preview run is missing or invalid")
        if not re.fullmatch(r"[0-9a-f]{40}",retry_gateway_sha):
            raise ValueError("retry execution Gateway SHA is invalid")
        if not isinstance(retry_at,str) or not retry_at:
            raise ValueError("retry timestamp is missing")
    except RetryAdmissionNotAuthorized:
        raise
    except ValueError as exc:
        raise RetryAdmissionNotAuthorized("existing queue admission cannot be safely retried") from exc
    updated=dict(merged)
    updated.update(status="queued",dispatch_authorized=True,retry_at=retry_at,
        retry_preview_run=retry_preview_run,retry_preview_gateway_sha=retry_gateway_sha)
    updated.setdefault("queue_reason","initial_admission")
    return updated

def epoch(value:str)->int:
    parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
    if parsed.tzinfo is None: parsed=parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())

def admission_candidate_record(request:Any,record:dict[str,Any],issue:dict[str,Any],
        now_epoch:int,*,active:bool=False)->dict[str,Any]|None:
    """Return a privacy-safe shadow candidate derived from a validated Gateway request."""
    request_id=request.request_id
    repository=request.repository
    operation=request.operation
    if not isinstance(request_id,str) or not request_id or not isinstance(repository,str) or not repository:
        return None
    if not isinstance(operation,str) or not operation:
        return None
    started=record.get("queued_at") or record.get("admitted_at") or issue.get("created_at")
    try:
        admitted_at=epoch(str(started))
        retry_at=record.get("retry_at")
        due_at=0 if active else epoch(str(retry_at)) if isinstance(retry_at,str) else now_epoch
    except (ValueError,OverflowError):
        return None
    permissions=request.permissions
    if not isinstance(permissions,dict):
        return None
    mutates_target=any(access=="write" for access in permissions.values())
    params=request.params if isinstance(request.params,dict) else {}
    if operation=="bootstrap.adoption" and params.get("operation")=="repository_admin_audit":
        mutates_target=False
    is_bootstrap=operation in {"bootstrap.adoption","bootstrap.self_adoption"}
    return {
        "request_id":hashlib.sha256(request_id.encode("utf-8")).hexdigest(),
        "operation":operation,
        "operation_variant":operation_variant_for_request(
            operation,params,graphql_mutation=request.spec.graphql_mutation is True,
        ),
        "target_id":"sha256:"+hashlib.sha256(repository.casefold().encode("utf-8")).hexdigest(),
        "admitted_at_epoch":admitted_at,
        "due_at_epoch":due_at,
        "mutates_target":mutates_target,
        "graphql_mutation":request.spec.graphql_mutation is True,
        "is_apply":request.spec.high_risk is True if is_bootstrap else False,
    }

def parse_result(body:str)->dict[str,Any]|None:
    """Parse the stable result header and bounded structured payload used for identity verification."""
    if not isinstance(body,str) or not body.startswith("gateway-result:v1"):
        return None
    fields={}
    for key in ("Request","Request digest","Target repository","Preview workflow run","Status","Workflow run","Queue workflow run","Target workflow run","Error category","Executor outcome","Stage","Retryable"):
        match=re.search(r"(?m)^"+re.escape(key)+r":\s*(.*?)\s*$",body)
        if match: fields[key]=match.group(1)
    raw_status=fields.get("Status","")
    normalized_status="RESULT_UNCONFIRMED" if raw_status.strip().casefold()=="result_unconfirmed" else raw_status
    if not fields.get("Request") or not fields.get("Workflow run") or normalized_status not in {"ok","error","failed","dispatched","dispatched_unmatched","already_dispatched","partial","rejected","duplicate","RESULT_UNCONFIRMED"}:
        return None
    parsed={"request_id":fields["Request"],"status":normalized_status,"workflow_run":fields.get("Workflow run","")}
    if fields.get("Request digest"):
        parsed["request_digest"]=fields["Request digest"]
    if fields.get("Target repository"):
        parsed["target_repository"]=fields["Target repository"]
    if fields.get("Preview workflow run"):
        parsed["preview_workflow_run"]=fields["Preview workflow run"]
    if fields.get("Queue workflow run"):
        parsed["queue_workflow_run"]=fields["Queue workflow run"]
    if fields.get("Target workflow run"):
        parsed["target_workflow_run"]=fields["Target workflow run"]
    if fields.get("Error category"):
        parsed["error_category"]=fields["Error category"]
    if fields.get("Executor outcome"):
        parsed["executor_outcome"]=fields["Executor outcome"]
    if fields.get("Stage"):
        parsed["stage"]=fields["Stage"]
    if fields.get("Retryable"):
        parsed["retryable"]=fields["Retryable"].strip().lower()=="true"
    payload = extract_result_json(body)
    if not isinstance(payload, dict):
        payload = {}
    mutation_match = re.search(r"(?m)^Mutation evidence:\s*(\[.*\])\s*$", body)
    if mutation_match:
        try:
            mutation_evidence = json.loads(mutation_match.group(1))
        except (TypeError, ValueError):
            mutation_evidence = None
        if (
            isinstance(mutation_evidence, list)
            and all(isinstance(item, dict) for item in mutation_evidence)
        ):
            payload.setdefault("mutation_evidence", mutation_evidence)
    if payload:
        parsed["payload"] = payload
    return parsed

def parse_actions_run_id(url:str,repository:str,server_url:str="https://github.com")->str|None:
    if not isinstance(url,str): return None
    parsed=urllib.parse.urlparse(url)
    expected=urllib.parse.urlparse(server_url)
    owner,name=repository.split("/",1)
    match=re.fullmatch(r"/"+re.escape(owner)+r"/"+re.escape(name)+r"/actions/runs/(\d+)",parsed.path)
    if parsed.scheme!="https" or parsed.netloc.lower()!=expected.netloc.lower() or parsed.username or parsed.password or not match:
        return None
    return match.group(1)

def matching_results(comments:list[dict[str,Any]],request_id:str)->list[tuple[dict[str,Any],dict[str,str]]]:
    matches=[]
    for comment in comments:
        author=(comment.get("user") or {}).get("login")
        if author not in TRUSTED_RESULT_AUTHORS: continue
        parsed=parse_result(comment.get("body") or "")
        if parsed and parsed["request_id"]==request_id:
            matches.append((comment,parsed))
    return matches

def correlated_preview_run(issue_number:int,runs:list[dict[str,Any]],repository:str)->dict[str,Any]|None:
    """Find one exact preview run using the issue-number run-name contract."""
    expected_path=".github/workflows/gateway-inbox-preview.yml"
    matches=[]
    for run in runs:
        if not isinstance(run,dict) or run.get("event")!="issues":
            continue
        if str(((run.get("repository") or {}).get("full_name")) or "").casefold()!=repository.casefold():
            continue
        if str(run.get("path") or "").split("@",1)[0]!=expected_path:
            continue
        name=str(run.get("display_title") or run.get("name") or "")
        if re.search(r"(?:^|[\s/])issue-"+str(issue_number)+r"(?:$|[\s/])",name,re.IGNORECASE):
            matches.append(run)
    return matches[0] if len(matches)==1 else None


def orphan_inbox_diagnosis(issue:dict[str,Any],comments:list[dict[str,Any]],
        runs:list[dict[str,Any]],repository:str,now_epoch:int,grace_minutes:int=10,
        inventory_complete:bool=True)->dict[str,Any]|None:
    """Diagnose old, open requests with no admission evidence; never authorize replay."""
    if issue.get("state")!="open" or not is_gateway_request_issue(issue):
        return None
    labels={item.get("name") for item in (issue.get("labels") or []) if isinstance(item,dict)}
    if "gateway-request" not in labels:
        return None
    for comment in comments:
        if (comment.get("user") or {}).get("login") not in TRUSTED_RESULT_AUTHORS:
            continue
        body=str(comment.get("body") or "")
        if body.startswith((MARKER,"gateway-preview:v1","gateway-result:v1",INBOX_MARKER)):
            return None
    try:
        age=now_epoch-epoch(str(issue.get("created_at") or ""))
    except (ValueError,TypeError,OverflowError):
        return None
    if age < grace_minutes*60:
        return None
    run=correlated_preview_run(int(issue["number"]),runs,repository)
    if run is None:
        if not inventory_complete:
            return {
                "status":"PREVIEW_RUN_INVENTORY_INCOMPLETE",
                "reason":"The bounded Preview workflow-run inventory ended before this Issue could be uniquely correlated. Historical run identity remains unknown; manual review is required and automatic replay is withheld.",
                "workflow_run":"",
                "retry_authorized":False,
            }
        return {
            "status":"INBOX_UNOBSERVED",
            "reason":"No Preview, queue-admission, or terminal-result marker exists after the grace period, and no unique correlated Preview run was found. Historical run identity may be unavailable; automatic replay is withheld.",
            "workflow_run":"",
            "retry_authorized":False,
        }
    run_status=run.get("status")
    if run_status in {"queued","in_progress","waiting","requested","pending"}:
        return None
    run_url=run.get("html_url") if isinstance(run.get("html_url"),str) else ""
    return {
        "status":"PREVIEW_RESULT_MISSING",
        "reason":"The exact correlated Preview workflow run is terminal, but no Preview or queue-admission marker was published. Automatic replay is withheld.",
        "workflow_run":run_url,
        "retry_authorized":False,
    }


def render_inbox_diagnosis(issue_number:int,request_id:str,diagnosis:dict[str,Any],observed_at:str)->str:
    record={
        "schema_version":1,
        "issue_number":issue_number,
        "request_id":request_id,
        "status":diagnosis["status"],
        "failure_code":diagnosis.get("failure_code",""),
        "reason":diagnosis["reason"],
        "workflow_run":diagnosis.get("workflow_run",""),
        "retry_authorized":False,
        "observed_at":observed_at,
    }
    for field in ("resolution","terminal_status","terminal_result_comment_id",
            "verified_preview_run_id","source_marker_comment_ids","reason_code",
            "required_evidence","evidence","close_reason","request_digest","repository","operation"):
        if field in diagnosis:
            record[field]=diagnosis[field]
    return INBOX_MARKER+"\n"+json.dumps(record,ensure_ascii=False,sort_keys=True,indent=2)


def quarantine_request(token:str,owner:str,name:str,repository:str,repository_id:str,
        issue:dict[str,Any],comment:dict[str,Any]|None,record:dict[str,Any],comments:list[dict[str,Any]],
        code:str,reason:str,items:list[dict[str,Any]])->None:
    """Remove an invalid record from active admission and retain a deduplicated manual-review audit."""
    request_id=str(record.get("request_id") or f"issue-{issue['number']}")
    record["status"]="manual_review"
    record["reason"]=" ".join(reason.split())[:500]
    record["failure_code"]=code
    mismatch_fields=["request_identity"] if code in {"REQUEST_IDENTITY_MISMATCH","SOURCE_IDENTITY_MISMATCH"} else None
    if code=="QUEUE_MARKER_HISTORY_CONFLICT":
        record["reconciliation_reason_code"]=ReasonCode.CONFLICTING_TERMINAL_RESULTS.value
    else:
        record["reconciliation_reason_code"]=classify_reconciliation_reason(record,None,mismatch_fields)
    record["reconciliation_required_evidence"]=list(REASON_REQUIRED_EVIDENCE.get(
        record["reconciliation_reason_code"],REASON_REQUIRED_EVIDENCE[ReasonCode.UNKNOWN_MUTATION_OUTCOME.value]))
    if comment and isinstance(comment.get("id"),int):
        api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
    index_manual_review(token,owner,name,repository,repository_id,issue,record,items,comments=comments)
    notice=build_reconciliation_notice(
        int(issue["number"]),record,owner,str(record.get("reconciliation_due_at") or ""),diagnosis=None)
    already_recorded=False
    for existing in comments:
        body=str(existing.get("body") or "")
        if (existing.get("user") or {}).get("login") not in TRUSTED_RESULT_AUTHORS:
            continue
        if body.startswith(INBOX_MARKER):
            try:
                payload=json.loads(body[len(INBOX_MARKER):].strip())
            except (ValueError,TypeError):
                continue
            if (
                isinstance(payload,dict)
                and payload.get("failure_code")==code
                and payload.get("request_id")==request_id
            ):
                already_recorded=True
                break
    if not already_recorded:
        observed_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z")
        diagnosis={"status":"MANUAL_REVIEW_REQUIRED","failure_code":code,"reason":record["reason"],
            "workflow_run":"","retry_authorized":False,"reason_code":record["reconciliation_reason_code"],
            "required_evidence":record["reconciliation_required_evidence"],
            "evidence":notice["evidence"],"request_digest":record.get("request_digest",""),
            "repository":record.get("repository",""),"operation":record.get("operation","")}
        api(token,"POST",f"/repos/{owner}/{name}/issues/{issue['number']}/comments",
            {"body":render_inbox_diagnosis(issue["number"],request_id,diagnosis,observed_at)})


def finalize_duplicate_request(token:str,owner:str,name:str,repository:str,issue:dict[str,Any],
        comment:dict[str,Any],record:dict[str,Any],duplicate_issue_number:int)->None:
    """Publish an auditable terminal duplicate result, close it as not planned, and clear the active label."""
    run_id=os.environ.get("GITHUB_RUN_ID","")
    if not run_id.isdigit():
        raise ValueError("current Gateway queue run ID is unavailable; duplicate disposition cannot be finalized")
    run_url=os.environ.get("GITHUB_SERVER_URL","https://github.com")+"/"+repository+"/actions/runs/"+run_id
    request_id=str(record.get("request_id") or "")
    record.update(status="failed",terminal_status="duplicate",
        reason=f"duplicate of earlier active request Issue #{duplicate_issue_number}",
        terminal_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z"))
    body=("gateway-result:v1\n\n"+f"Request: {request_id}\n"
        f"Request digest: {record.get('request_digest','')}\n"
        f"Target repository: {record.get('repository','')}\n"
        f"Preview workflow run: {record.get('preview_run','')}\n"
        "Status: duplicate\n"
        f"Workflow run: {run_url}\n"
        f"Queue workflow run: {run_url}\n"
        f"Disposition: duplicate of Issue #{duplicate_issue_number}\n"
        "No target workflow was dispatched for this duplicate request.")
    result,_=api(token,"POST",f"/repos/{owner}/{name}/issues/{issue['number']}/comments",{"body":body})
    record["terminal_result_comment_id"]=str(result.get("id","")) if isinstance(result,dict) else ""
    record["terminal_result_run"]=run_url
    api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
    close_terminal_issue(token,owner,name,issue["number"],"duplicate",issue_labels=issue.get("labels",[]))


def terminal_record(record:dict[str,Any],comments:list[dict[str,Any]])->dict[str,Any]|None:
    """Return a terminal queue record only when this Issue has a matching result."""
    matches=matching_results(comments,str(record.get("request_id","")))
    if not matches: return None
    statuses={parsed["status"] for _,parsed in matches}
    updated=dict(record)
    if len(statuses)>1:
        updated.update(status="manual_review",reason="conflicting terminal result comments exist for this request",
            reconciliation_reason_code=ReasonCode.CONFLICTING_TERMINAL_RESULTS.value)
        return updated
    comment,result=matches[-1]
    result_status=result["status"]
    unconfirmed_duplicate_dispatch = (
        result_status == "RESULT_UNCONFIRMED"
        and record.get("operation") == "workflow.dispatch"
        and result.get("error_category") == "DUPLICATE_IDEMPOTENCY_KEY"
        and result.get("executor_outcome") == "skipped"
        and result.get("stage") == "atomic_claim"
        and result.get("retryable") is False
        and not result.get("target_workflow_run")
        and not isinstance(result.get("payload"), dict)
    )
    if result_status == "RESULT_UNCONFIRMED" and not unconfirmed_duplicate_dispatch:
        payload=result.get("payload")
        updated.update(status="manual_review",reason="unconfirmed result has no proven terminal pre-dispatch disposition",
            terminal_status=result_status,
            terminal_result_payload=payload if isinstance(payload,dict) else {})
        updated.update(terminal_result_comment_id=str(comment.get("id","")),
            terminal_result_url=comment.get("html_url") or comment.get("url") or "",
            terminal_result_run=result.get("workflow_run",""),terminal_at=comment.get("created_at",""))
        reason_code=classify_reconciliation_reason(updated,result)
        updated["reconciliation_reason_code"]=reason_code
        updated["reconciliation_required_evidence"]=list(REASON_REQUIRED_EVIDENCE.get(reason_code,()))
        updated.pop("lease_until",None)
        updated.pop("lease_minutes",None)
        updated.pop("dispatch_authorized",None)
        return updated
    if unconfirmed_duplicate_dispatch:
        queue_status = "failed"
        terminal_payload = {
            "operation": "workflow.dispatch",
            "error_category": "DUPLICATE_IDEMPOTENCY_KEY",
            "executor_outcome": "skipped",
            "stage": "atomic_claim",
            "retryable": False,
        }
    else:
        queue_status={"ok":"completed","error":"failed","failed":"failed",
            "dispatched":"completed","dispatched_unmatched":"manual_review","already_dispatched":"manual_review","partial":"manual_review",
            "rejected":"failed","duplicate":"failed"}[result_status]
        terminal_payload = result.get("payload")
        if isinstance(terminal_payload, dict):
            terminal_payload = dict(terminal_payload)
        elif any(field in result for field in ("error_category", "executor_outcome", "stage", "retryable")):
            terminal_payload = {}
        if isinstance(terminal_payload, dict):
            for field in ("error_category", "executor_outcome", "stage", "retryable"):
                if field in result:
                    terminal_payload.setdefault(field, result[field])
        if result_status=="error" and close_reason_for_result("error",terminal_payload) is None:
            queue_status="manual_review"
    updated.update(status=queue_status,terminal_status=result_status,
        terminal_result_comment_id=str(comment.get("id","")),
        terminal_result_url=comment.get("html_url") or comment.get("url") or "",
        terminal_result_run=result.get("workflow_run",""),
        terminal_at=comment.get("created_at",""))
    if isinstance(terminal_payload,dict):
        updated["terminal_result_payload"]=terminal_payload
    updated.pop("lease_until",None)
    updated.pop("lease_minutes",None)
    updated.pop("dispatch_authorized",None)
    if unconfirmed_duplicate_dispatch:
        updated["reason"] = "duplicate workflow dispatch idempotency key was rejected before target execution; original request remains authoritative"
    if result_status in {"partial","dispatched_unmatched","already_dispatched","rejected","duplicate"}:
        updated["reason"]={
            "partial":"Apply published a partial result; automatic replay is prohibited",
            "dispatched_unmatched":"target workflow dispatch was accepted but no unique exact run was correlated; manual review required",
            "already_dispatched":"a prior target dispatch exists but its exact run could not be correlated; manual review required",
            "rejected":"request was rejected before target execution; no automatic replay is authorized",
            "duplicate":"request duplicates an earlier request identity or idempotency key; no target execution was admitted",
        }[result_status]
    elif result_status=="error" and queue_status=="manual_review":
        updated["reason"]="Apply published an unclassified error result; bounded read-only reconciliation is required and automatic replay is prohibited"
    if queue_status=="manual_review":
        reason_code=classify_reconciliation_reason(updated,result)
        updated["reconciliation_reason_code"]=reason_code
        updated["reconciliation_required_evidence"]=list(REASON_REQUIRED_EVIDENCE.get(reason_code,()))
    return updated

def close_terminal_issue(token:str,owner:str,name:str,issue_number:int,terminal_status:object,terminal_result:object=None,issue_labels:object=())->bool:
    """Close a terminal Gateway result and remove only labels present on the observed Issue."""
    if type(issue_number) is not int or issue_number<=0:
        raise ValueError("terminal result Issue number is invalid")
    reason=close_reason_for_result(terminal_status,terminal_result)
    if reason is None:
        return False
    label_names=set()
    if isinstance(issue_labels,(list,tuple,set)):
        for item in issue_labels:
            if isinstance(item,str):
                label_names.add(item)
            elif isinstance(item,dict) and isinstance(item.get("name"),str):
                label_names.add(item["name"])
    api(token,"PATCH",f"/repos/{owner}/{name}/issues/{issue_number}",{"state":"closed","state_reason":reason,"assignees":[]})
    for label in ("gateway-request",MANUAL_REVIEW_LABEL,LEGACY_MANUAL_REVIEW_LABEL,LEGACY_AWAITING_MERGE_LABEL):
        if label not in label_names:
            continue
        try:
            api(token,"DELETE",f"/repos/{owner}/{name}/issues/{issue_number}/labels/{label}")
        except QueueAPIError as exc:
            if exc.status!=404: raise
            mark_handled_http_error(exc,404)
    return True

def lease_run_action(run:dict[str,Any]|None)->str:
    """Only an explicitly active queue run may extend an expired lease."""
    if isinstance(run,dict) and run.get("status") in {"queued","in_progress","waiting","requested","pending"}:
        return "extend"
    return "manual_review"

def is_exact_queue_run(run:dict[str,Any]|None,repository:str,run_id:str)->bool:
    if not isinstance(run,dict) or not isinstance(run_id,str) or not run_id.isdigit(): return False
    if run.get("id")!=int(run_id) or run.get("path") not in {".github/workflows/gateway-inbox-queue.yml",".github/workflows/gateway-inbox-queue.yml@refs/heads/main"}: return False
    run_repository=(run.get("repository") or {}).get("full_name")
    return isinstance(run_repository,str) and run_repository.casefold()==repository.casefold()

def inspect_queue_run(token:str,repository:str,run_id:str)->dict[str,Any]|None:
    if not isinstance(run_id,str) or not run_id.isdigit(): return None
    owner,name=repository.split("/",1)
    METRICS["actions_run_lookups"]+=1
    try: run,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
    except QueueAPIError: return None
    return run if is_exact_queue_run(run,repository,run_id) else None

def is_exact_apply_run(run:dict[str,Any]|None,repository:str,run_id:str,request_id:str,request_digest:str)->bool:
    if not isinstance(run,dict) or not isinstance(run_id,str) or not run_id.isdigit(): return False
    if run.get("id")!=int(run_id) or run.get("path") not in {".github/workflows/gateway-inbox-apply.yml",".github/workflows/gateway-inbox-apply.yml@refs/heads/main"}: return False
    run_repository=(run.get("repository") or {}).get("full_name")
    if not run_repository or run_repository.casefold()!=repository.casefold(): return False
    expected_title=f"Gateway Issue Inbox / {request_id} / {request_digest}"
    display_title=run.get("display_title")
    if display_title==expected_title:
        return True
    prefix=expected_title+" / "
    if not isinstance(display_title,str) or not display_title.startswith(prefix):
        return False
    # The protected workflow appends its correlation selector (normally "queue").
    # Accept only the documented scalar token shape, never an arbitrary title prefix.
    suffix=display_title[len(prefix):]
    return bool(re.fullmatch(r"(?:queue|[A-Za-z0-9][A-Za-z0-9._:-]{0,127})",suffix))

def inspect_apply_run(token:str,repository:str,run_id:str,request_id:str,request_digest:str)->dict[str,Any]|None:
    if not isinstance(run_id,str) or not run_id.isdigit(): return None
    owner,name=repository.split("/",1)
    METRICS["actions_run_lookups"]+=1
    try: run,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
    except QueueAPIError: return None
    return run if is_exact_apply_run(run,repository,run_id,request_id,request_digest) else None

def is_exact_legacy_recovery_apply_run(run:dict[str,Any]|None,repository:str,run_id:str,request_id:str)->bool:
    if not isinstance(run,dict) or not isinstance(run_id,str) or not run_id.isdigit(): return False
    if run.get("id")!=int(run_id) or run.get("event")!="workflow_dispatch": return False
    if run.get("path") not in {".github/workflows/gateway-inbox-apply.yml",".github/workflows/gateway-inbox-apply.yml@refs/heads/main"}: return False
    run_repository=(run.get("repository") or {}).get("full_name")
    return bool(run_repository and run_repository.casefold()==repository.casefold()
        and run.get("display_title")==f"Gateway Issue Inbox / {request_id}")

def is_exact_preview_run(run:dict[str,Any]|None,repository:str,run_id:str,
        issue_number:int,expected_gateway_sha:str)->bool:
    if not isinstance(run,dict) or not isinstance(run_id,str) or not run_id.isdigit(): return False
    if run.get("id")!=int(run_id) or run.get("path") not in {".github/workflows/gateway-inbox-preview.yml",".github/workflows/gateway-inbox-preview.yml@refs/heads/main"}: return False
    repository_data=run.get("repository")
    if not isinstance(repository_data,dict): return False
    run_repository=repository_data.get("full_name")
    return (
        isinstance(run_repository,str)
        and run_repository.casefold()==repository.casefold()
        and run.get("event") in {"issues","issue_comment"}
        and run.get("display_title")==f"Gateway Issue Inbox preview / issue-{issue_number}"
        and run.get("head_sha")==expected_gateway_sha
    )

def inspect_preview_run(token:str,repository:str,run_id:str,issue_number:int,
        expected_gateway_sha:str)->dict[str,Any]|None:
    if not isinstance(run_id,str) or not run_id.isdigit(): return None
    owner,name=repository.split("/",1)
    METRICS["actions_run_lookups"]+=1
    try: run,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
    except QueueAPIError: return None
    return run if is_exact_preview_run(run,repository,run_id,issue_number,expected_gateway_sha) else None

def is_exact_legacy_apply_run(run:dict[str,Any]|None,repository:str,run_id:str,
        request_id:str,expected_gateway_sha:str)->bool:
    if not isinstance(run,dict) or not isinstance(run_id,str) or not run_id.isdigit(): return False
    if run.get("id")!=int(run_id) or run.get("path") not in {".github/workflows/gateway-inbox-apply.yml",".github/workflows/gateway-inbox-apply.yml@refs/heads/main"}: return False
    repository_data=run.get("repository")
    if not isinstance(repository_data,dict): return False
    run_repository=repository_data.get("full_name")
    return (
        isinstance(run_repository,str)
        and run_repository.casefold()==repository.casefold()
        and run.get("event")=="workflow_dispatch"
        and run.get("display_title")==f"Gateway Issue Inbox / {request_id}"
        and run.get("head_sha")==expected_gateway_sha
        and run.get("status")=="completed"
        and run.get("conclusion")=="success"
    )

def inspect_legacy_apply_run(token:str,repository:str,run_id:str,request_id:str,
        expected_gateway_sha:str)->dict[str,Any]|None:
    if not isinstance(run_id,str) or not run_id.isdigit(): return None
    owner,name=repository.split("/",1)
    METRICS["actions_run_lookups"]+=1
    try: run,_=api(token,"GET",f"/repos/{owner}/{name}/actions/runs/{run_id}")
    except QueueAPIError: return None
    return run if is_exact_legacy_apply_run(run,repository,run_id,request_id,expected_gateway_sha) else None

def legacy_gh022_payload_matches(payload:object,request_id:str,target_repository:str,
        gateway_repository:str)->bool:
    if not isinstance(payload,dict): return False
    if payload.get("request_id")!=request_id or payload.get("repository")!=target_repository:
        return False
    if payload.get("operation")!="gateway.instance.qualify" or payload.get("capability_id")!="GH-022" or payload.get("status")!="ok":
        return False
    data=payload.get("data")
    if not isinstance(data,dict): return False
    qualification=data.get("qualification")
    if not isinstance(qualification,dict): return False
    attestation=qualification.get("attestation")
    if not isinstance(attestation,dict): return False
    target=attestation.get("target")
    gateway=attestation.get("gateway")
    if not isinstance(target,dict) or not isinstance(gateway,dict): return False
    return (
        qualification.get("qualified") is True
        and qualification.get("status")=="GATEWAY_INSTANCE_QUALIFIED"
        and target.get("repository")==target_repository
        and type(target.get("repository_id")) is int and target["repository_id"]>0
        and gateway.get("repository")==gateway_repository
        and type(gateway.get("repository_id")) is int and gateway["repository_id"]>0
    )

def payload_targets_repository(payload:Any,expected_target:str)->bool:
    if not isinstance(expected_target,str): return False
    if isinstance(payload,dict):
        target=payload.get("target")
        if isinstance(target,dict) and str(target.get("repository") or "").casefold()==expected_target.casefold():
            return True
        if str(payload.get("target_repository") or "").casefold()==expected_target.casefold():
            return True
        if str(payload.get("repository") or "").casefold()==expected_target.casefold():
            return True
        return any(payload_targets_repository(value,expected_target) for value in payload.values())
    if isinstance(payload,list):
        return any(payload_targets_repository(value,expected_target) for value in payload)
    return False

def apply_runs_for_record(token:str,repository:str,repository_id:str,queue_run:dict[str,Any],
        record:dict[str,Any])->tuple[list[dict[str,Any]],bool]:
    expected_gateway_sha=queue_run.get("head_sha") if isinstance(queue_run,dict) else None
    if not isinstance(expected_gateway_sha,str) or not re.fullmatch(r"[0-9a-f]{40}",expected_gateway_sha):
        return [],False
    owner,name=repository.split("/",1)
    query={"event":"workflow_dispatch","per_page":100}
    created_at=queue_run.get("created_at")
    if isinstance(created_at,str) and created_at:
        query["created"]=">="+created_at
    path=f"/repos/{owner}/{name}/actions/workflows/gateway-inbox-apply.yml/runs?"+urllib.parse.urlencode(query)
    try:
        runs,complete=workflow_run_pages(token,path,repository,repository_id)
    except (QueueAPIError,ValueError,TypeError):
        return [],False
    request_id=str(record.get("request_id") or "")
    digest=str(record.get("request_digest") or "")
    matches=[]
    for run in runs:
        run_id=str(run.get("id",""))
        if is_exact_apply_run(run,repository,run_id,request_id,digest) or is_exact_legacy_apply_run(
            run,repository,run_id,request_id,expected_gateway_sha
        ):
            matches.append(run)
    return matches,complete

def recovery_dispatch_action(record:dict[str,Any],queue_run:dict[str,Any]|None,
        apply_runs:list[dict[str,Any]],inventory_complete:bool)->str:
    active={"queued","in_progress","waiting","requested","pending"}
    if any(run.get("status") in active for run in apply_runs):
        return "extend"
    if apply_runs:
        return "manual_review"
    if not isinstance(queue_run,dict):
        return "manual_review"
    if queue_run.get("status") in active:
        return "extend"
    if queue_run.get("status")!="completed":
        return "manual_review"
    # A queue worker can finish successfully after handling a rejected Apply dispatch.
    # dispatch_authorized=False plus a complete empty child-run inventory is the safety proof.
    if record.get("dispatch_authorized") is not False or not inventory_complete:
        return "manual_review"
    # The parent conclusion is not evidence that a rejected child dispatch ran.
    return "requeue"

def requeue_failed_dispatch(record:dict[str,Any],now_epoch:int)->dict[str,Any]:
    updated=dict(record)
    attempt=record.get("attempt",0)
    if type(attempt) is not int or attempt<0: attempt=0
    retry_at=datetime.fromtimestamp(now_epoch,timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z")
    updated.update(status="queued",retry_safe=True,attempt=attempt+1,
        queue_reason="recovery_dispatch_not_accepted",retry_at=retry_at,
        reason="the parent queue run failed, the workflow dispatch was not accepted, and complete exact-identity Apply-run inventory found no child run; safe to retry")
    for key in ("queue_run_id","queue_run_url","lease_until","lease_minutes","dispatch_authorized"):
        updated.pop(key,None)
    return updated

def verified_result_comments_for_record(token:str,repository:str,record:dict[str,Any],
        comments:list[dict[str,Any]],server_url:str="https://github.com",
        issue_number:int|None=None)->list[dict[str,Any]]:
    """Accept strict current results or fully correlated legacy GH-022 attestations."""
    request_id=str(record.get("request_id") or "")
    matches=matching_results(comments,request_id)
    if not matches:
        return []
    queue_run_id=str(record.get("queue_run_id") or "")
    queue_run=inspect_queue_run(token,repository,queue_run_id) if queue_run_id.isdigit() else None
    if queue_run is None:
        return []
    if parse_actions_run_id(str(record.get("queue_run_url") or ""),repository,server_url)!=queue_run_id:
        return []
    expected_digest=record.get("request_digest")
    expected_target=record.get("repository")
    preview_run_id=parse_actions_run_id(str(record.get("preview_run") or ""),repository,server_url)
    preview_gateway_sha=record.get("gateway_sha")
    execution_gateway_sha=record.get("execution_gateway_sha")
    if not isinstance(expected_digest,str) or not re.fullmatch(r"[0-9a-f]{64}",expected_digest):
        return []
    if not isinstance(expected_target,str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",expected_target):
        return []
    if not preview_run_id:
        return []
    verified=[]
    checked_apply_runs:set[str]=set()
    for comment,header in matches:
        result_run_id=parse_actions_run_id(header.get("workflow_run",""),repository,server_url)
        if not result_run_id:
            continue
        optional_queue=header.get("queue_workflow_run")
        optional_digest=header.get("request_digest")
        optional_target=header.get("target_repository")
        optional_preview=header.get("preview_workflow_run")
        if optional_queue and parse_actions_run_id(optional_queue,repository,server_url)!=queue_run_id:
            continue
        if optional_digest and optional_digest!=expected_digest:
            continue
        if optional_target and str(optional_target).casefold()!=expected_target.casefold():
            continue
        if optional_preview and parse_actions_run_id(optional_preview,repository,server_url)!=preview_run_id:
            continue
        strict_identity=bool(optional_queue and optional_digest and optional_target and optional_preview)
        if strict_identity:
            if result_run_id==queue_run_id:
                verified.append(comment)
                continue
            if result_run_id not in checked_apply_runs:
                checked_apply_runs.add(result_run_id)
                if inspect_apply_run(token,repository,result_run_id,request_id,expected_digest) is None:
                    continue
            verified.append(comment)
            continue
        if result_run_id==queue_run_id:
            payload=header.get("payload")
            if (
                header.get("status")=="duplicate"
                and isinstance(payload,dict)
                and payload.get("request_id")==request_id
                and payload.get("repository")==expected_target
            ):
                verified.append(comment)
            continue
        if issue_number is None or type(issue_number) is not int or issue_number<=0:
            continue
        if not isinstance(preview_gateway_sha,str) or not re.fullmatch(r"[0-9a-f]{40}",preview_gateway_sha):
            continue
        if not isinstance(execution_gateway_sha,str) or not re.fullmatch(r"[0-9a-f]{40}",execution_gateway_sha):
            continue
        if record.get("operation")!="gateway.instance.qualify" or header.get("status")!="ok":
            continue
        if not legacy_gh022_payload_matches(header.get("payload"),request_id,expected_target,repository):
            continue
        preview_run=inspect_preview_run(token,repository,preview_run_id,issue_number,preview_gateway_sha)
        if preview_run is None:
            continue
        if result_run_id not in checked_apply_runs:
            checked_apply_runs.add(result_run_id)
            apply_run=inspect_legacy_apply_run(token,repository,result_run_id,request_id,execution_gateway_sha)
            if apply_run is None:
                continue
            try:
                apply_created=epoch(str(apply_run.get("created_at") or ""))
                if apply_created<epoch(str(preview_run.get("created_at") or "")) or apply_created<epoch(str(queue_run.get("created_at") or "")):
                    continue
            except (ValueError,OverflowError):
                continue
        verified.append(comment)
    return verified


def preview_only_marker_conflict_candidate(token:str,repository:str,issue:dict[str,Any],
        markers:list[tuple[dict[str,Any],dict[str,Any]]],comments:list[dict[str,Any]],
        server_url:str="https://github.com")->tuple[dict[str,Any],Any,dict[str,Any]]|None:
    """Build a no-Apply candidate only from two or more exact successful preview runs."""
    if not markers or type(issue.get("number")) is not int or issue["number"]<=0:
        return None
    observed:dict[str,list[Any]]={}
    for _comment,marker_record in markers:
        if not isinstance(marker_record,dict):
            return None
        if type(marker_record.get("attempt")) is not int or marker_record.get("attempt")!=0:
            return None
        if marker_record.get("dispatch_authorized") is not True:
            return None
        if marker_record.get("status") not in {"queued","manual_review"}:
            return None
        raw_mutation_count=marker_record.get("mutation_count",0)
        if type(raw_mutation_count) is not int or raw_mutation_count!=0:
            return None
        for field in (
            "queue_run_id","queue_run_url","lease_until","execution_gateway_sha",
            "terminal_result_comment_id","terminal_result_run","terminal_status",
            "terminal_at","terminal_result_payload","apply_run_id","apply_run_url",
            "target_run_id","target_run_url","workflow_run_id","mutation_evidence_sha256",
        ):
            if marker_record.get(field):
                return None
        if marker_record.get("mutation_evidence") not in (None,[],{}):
            return None
        for field in IMMUTABLE_QUEUE_FIELDS:
            value=marker_record.get(field)
            if value in (None,""):
                continue
            values=observed.setdefault(field,[])
            if value not in values:
                values.append(value)

    conflicts={field:values for field,values in observed.items() if len(values)>1}
    if set(conflicts)!={"preview_run"}:
        return None
    for field in ("request_id","request_digest","actor_id","repository","gateway_sha","operation"):
        if len(observed.get(field,[]))!=1:
            return None
    preview_values=observed.get("preview_run",[])
    if len(preview_values)<2:
        return None

    body=issue.get("body")
    if not isinstance(body,str):
        return None
    try:
        from gateway.api_contract import parse_request, request_digest
        request=parse_request(body)
        digest=request_digest(body)
    except Exception:
        return None
    request_id=str(observed["request_id"][0])
    target_repository=str(observed["repository"][0])
    actor_id=str(observed["actor_id"][0])
    gateway_sha=str(observed["gateway_sha"][0])
    idempotency_key=str(observed.get("idempotency_key",[""])[0] or "")
    user=issue.get("user") if isinstance(issue.get("user"),dict) else {}
    if (
        str(getattr(request,"request_id","") or "")!=request_id
        or digest!=str(observed["request_digest"][0])
        or str(getattr(request,"repository","") or "").casefold()!=target_repository.casefold()
        or str(getattr(request,"operation","") or "")!=str(observed["operation"][0])
        or str(user.get("id") or "")!=actor_id
        or str((getattr(request,"params",{}) or {}).get("idempotency_key","") or "")!=idempotency_key
    ):
        return None
    if matching_results(comments,request_id):
        return None
    for comment in comments:
        comment_body=str(comment.get("body") or "")
        if not comment_body.startswith("gateway-target-run:v1"):
            continue
        try:
            target_record=json.loads(comment_body[len("gateway-target-run:v1"):].strip())
        except (ValueError,TypeError):
            return None
        if isinstance(target_record,dict) and str(target_record.get("request_id") or "")==request_id:
            return None

    verified_preview_run_ids=[]
    for preview_url in preview_values:
        run_id=parse_actions_run_id(preview_url,repository,server_url)
        if not run_id or run_id in verified_preview_run_ids:
            return None
        run=inspect_preview_run(token,repository,run_id,int(issue["number"]),gateway_sha)
        if (
            not isinstance(run,dict)
            or run.get("status")!="completed"
            or run.get("conclusion")!="success"
            or run.get("head_branch")!="main"
        ):
            return None
        verified_preview_run_ids.append(run_id)
    if len(verified_preview_run_ids)<2:
        return None

    _latest_comment,latest_record=markers[-1]
    candidate=dict(latest_record)
    for field,values in observed.items():
        if field!="preview_run" and len(values)==1 and candidate.get(field) in (None,""):
            candidate[field]=values[0]
    source_marker_comment_ids=[
        comment["id"] for comment,_record in markers if type(comment.get("id")) is int
    ]
    audit={
        "schema_version":1,
        "failure_code":"QUEUE_MARKER_HISTORY_CONFLICT",
        "resolution":"preview_only_no_target_mutation",
        "conflicting_fields":["preview_run"],
        "conflicting_preview_run_ids":sorted(verified_preview_run_ids,key=int),
        "verified_preview_run_ids":sorted(verified_preview_run_ids,key=int),
        "source_marker_comment_ids":source_marker_comment_ids,
        "resolved_at":datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z"),
    }
    candidate.update(
        preview_run="",
        status="manual_review",
        reason="queue marker history conflicts on immutable field preview_run",
        attempt=0,
        dispatch_authorized=True,
        mutation_count=0,
        mutation_evidence_sha256="",
        mutation_evidence=[],
        queue_run_id="",
        queue_run_url="",
        lease_until="",
        terminal_result_comment_id="",
        terminal_result_run="",
        terminal_status="",
        terminal_at="",
        terminal_result_payload={},
        reconciliation_reason_code=ReasonCode.CONFLICTING_TERMINAL_RESULTS.value,
        retry_authorized=False,
        queue_marker_history_resolution=audit,
    )
    return candidate,request,audit


def resolve_preview_only_marker_conflict(token:str,owner:str,name:str,repository:str,
        issue:dict[str,Any],markers:list[tuple[dict[str,Any],dict[str,Any]]],
        comments:list[dict[str,Any]],server_url:str="https://github.com")->bool:
    """Close only after exact preview runs and the existing no-target-mutation verifier agree."""
    candidate=preview_only_marker_conflict_candidate(
        token,repository,issue,markers,comments,server_url
    )
    if candidate is None:
        return False
    record,request,audit=candidate
    diagnosis=diagnose_read_only(request,record,None,read_public_target)
    if (
        diagnosis.get("status")!="resolved"
        or diagnosis.get("resolution")!="no_target_mutation"
        or diagnosis.get("close_reason")!="not_planned"
        or diagnosis.get("retry_authorized") is not False
    ):
        return False
    evidence=dict(diagnosis.get("evidence") or {})
    evidence.update({
        "verified_preview_run_ids":audit["verified_preview_run_ids"],
        "conflicting_preview_run_ids":audit["conflicting_preview_run_ids"],
        "source_marker_comment_ids":audit["source_marker_comment_ids"],
        "read_only_observation":"two exact successful Gateway Preview runs; attempt zero; no Apply run, terminal result, or mutation evidence",
    })
    diagnosis["evidence"]=evidence
    return publish_reconciliation_resolution(
        token,owner,name,repository,issue,None,record,comments,diagnosis
    )


def reconcile_terminal_result_after_marker_conflict(token:str,repository:str,issue_number:int,
        markers:list[tuple[dict[str,Any],dict[str,Any]]],comments:list[dict[str,Any]],
        server_url:str="https://github.com")->tuple[dict[str,Any],bool,bool]|None:
    """Resolve only a preview_run-only marker conflict backed by one exact terminal Apply result."""
    if not markers or type(issue_number) is not int or issue_number<=0:
        return None
    _latest_comment,latest_record=markers[-1]
    observed:dict[str,list[Any]]={}
    for _comment,record in markers:
        if not isinstance(record,dict):
            return None
        for field in IMMUTABLE_QUEUE_FIELDS:
            value=record.get(field)
            if value in (None,""):
                continue
            values=observed.setdefault(field,[])
            if value not in values:
                values.append(value)
    conflicts={field:values for field,values in observed.items() if len(values)>1}
    if set(conflicts)!={"preview_run"}:
        return None
    for field in ("request_id","request_digest","actor_id","repository","gateway_sha","operation"):
        if len(observed.get(field,[]))!=1:
            return None

    candidates:dict[tuple[str,str,str],dict[str,Any]]={}
    for _comment,marker_record in markers:
        preview_run=marker_record.get("preview_run")
        if not isinstance(preview_run,str) or not preview_run:
            continue
        candidate=dict(marker_record)
        for field,values in observed.items():
            if field!="preview_run" and len(values)==1 and candidate.get(field) in (None,""):
                candidate[field]=values[0]
        for field,value in latest_record.items():
            if candidate.get(field) in (None,"") and value not in (None,""):
                candidate[field]=value
        candidate["preview_run"]=preview_run
        key=(preview_run,str(candidate.get("queue_run_id") or ""),str(candidate.get("queue_run_url") or ""))
        candidates.setdefault(key,candidate)

    verified_candidates=[]
    for candidate in candidates.values():
        verified=verified_result_comments_for_record(
            token,repository,candidate,comments,server_url,issue_number
        )
        if len(verified)!=1:
            continue
        terminal=terminal_record(candidate,verified)
        if not isinstance(terminal,dict) or terminal.get("status") not in {"completed","failed"}:
            continue
        if not terminal.get("terminal_result_comment_id"):
            continue
        if close_reason_for_result(
            terminal.get("terminal_status"),terminal.get("terminal_result_payload")
        ) is None:
            continue
        verified_candidates.append((candidate,terminal,verified[0]))
    if len(verified_candidates)!=1:
        return None

    candidate,terminal,_result_comment=verified_candidates[0]
    result_comment_id=str(terminal["terminal_result_comment_id"])
    verified_preview_id=parse_actions_run_id(candidate["preview_run"],repository,server_url)
    if not verified_preview_id:
        return None
    inbox_resolution_exists=False
    for comment in comments:
        body=str(comment.get("body") or "")
        if not body.startswith(INBOX_MARKER):
            continue
        try:
            inbox_record=json.loads(body[len(INBOX_MARKER):].strip())
        except (ValueError,TypeError):
            continue
        if (
            isinstance(inbox_record,dict)
            and inbox_record.get("status")=="RESOLVED"
            and inbox_record.get("failure_code")=="QUEUE_MARKER_HISTORY_CONFLICT"
            and str(inbox_record.get("terminal_result_comment_id") or "")==result_comment_id
        ):
            inbox_resolution_exists=True
            break
    existing=latest_record.get("queue_marker_history_resolution")
    if (
        isinstance(existing,dict)
        and existing.get("verified_result_comment_id")==result_comment_id
        and existing.get("verified_preview_run_id")==verified_preview_id
        and latest_record.get("preview_run")==candidate["preview_run"]
        and latest_record.get("status")==terminal.get("status")
    ):
        return dict(latest_record),False,not inbox_resolution_exists

    resolved=dict(terminal)
    resolved["queue_marker_history_resolution"]={
        "schema_version":1,
        "failure_code":"QUEUE_MARKER_HISTORY_CONFLICT",
        "resolution":"verified_terminal_result",
        "conflicting_fields":["preview_run"],
        "conflicting_preview_run_ids":sorted({
            run_id for value in conflicts["preview_run"]
            if (run_id:=parse_actions_run_id(value,repository,server_url))
        }),
        "source_marker_comment_ids":[
            item["id"] for item,_record in markers if type(item.get("id")) is int
        ],
        "verified_preview_run_id":verified_preview_id,
        "verified_result_comment_id":result_comment_id,
        "previous_latest_status":str(latest_record.get("status") or ""),
        "previous_latest_reason":str(latest_record.get("reason") or "")[:300],
        "resolved_at":datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z"),
    }
    return resolved,True,not inbox_resolution_exists


def write_output(items:list[dict[str,str]])->None:
    target=os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target,"a",encoding="utf-8") as handle: handle.write("queue="+json.dumps(items,separators=(",",":"))+"\n")
def lease_minutes_for_parallel_batch()->int:
    """Cover one target-scoped Apply slot plus scheduling and recovery margins."""
    return LEASE_SLOT_MINUTES+LEASE_SAFETY_MINUTES

def admitted_gateway_revision(record:dict[str,Any])->str:
    """Return the immutable Gateway revision captured when this request was admitted."""
    value=record.get("gateway_sha")
    if not isinstance(value,str) or not re.fullmatch(r"[0-9a-f]{40}",value):
        raise ValueError("queue record has no valid admitted Gateway SHA")
    return value

def reserve_target_repository(selected:set[str],repository:str)->bool:
    """Admit at most one request per target repository in a parallel batch."""
    if not isinstance(repository,str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repository):
        raise ValueError("target repository is malformed")
    key=repository.casefold()
    if key in selected: return False
    selected.add(key)
    return True

def queue_batch_slot_disposition(ready_count:int,selected:set[str]|None,repository:str)->str:
    """Reserve a bounded batch slot and one mutation per target, returning a stable deferral reason."""
    if type(ready_count) is not int or ready_count<0:
        raise ValueError("ready count must be a non-negative integer")
    if ready_count>=queue_max_batch():
        return "batch_limit"
    if selected is None:
        return "available"
    if not reserve_target_repository(selected,repository):
        return "target_serialization"
    return "selected"

def dispatch_is_authorized(record:dict[str,Any])->bool:
    """Manual-review states can never be made dispatchable by stale authorization flags."""
    if not isinstance(record,dict) or record.get("status") in {"manual_review","MANUAL_REVIEW_REQUIRED"}:
        return False
    return (record.get("dispatch_authorized") is True and record.get("queue_reason")=="initial_admission") or record.get("retry_safe") is True


def queue_attempt_state(record:dict[str,Any])->tuple[bool,int]:
    """Return whether this is a first admission and its safe attempt number."""
    initial_dispatch=record.get("queue_reason")=="initial_admission" and record.get("retry_safe") is not True
    default_attempt=0 if initial_dispatch else 1
    attempt=record.get("attempt",default_attempt)
    if type(attempt) is not int or attempt<0: attempt=default_attempt
    return initial_dispatch,attempt


def idempotency_scope_for_request(request:Any)->tuple[str,str,str]|None:
    """Return the exact target-scoped idempotency identity for operations that require it."""
    operation=getattr(request,"operation",None)
    repository=getattr(request,"repository",None)
    params=getattr(request,"params",None)
    key=params.get("idempotency_key") if isinstance(params,dict) else None
    if operation not in {"workflow.dispatch","bootstrap.adoption","bootstrap.self_adoption","rest.tags.create","rest.releases.create"}:
        return None
    if not isinstance(repository,str) or not isinstance(key,str) or not key:
        return None
    return operation,repository.casefold(),key


def validate_batch_authorization(token:str,owner:str,name:str,request:Any,actor:dict[str,Any])->dict[str,Any]|None:
    """Verify a pinned, closed Gateway authorization record against one exact GH-005 child request."""
    params=getattr(request,"params",None)
    if getattr(request,"operation",None)!="rest.refs.delete" or not isinstance(params,dict):
        return None
    issue_number=params.get("batch_authorization_issue_number")
    body_digest=params.get("batch_authorization_sha256")
    if issue_number is None and body_digest is None:
        from gateway.owner_standing_authorization import owner_standing_authorization
        actor_id = actor.get("id")
        try:
            actor_id = int(actor_id)
        except (TypeError, ValueError):
            actor_id = None
        standing = owner_standing_authorization(actor_id, actor.get("login"), request.repository)
        if standing is not None:
            return standing
        return None
    if type(issue_number) is not int or issue_number<=0:
        raise ValueError("batch authorization Issue number is missing or invalid")
    if not isinstance(body_digest,str) or not re.fullmatch(r"[0-9a-f]{64}",body_digest):
        raise ValueError("batch authorization body digest is missing or invalid")
    authorization,_=api(token,"GET",f"/repos/{owner}/{name}/issues/{issue_number}")
    if not isinstance(authorization,dict) or authorization.get("number")!=issue_number or "pull_request" in authorization:
        raise ValueError("batch authorization record is not a Gateway Issue")
    if authorization.get("state")!="closed":
        raise ValueError("batch authorization record must be closed before child requests can execute")
    author=authorization.get("user") or {}
    if author.get("type")!="User" or str(author.get("id"))!=str(actor.get("id")):
        raise ValueError("batch authorization author does not match the child request actor")
    body=authorization.get("body")
    marker="gateway-authorization:v1"
    if not isinstance(body,str) or not body.startswith(marker+"\n"):
        raise ValueError("batch authorization record marker or body is invalid")
    observed_digest=hashlib.sha256(body.encode("utf-8")).hexdigest()
    if observed_digest!=body_digest:
        raise ValueError("batch authorization record body changed after its digest was pinned")
    def unique_object(pairs:list[tuple[str,Any]])->dict[str,Any]:
        result={}
        for key,value in pairs:
            if key in result:
                raise ValueError("batch authorization JSON contains duplicate object keys")
            result[key]=value
        return result
    try:
        record=json.loads(body[len(marker):].strip(),object_pairs_hook=unique_object)
    except (ValueError,TypeError) as exc:
        raise ValueError("batch authorization JSON is malformed or contains duplicate keys") from exc
    expected_fields={"schema_version","batch_id","target_repository","default_branch",
        "expected_default_branch_sha","non_atomic_sha_preflight_acknowledged","refs"}
    if not isinstance(record,dict) or set(record)!=expected_fields or record.get("schema_version")!=1:
        raise ValueError("batch authorization record does not match the version 1 contract")
    batch_id=record.get("batch_id")
    if not isinstance(batch_id,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}",batch_id):
        raise ValueError("batch authorization batch_id is invalid")
    if not isinstance(record.get("target_repository"),str) or record["target_repository"].casefold()!=request.repository.casefold():
        raise ValueError("batch authorization target repository does not match the child request")
    def safe_default_branch_name(value:Any)->bool:
        if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}",value):
            return False
        parts=value.split("/")
        return (
            all(part and not part.startswith(".") and not part.endswith((".", ".lock")) for part in parts)
            and ".." not in value
            and "@{" not in value
        )
    if not safe_default_branch_name(record.get("default_branch")):
        raise ValueError("batch authorization default branch is invalid")
    if record.get("default_branch")!=params.get("batch_authorization_default_branch"):
        raise ValueError("child default-branch name does not match the batch authorization")
    default_sha=params.get("expected_default_branch_sha")
    if record.get("expected_default_branch_sha")!=default_sha or not isinstance(default_sha,str) or not re.fullmatch(r"[0-9a-f]{40}",default_sha):
        raise ValueError("batch authorization default-branch SHA does not match the child request")
    if record.get("non_atomic_sha_preflight_acknowledged") is not True:
        raise ValueError("batch authorization must explicitly acknowledge the non-atomic SHA preflight/delete limitation")
    refs=record.get("refs")
    if not isinstance(refs,list) or not 2<=len(refs)<=100:
        raise ValueError("batch authorization must contain between 2 and 100 branch entries")
    seen=set()
    matching=None
    for entry in refs:
        if not isinstance(entry,dict) or set(entry)!={"ref","expected_sha","disposition"}:
            raise ValueError("batch authorization contains a malformed branch entry")
        ref=entry.get("ref")
        sha=entry.get("expected_sha")
        disposition=entry.get("disposition")
        if not isinstance(ref,str) or not re.fullmatch(r"heads/[A-Za-z0-9._/-]{1,240}",ref) or any(part in {"",".",".."} for part in ref.split("/")[1:]):
            raise ValueError("batch authorization contains an unsafe branch ref")
        if not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{40}",sha) or disposition not in {"DELETE","DISCARD"}:
            raise ValueError("batch authorization contains an invalid SHA or disposition")
        if ref in seen:
            raise ValueError("batch authorization contains a duplicate branch ref")
        seen.add(ref)
        if ref==params.get("ref"):
            matching=entry
    if matching is None:
        raise ValueError("child branch ref is not present in the batch authorization")
    if matching.get("expected_sha")!=params.get("expected_sha"):
        raise ValueError("child branch SHA does not match the batch authorization")
    if matching.get("disposition")!=params.get("lifecycle_disposition"):
        raise ValueError("child lifecycle disposition does not match the batch authorization")
    return {"issue_number":issue_number,"batch_id":batch_id,"sha256":observed_digest,
        "target_repository":request.repository,"expected_default_branch_sha":default_sha}


def validation_environment(token:str,base:dict[str,str]|None=None)->dict[str,str]:
    """Pass the Gateway-repository token to Gateway-local validation and visibility checks."""
    env=(os.environ if base is None else base).copy()
    env["GH_TOKEN"]=token
    env["GATEWAY_APP_TOKEN"]=token
    env.pop("GITHUB_TOKEN",None)
    return env
def capture_queue_api_usage(function):
    @wraps(function)
    def wrapped(*args,**kwargs):
        usage=ApiUsageCollector("gateway.queue.scan","GATEWAY-QUEUE")
        try:
            with capture_api_usage(usage):
                return function(*args,**kwargs)
        finally:
            output_path=os.environ.get("GATEWAY_API_USAGE_FILE","")
            if output_path:
                write_usage_artifact(usage,output_path)
    return wrapped

@capture_queue_api_usage
def main()->int:
    MUTATION_EVIDENCE.clear()
    METRICS["queue_batch_limit"] = queue_max_batch()
    METRICS["dispatch_max_workers"] = dispatch_max_workers()
    scan_started=time.monotonic()
    token=os.environ.get("GH_TOKEN",""); repository=os.environ.get("GITHUB_REPOSITORY",""); repository_id=os.environ.get("GATEWAY_REPOSITORY_ID",""); current_sha=os.environ.get("GITHUB_SHA","")
    if not token or repository.count("/")!=1 or not repository_id.isdigit() or len(current_sha)!=40: raise SystemExit("queue runner context is incomplete")
    owner,name=repository.split("/",1)
    scan_mode=os.environ.get("QUEUE_SCAN_MODE","all")
    if scan_mode not in {"all","active_queue","manual_review","targeted_reconcile","terminal_recovery","inventory_only","recovery_only","orphan_reconcile"}:
        raise ValueError("QUEUE_SCAN_MODE must be all, active_queue, manual_review, targeted_reconcile, terminal_recovery, inventory_only, recovery_only, or orphan_reconcile")
    queue_state="open" if scan_mode in {"active_queue","orphan_reconcile"} else "closed" if scan_mode=="terminal_recovery" else "all"
    recovery_inventory_complete=True
    inventory_review_indexes={}
    inventory_index_meta=None
    if scan_mode=="inventory_only":
        queue_issues,inventory_review_indexes,inventory_index_meta=inventory_issue_indexes(
            token,owner,name,repository,repository_id
        )
    elif scan_mode=="recovery_only":
        queue_issues,recovery_inventory_complete=bounded_pages(
            token,f"/repos/{owner}/{name}/issues?state={queue_state}&labels=gateway-request&per_page=50",
            repository,repository_id,max_pages=MAX_RECOVERY_RECONCILE_PAGES,
            max_records=MAX_RECOVERY_RECONCILE_ISSUES
        )
    elif scan_mode=="terminal_recovery":
        queue_issues=pages(
            token,f"/repos/{owner}/{name}/issues?state={queue_state}&labels=gateway-request&per_page=100",
            repository,repository_id,max_pages=MAX_TERMINAL_RECOVERY_PAGES,
            max_records=MAX_TERMINAL_RECOVERY_ISSUES
        )
    else:
        queue_issues=pages(token,f"/repos/{owner}/{name}/issues?state={queue_state}&labels=gateway-request&per_page=100",repository,repository_id) if scan_mode in {"all","active_queue","orphan_reconcile"} else []
    queue_issue_numbers={item["number"] for item in queue_issues if type(item.get("number")) is int}
    review_issues=[]
    if scan_mode in {"all","manual_review","inventory_only"}:
        issue_number=os.environ.get("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER","")
        if issue_number:
            if not issue_number.isdigit() or int(issue_number)<=0:
                raise ValueError("manual-review issue number is invalid")
            candidate,_headers=api(token,"GET",f"/repos/{owner}/{name}/issues/{int(issue_number)}")
            if isinstance(candidate,dict):
                labels={item.get("name") for item in (candidate.get("labels") or []) if isinstance(item,dict)}
                targeted_closed_receipt=(
                    candidate.get("state")=="closed"
                    and FINALIZED_UNCONFIRMED_LABEL in labels
                )
                if (has_reconciliation_label(labels) or FINALIZED_UNCONFIRMED_LABEL in labels) and (
                    "gateway-request" not in labels or targeted_closed_receipt
                ):
                    review_issues=[candidate]
        elif scan_mode=="inventory_only":
            review_issues=[issue for indexed in inventory_review_indexes.values() for issue in indexed]
        else:
            review_state="open" if scan_mode=="manual_review" else "all"
            review_issues=[]
            for reconciliation_label in (MANUAL_REVIEW_LABEL,LEGACY_MANUAL_REVIEW_LABEL,LEGACY_AWAITING_MERGE_LABEL):
                review_issues.extend(pages(token,f"/repos/{owner}/{name}/issues?state={review_state}&labels={reconciliation_label}&per_page=100",repository,repository_id))
    if scan_mode=="targeted_reconcile":
        candidate=targeted_reconciliation_issue(
            token,owner,name,os.environ.get("GATEWAY_RECONCILE_ISSUE_NUMBER","")
        )
        issues=[candidate] if candidate else []
    else:
        by_number={item.get("number"):item for item in queue_issues+review_issues if isinstance(item.get("number"),int)}
        issues=list(by_number.values())
    combined_scan_limit=MAX_TERMINAL_RECOVERY_ISSUES if scan_mode=="terminal_recovery" else MAX_INVENTORY_TOTAL_ISSUES if scan_mode=="inventory_only" else MAX_ISSUES
    if len(issues)>combined_scan_limit: raise ValueError("queue and manual-review indexes exceeded the combined scan limit")
    issues.sort(key=lambda item:(str(item.get("created_at","")),int(item.get("number",0))))
    targeted_number_raw=os.environ.get("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER","").strip()
    targeted_number=int(targeted_number_raw) if targeted_number_raw.isdigit() else None
    comment_issues=[issue for issue in issues if isinstance(issue.get("number"),int) and is_gateway_request_issue(issue)
        and should_load_issue_comments(issue,scan_mode,targeted_number)
        and (scan_mode!="inventory_only" or issue["number"] in queue_issue_numbers)]
    comments_by_issue=load_issue_comments(token,owner,name,repository,repository_id,comment_issues)
    issues.sort(key=lambda item:queue_issue_order_key(item,comments_by_issue))
    try: orphan_grace_minutes=max(5,min(1440,int(os.environ.get("GATEWAY_ORPHAN_GRACE_MINUTES","10"))))
    except ValueError: orphan_grace_minutes=10
    now=int(datetime.now(timezone.utc).timestamp())
    def note_due_not_selected(issue:dict[str,Any],record:dict[str,Any],reason:str,due:bool|None=None)->None:
        retry_at=record.get("retry_at")
        if due is None:
            try: due=isinstance(retry_at,str) and epoch(retry_at)<=now
            except (ValueError,OverflowError): due=False
        if not due: return
        number=issue.get("number")
        if type(number) is not int or number in due_issue_numbers: return
        due_issue_numbers.add(number)
        if len(due_not_selected)<100:
            item=queue_decision_record(issue,reason,retry_at)
            if item is not None:
                item["request_id"]=str(record.get("request_id") or "")[:128]
                due_not_selected.append(item)
    orphan_candidates={
        int(issue["number"]) for issue in comment_issues
        if orphan_inbox_diagnosis(
            issue,comments_by_issue.get(int(issue["number"]),[]),[],
            repository,now,orphan_grace_minutes
        ) is not None
    } if scan_mode=="orphan_reconcile" else set()
    if scan_mode=="orphan_reconcile":
        preview_runs,preview_inventory_complete=workflow_run_pages(
            token,f"/repos/{owner}/{name}/actions/workflows/gateway-inbox-preview.yml/runs?event=issues&per_page={ORPHAN_PREVIEW_RUN_PAGE_SIZE}",
            repository,repository_id,orphan_candidates
        )
    else:
        preview_runs,preview_inventory_complete=[],True
    ready=[]; ready_repositories:set[str]=set(); seen_request_ids:dict[str,dict[str,Any]]={}; seen_idempotency:dict[tuple[str,str,str],dict[str,Any]]={}; queued_age_seconds=[]; due_queue_age_seconds=[]; due_not_selected=[]; due_issue_numbers=set(); queued_requests_seen=0; due_requests_seen=0; inventory_counts={"records":0,"queued":0,"dispatching":0,"manual_review":0,"completed":0,"failed":0,"other_status":0,"malformed_markers":0,"unmarked_gateway_issues":0,"open_issues":0,"closed_issues":0,"records_with_queue_run_id":0,"records_with_terminal_result":0,"result_comment_candidates":0,"source_identity_mismatches":0,"request_identity_mismatches":0,"invalid_request_contracts":0}; inventory_counts["manual_review_indexed_issues"]=inventory_index_meta["manual_review_indexed_issues"] if inventory_index_meta else 0; summary=[]; selected_wait_seconds=[]; manual_reviews=[]
    shadow_active_requests:list[dict[str,Any]]=[]; shadow_requests:list[dict[str,Any]]=[]
    shadow_active_requests_truncated=False; shadow_requests_truncated=False
    recovery_dispatching_seen=0; recovery_dispatching_deferred=0
    for issue in issues:
        if scan_mode=="inventory_only" and issue.get("number") not in queue_issue_numbers:
            continue
        if not isinstance(issue.get("number"),int) or not is_gateway_request_issue(issue): continue
        issue_labels={item.get("name") for item in (issue.get("labels") or []) if isinstance(item,dict)}
        if scan_mode=="active_queue" and "gateway-request" not in issue_labels: continue
        targeted_number_raw=os.environ.get("GATEWAY_MANUAL_REVIEW_ISSUE_NUMBER","").strip()
        targeted_number=int(targeted_number_raw) if targeted_number_raw.isdigit() else None
        if scan_mode=="manual_review" and not is_manual_review_candidate(issue,issue_labels,targeted_number): continue
        comment_group=comment_scan_group(issue)
        METRICS[f"{comment_group}_issues_scanned"]+=1
        comments=comments_by_issue.get(issue["number"],[])
        markers=[]
        queue_marker_seen=False
        for comment in comments:
            if (comment.get("user") or {}).get("login")!="github-actions[bot]": continue
            comment_body=comment.get("body") or ""
            if comment_body.startswith(MARKER): queue_marker_seen=True
            value=parse_marker(comment_body)
            if value is not None: markers.append((comment,value))
        if not markers:
            if scan_mode=="inventory_only":
                inventory_counts["malformed_markers" if queue_marker_seen else "unmarked_gateway_issues"]+=1
            elif scan_mode=="manual_review":
                inbox_records=[]
                for existing in comments:
                    if (existing.get("user") or {}).get("login") not in TRUSTED_RESULT_AUTHORS:
                        continue
                    raw=str(existing.get("body") or "")
                    if not raw.startswith(INBOX_MARKER):
                        continue
                    try:
                        payload=json.loads(raw[len(INBOX_MARKER):].strip())
                    except (ValueError,TypeError):
                        continue
                    if isinstance(payload,dict) and payload.get("retry_authorized") is False:
                        inbox_records.append(payload)
                if inbox_records:
                    latest=inbox_records[-1]
                    add_manual_review(manual_reviews,issue,{"request_id":latest.get("request_id") or f"issue-{issue['number']}",
                        "reason":latest.get("reason") or latest.get("failure_code") or "admission requires manual review"})
                    summary.append(f"Issue #{issue['number']}: pre-admission failure remains indexed for manual review; no Apply replay.")
            elif scan_mode=="orphan_reconcile" and not queue_marker_seen:
                diagnosis=orphan_inbox_diagnosis(issue,comments,preview_runs,repository,now,orphan_grace_minutes,preview_inventory_complete)
                if diagnosis is not None:
                    try:
                        from gateway.api_contract import parse_request
                        request_id=parse_request(str(issue.get("body") or "")).request_id
                    except Exception:
                        request_id=""
                    observed_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z")
                    api(token,"POST",f"/repos/{owner}/{name}/issues/{issue['number']}/comments",{
                        "body":render_inbox_diagnosis(issue["number"],request_id,diagnosis,observed_at)})
                    record={"request_id":request_id or f"issue-{issue['number']}","reason":diagnosis["reason"]}
                    index_manual_review(token,owner,name,repository,repository_id,issue,record,manual_reviews,comments=comments)
                    summary.append(f"Issue #{issue['number']}: {diagnosis['status']}; automatic replay withheld and manual review indexed.")
            elif queue_marker_seen:
                labels={item.get("name") for item in (issue.get("labels") or []) if isinstance(item,dict)}
                if "gateway-request" in labels:
                    record={"request_id":f"issue-{issue['number']}","status":"manual_review",
                        "reason":"queue marker is malformed or cannot be decoded"}
                    quarantine_request(token,owner,name,repository,repository_id,issue,None,record,comments,
                        "MALFORMED_QUEUE_MARKER",record["reason"],manual_reviews)
                    summary.append(f"Issue #{issue['number']}: malformed queue marker removed from active admission and indexed for manual review.")
                else:
                    summary.append(f"Issue #{issue['number']}: malformed historical queue marker; no active label to reconcile.")
            continue
        comment,latest_record=markers[-1]
        try:
            record=merge_queue_marker_history(markers)
        except ValueError as exc:
            if resolve_preview_only_marker_conflict(
                token,owner,name,repository,issue,markers,comments,
                os.environ.get("GITHUB_SERVER_URL","https://github.com")
            ):
                summary.append(f"Issue #{issue['number']}: preview-only marker conflict resolved as no target mutation; exact Preview runs verified, no Apply replay.")
                continue
            resolution=reconcile_terminal_result_after_marker_conflict(
                token,repository,int(issue["number"]),markers,comments,
                os.environ.get("GITHUB_SERVER_URL","https://github.com")
            )
            if resolution is not None:
                resolved_record,publish_queue_marker,publish_inbox_marker=resolution
                if publish_queue_marker:
                    api(token,"POST",f"/repos/{owner}/{name}/issues/{issue['number']}/comments",
                        {"body":render(resolved_record)})
                if publish_inbox_marker:
                    audit=resolved_record.get("queue_marker_history_resolution") or {}
                    diagnosis={
                        "status":"RESOLVED",
                        "failure_code":"QUEUE_MARKER_HISTORY_CONFLICT",
                        "reason":"A single exact terminal Apply result was verified against one recorded preview run. Original queue-marker comments are retained; no replay occurred.",
                        "workflow_run":resolved_record.get("terminal_result_run") or "",
                        "resolution":"verified_terminal_result",
                        "terminal_status":resolved_record.get("terminal_status") or "",
                        "terminal_result_comment_id":resolved_record.get("terminal_result_comment_id") or "",
                        "verified_preview_run_id":audit.get("verified_preview_run_id") or "",
                        "source_marker_comment_ids":audit.get("source_marker_comment_ids") or [],
                    }
                    observed_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z")
                    api(token,"POST",f"/repos/{owner}/{name}/issues/{issue['number']}/comments",
                        {"body":render_inbox_diagnosis(int(issue["number"]),str(resolved_record.get("request_id") or ""),diagnosis,observed_at)})
                try:
                    closed=close_terminal_issue(
                        token,owner,name,int(issue["number"]),
                        resolved_record.get("terminal_status"),
                        resolved_record.get("terminal_result_payload"),
                        issue_labels=issue.get("labels",[])
                    )
                except QueueAPIError as close_exc:
                    summary.append(f"Issue #{issue['number']}: verified terminal result after marker conflict; closure deferred ({close_exc.status}).")
                    continue
                if not closed:
                    summary.append(f"Issue #{issue['number']}: marker conflict has a verified result but lifecycle policy did not authorize closure; no replay.")
                    continue
                summary.append(f"Issue #{issue['number']}: verified terminal Apply result reconciled after preview-marker conflict; original marker comments retained, no replay.")
                note_due_not_selected(issue,latest_record,"verified terminal result reconciled after marker conflict; no replay required")
                continue
            record=dict(latest_record)
            quarantine_request(token,owner,name,repository,repository_id,issue,comment,record,comments,
                "QUEUE_MARKER_HISTORY_CONFLICT",str(exc),manual_reviews)
            summary.append(f"Issue #{issue['number']}: conflicting immutable queue marker history quarantined; automatic Apply withheld.")
            continue
        status=record.get("status")
        if status=="queued":
            queued_requests_seen+=1
            try:
                queue_started_at=record.get("queued_at") or record.get("admitted_at") or issue.get("created_at","")
                age=max(0,now-epoch(str(queue_started_at)))
                queued_age_seconds.append(age)
                retry_at=record.get("retry_at")
                if scan_mode in {"all","active_queue","manual_review","recovery_only","targeted_reconcile","terminal_recovery"} and isinstance(retry_at,str) and epoch(retry_at)<=now:
                    due_requests_seen+=1
                    due_queue_age_seconds.append(age)
            except (ValueError,OverflowError): pass
        if scan_mode=="orphan_reconcile":
            continue
        if scan_mode=="inventory_only":
            inventory_counts["records"]+=1
            status_key=status if status in {"queued","dispatching","manual_review","completed","failed"} else "other_status"
            inventory_counts[status_key]+=1
            inventory_counts["open_issues" if issue.get("state")=="open" else "closed_issues"]+=1
            inventory_counts["records_with_queue_run_id"]+=int(isinstance(record.get("queue_run_id"),str) and bool(record.get("queue_run_id")))
            inventory_counts["records_with_terminal_result"]+=int(bool(record.get("terminal_result_comment_id")))
            inventory_counts["result_comment_candidates"]+=len(matching_results(comments,str(record.get("request_id",""))))
            actor=issue.get("user") or {}
            body=issue.get("body") or ""
            if str(actor.get("id"))!=str(record.get("actor_id")) or not body.startswith("gateway-request:v1"):
                inventory_counts["source_identity_mismatches"]+=1
            else:
                from gateway.api_contract import parse_request, request_digest
                try:
                    request=parse_request(body); digest=request_digest(body)
                except Exception:
                    inventory_counts["invalid_request_contracts"]+=1
                else:
                    if request_identity_mismatch_fields(request,digest,record):
                        inventory_counts["request_identity_mismatches"]+=1
            continue
        if status in {"completed","failed"}:
            for label in ("gateway-request",MANUAL_REVIEW_LABEL):
                if label not in issue_labels:
                    continue
                try: api(token,"DELETE",f"/repos/{owner}/{name}/issues/{issue['number']}/labels/{label}")
                except QueueAPIError as exc:
                    if exc.status==404: mark_handled_http_error(exc,404)
                    else: summary.append(f"Issue #{issue['number']}: terminal queue label cleanup deferred.")
            continue
        actor=issue.get("user") or {}
        body=issue.get("body") or ""
        if str(actor.get("id"))!=str(record.get("actor_id")) or not body.startswith("gateway-request:v1"):
            quarantine_request(token,owner,name,repository,repository_id,issue,comment,record,comments,
                "SOURCE_IDENTITY_MISMATCH","requester identity or request envelope does not match the admitted queue record",manual_reviews)
            summary.append(f"Issue #{issue['number']}: source identity mismatch quarantined; automatic admission withheld.")
            note_due_not_selected(issue,record,"source identity mismatch; quarantined")
            continue
        from gateway.api_contract import parse_request, request_digest
        try: request=parse_request(body); digest=request_digest(body)
        except Exception:
            quarantine_request(token,owner,name,repository,repository_id,issue,comment,record,comments,
                "INVALID_REQUEST_CONTRACT","request body no longer satisfies the registered Gateway request contract",manual_reviews)
            summary.append(f"Issue #{issue['number']}: invalid request contract quarantined; automatic admission withheld.")
            note_due_not_selected(issue,record,"invalid request contract; quarantined")
            continue
        identity_mismatches=request_identity_mismatch_fields(request,digest,record)
        if identity_mismatches:
            existing_results=matching_results(comments,request.request_id)
            if existing_results:
                diagnosis={"status":"unresolved","reason_code":ReasonCode.REQUEST_IDENTITY_MISMATCH.value,
                    "reason":"A terminal result comment exists for the mismatched request identity; exact run correlation is required before closure.",
                    "retry_authorized":False}
            else:
                diagnosis=diagnose_read_only(request,record,None,read_public_target,identity_mismatches)
            if diagnosis.get("status")=="resolved" and publish_reconciliation_resolution(
                token,owner,name,repository,issue,comment,record,comments,diagnosis
            ):
                summary.append(f"Issue #{issue['number']}: pre-dispatch identity mismatch reconciled as {diagnosis.get('resolution')}; closed without target mutation or replay.")
                note_due_not_selected(issue,record,"pre-dispatch identity mismatch resolved; no target mutation")
                continue
            record["reconciliation_reason_code"]=diagnosis.get("reason_code",ReasonCode.REQUEST_IDENTITY_MISMATCH.value)
            record["reason"]=diagnosis.get("reason") or ("immutable admission identity differs in field(s): "+", ".join(identity_mismatches))
            quarantine_request(token,owner,name,repository,repository_id,issue,comment,record,comments,
                "REQUEST_IDENTITY_MISMATCH",record["reason"],manual_reviews)
            summary.append(f"Issue #{issue['number']}: request identity mismatch in {', '.join(identity_mismatches)}; automatic admission withheld.")
            note_due_not_selected(issue,record,"request identity or digest mismatch; quarantined")
            continue
        duplicate=seen_request_ids.get(request.request_id)
        idempotency_key=str(request.params.get("idempotency_key",""))
        idempotency_scope=idempotency_scope_for_request(request)
        if not duplicate and idempotency_scope is not None:
            duplicate=seen_idempotency.get(idempotency_scope)
        if duplicate and duplicate.get("issue_number")!=issue["number"]:
            if status=="queued":
                finalize_duplicate_request(token,owner,name,repository,issue,comment,record,int(duplicate["issue_number"]))
                summary.append(f"Issue #{issue['number']}: duplicate of Issue #{duplicate['issue_number']}; closed as not planned without target dispatch.")
                note_due_not_selected(issue,record,"duplicate request identity; no target dispatch")
            else:
                quarantine_request(token,owner,name,repository,repository_id,issue,comment,record,comments,
                    "DUPLICATE_WITH_POSSIBLE_EXECUTION","duplicate identity detected after an earlier request may already have been dispatched; automatic replay withheld",manual_reviews)
                summary.append(f"Issue #{issue['number']}: duplicate detected after possible dispatch; manual review required.")
            continue
        active_identity={"issue_number":issue["number"],"status":status}
        seen_request_ids.setdefault(request.request_id,active_identity)
        if idempotency_scope is not None:
            seen_idempotency.setdefault(idempotency_scope,active_identity)
        verified_result_comments=verified_result_comments_for_record(
            token,repository,record,comments,os.environ.get("GITHUB_SERVER_URL","https://github.com"),int(issue["number"])
        )
        reconciled=terminal_record(record,verified_result_comments)
        if reconciled is not None:
            if reconciled!=record:
                api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(reconciled)})
            if reconciled.get("status") in {"completed","failed"} and reconciled.get("terminal_result_comment_id"):
                try:
                    close_terminal_issue(token,owner,name,issue["number"],reconciled.get("terminal_status"),reconciled.get("terminal_result_payload"),issue_labels=issue.get("labels",[]))
                except QueueAPIError as exc:
                    summary.append(f"Issue #{issue['number']}: terminal result verified; Issue closure deferred ({exc.status}).")
                    continue
            if reconciled.get("status")=="manual_review":
                diagnosis_record=merge_reconciliation_context(record,reconciled)
                diagnosis=diagnose_read_only(
                    request,diagnosis_record,
                    {"status":reconciled.get("terminal_status",""),"payload":reconciled.get("terminal_result_payload") or {}},
                    read_public_target,
                )
                if diagnosis.get("status")=="resolved" and publish_reconciliation_resolution(
                    token,owner,name,repository,issue,comment,diagnosis_record,comments,diagnosis
                ):
                    summary.append(f"Issue #{issue['number']}: bounded read-only diagnosis resolved {diagnosis.get('resolution')}; no mutation replayed.")
                    note_due_not_selected(issue,record,"read-only reconciliation resolved; no replay")
                    continue
                reconciled["reconciliation_reason_code"]=diagnosis.get("reason_code",ReasonCode.UNKNOWN_MUTATION_OUTCOME.value)
                reconciled["reason"]=diagnosis.get("reason") or reconciled.get("reason","reconciliation remains unresolved")
                index_manual_review(token,owner,name,repository,repository_id,issue,reconciled,manual_reviews,comments=comments,diagnosis=diagnosis)
            elif reconciled.get("status") in {"completed","failed"}:
                for stale_label in (MANUAL_REVIEW_LABEL,LEGACY_MANUAL_REVIEW_LABEL,LEGACY_AWAITING_MERGE_LABEL):
                    if stale_label not in issue_labels:
                        continue
                    try: api(token,"DELETE",f"/repos/{owner}/{name}/issues/{issue['number']}/labels/{stale_label}")
                    except QueueAPIError as exc:
                        if exc.status==404: mark_handled_http_error(exc,404)
                        else: summary.append(f"Issue #{issue['number']}: reconciliation label cleanup deferred ({stale_label}).")
            summary.append(f"Issue #{issue['number']}: reconciled terminal Apply result ({reconciled.get('terminal_status','conflict')}).")
            note_due_not_selected(issue,record,"matching terminal result reconciled; no replay required")
            continue
        if scan_mode in {"manual_review","targeted_reconcile"}:
            if status=="queued":
                note_due_not_selected(issue,record,"manual-review scan is read-only; active queue scan owns admission")
            if should_run_manual_review_diagnosis(scan_mode,status):
                diagnosis=diagnose_read_only(request,record,record.get("terminal_result_payload"),read_public_target)
                if diagnosis.get("status")=="resolved" and publish_reconciliation_resolution(
                    token,owner,name,repository,issue,comment,record,comments,diagnosis
                ):
                    summary.append(f"Issue #{issue['number']}: bounded read-only diagnosis resolved {diagnosis.get('resolution')}; no Apply replay.")
                    note_due_not_selected(issue,record,"read-only reconciliation resolved; no replay")
                    continue
                record["reconciliation_reason_code"]=diagnosis.get("reason_code",ReasonCode.UNKNOWN_MUTATION_OUTCOME.value)
                record["reason"]=diagnosis.get("reason") or record.get("reason","reconciliation remains unresolved")
                index_manual_review(token,owner,name,repository,repository_id,issue,record,manual_reviews,comments=comments,diagnosis=diagnosis)
                summary.append(f"Issue #{issue['number']}: bounded reconciliation remains unresolved ({record['reconciliation_reason_code']}); Apply withheld.")
            else:
                summary.append(f"Issue #{issue['number']}: reconciliation label has a non-reconciliation queue state; Apply withheld.")
            continue
        if status=="queued" and issue.get("state")!="open":
            record["status"]="manual_review"
            record["reason"]="request Issue was closed before Apply admission; automatic dispatch was withheld"
            api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
            index_manual_review(token,owner,name,repository,repository_id,issue,record,manual_reviews,comments=comments)
            summary.append(f"Issue #{issue['number']}: closed before Apply admission; manual review required.")
            note_due_not_selected(issue,record,"source Issue closed before Apply admission")
            continue
        if scan_mode=="targeted_reconcile" and status=="queued":
            summary.append(f"Issue #{issue['number']}: targeted result reconciliation is read/reconcile-only; Apply admission remains with the scheduled queue scan.")
            note_due_not_selected(issue,record,"targeted reconciliation mode is read-only")
            continue
        if status=="dispatching":
            if scan_mode=="recovery_only":
                if recovery_dispatching_seen>=MAX_RECOVERY_DISPATCHING_RECORDS:
                    recovery_dispatching_deferred+=1
                    continue
                recovery_dispatching_seen+=1
            if scan_mode!="inventory_only":
                active_candidate=admission_candidate_record(request,record,issue,now,active=True)
                if active_candidate is not None:
                    if len(shadow_active_requests)<MAX_ADMISSION_SHADOW_CANDIDATES:
                        shadow_active_requests.append(active_candidate)
                    else:
                        shadow_active_requests_truncated=True
            if scan_mode not in {"recovery_only","targeted_reconcile","all"}:
                summary.append("Dispatching state is owned by the recovery-only scanner; active queue admission skipped it.")
                continue
            try: expired=not isinstance(record.get("lease_until"),str) or epoch(record["lease_until"])<=now
            except (ValueError,OverflowError): expired=True
            run=None
            if record.get("dispatch_authorized") is False:
                run=inspect_queue_run(token,repository,str(record.get("queue_run_id","")))
                if isinstance(run,dict) and run.get("status")=="completed":
                    apply_runs,inventory_complete=apply_runs_for_record(token,repository,repository_id,run,record)
                    action=recovery_dispatch_action(record,run,apply_runs,inventory_complete)
                    if action=="requeue":
                        updated=requeue_failed_dispatch(record,now)
                        api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(updated)})
                        summary.append(f"Issue #{issue['number']}: failed queue dispatch had no accepted Apply child run; safely requeued for a new attempt.")
                        continue
                    if action=="extend":
                        record["lease_until"]=(datetime.now(timezone.utc)+timedelta(minutes=20)).replace(microsecond=0).isoformat().replace("+00:00","Z")
                        record["reason"]="an exact Apply child run is still active; lease extended without replay"
                        api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
                        summary.append(f"Issue #{issue['number']}: exact Apply child run is active; lease extended.")
                        continue
                    if expired:
                        conclusion=run.get("conclusion") or run.get("status") or "unavailable"
                        record["status"]="manual_review"
                        record["reason"]=f"queue run {record.get('queue_run_id','unknown')} ended ({conclusion}) but exact Apply-run inventory was incomplete or ambiguous; automatic replay was withheld"
                        api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
                        index_manual_review(token,owner,name,repository,repository_id,issue,record,manual_reviews)
                        summary.append(f"Issue #{issue['number']}: failed dispatch could not be safely retried ({conclusion}); manual review required.")
                    continue
            if expired:
                if run is None:
                    run=inspect_queue_run(token,repository,str(record.get("queue_run_id","")))
                if lease_run_action(run)=="extend":
                    record["lease_until"]=(datetime.now(timezone.utc)+timedelta(minutes=20)).replace(microsecond=0).isoformat().replace("+00:00","Z")
                    record["reason"]="queue workflow run is still active; lease extended without replay"
                    api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
                    summary.append(f"Issue #{issue['number']}: correlated queue run is still active; lease extended.")
                else:
                    conclusion=(run or {}).get("conclusion") or (run or {}).get("status") or "unavailable"
                    record["status"]="manual_review"
                    record["reason"]=f"queue run {record.get('queue_run_id','unknown')} ended or could not be verified ({conclusion}) without a matching terminal result; automatic replay was withheld"
                    api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
                    index_manual_review(token,owner,name,repository,repository_id,issue,record,manual_reviews)
                    summary.append(f"Issue #{issue['number']}: Apply outcome remains ambiguous ({conclusion}); manual review required, no replay.")
            continue
        if scan_mode=="recovery_only":
            summary.append("Recovery-only scan skipped non-dispatching state " + str(status) + "; no Apply admission.")
            note_due_not_selected(issue,record,"recovery_only is read/reconcile-only; active queue scan owns admission")
            continue
        if status!="queued":
            if status=="manual_review":
                if should_archive_closed_manual_review(issue,status,issue_labels,scan_mode):
                    try:
                        for stale_label in (MANUAL_REVIEW_LABEL,LEGACY_MANUAL_REVIEW_LABEL,LEGACY_AWAITING_MERGE_LABEL):
                            if stale_label not in issue_labels:
                                continue
                            api(token,"DELETE",f"/repos/{owner}/{name}/issues/{issue['number']}/labels/{stale_label}")
                        summary.append(f"Issue #{issue['number']}: closed reconciliation record archived from the active index; historical marker retained.")
                    except QueueAPIError as exc:
                        if exc.status==404: mark_handled_http_error(exc,404)
                        else: summary.append(f"Issue #{issue['number']}: closed manual-review index cleanup deferred.")
                    continue
                index_manual_review(token,owner,name,repository,repository_id,issue,record,manual_reviews)
                summary.append(f"Issue #{issue['number']}: queue status manual_review; owner and 60-minute deadline are recorded; read-only reconciliation only.")
            continue
        if not dispatch_is_authorized(record):
            summary.append(f"Issue #{issue['number']}: queue record is in manual review or is not authorized for dispatch; skipped.")
            note_due_not_selected(issue,record,"dispatch authorization is absent or withdrawn")
            continue
        try:
            if not isinstance(record.get("retry_at"),str) or epoch(record["retry_at"])>now:
                summary.append(f"Issue #{issue['number']}: request is not due yet; skipped.")
                note_due_not_selected(issue,record,"retry time is in the future",due=False)
                continue
        except (ValueError,OverflowError):
            quarantine_request(token,owner,name,repository,repository_id,issue,comment,record,comments,
                "INVALID_RETRY_TIMESTAMP","queue retry timestamp is malformed; automatic admission withheld",manual_reviews)
            summary.append(f"Issue #{issue['number']}: invalid retry timestamp quarantined for manual review.")
            note_due_not_selected(issue,record,"retry timestamp is invalid",due=False)
            continue
        slot_disposition=queue_batch_slot_disposition(len(ready),None,request.repository)
        if slot_disposition=="batch_limit":
            note_due_not_selected(issue,record,"maximum batch size reached; deferred to next queue drain",due=True)
            summary.append(f"Issue #{issue['number']}: due request deferred because the current batch is full.")
            continue
        batch_authorization=None
        if request.operation=="rest.refs.delete":
            try:
                batch_authorization=validate_batch_authorization(token,owner,name,request,actor)
            except Exception as exc:
                reason=" ".join(str(exc).split())[:500]
                quarantine_request(token,owner,name,repository,repository_id,issue,comment,record,comments,
                    "BATCH_AUTHORIZATION_INVALID",reason,manual_reviews)
                summary.append(f"Issue #{issue['number']}: GH-005 batch authorization rejected; no Apply dispatch. {reason}")
                note_due_not_selected(issue,record,"GH-005 batch authorization rejected; no Apply dispatch")
                continue
        with tempfile.TemporaryDirectory(prefix="gateway-queue-") as tmp:
            body_file=Path(tmp)/"request.txt"; output_file=Path(tmp)/"outputs.txt"; body_file.write_text(body,encoding="utf-8")
            env=validation_environment(token); env["GITHUB_OUTPUT"]=str(output_file)
            validation=subprocess.run([sys.executable,"-m","gateway.api_cli","validate","--body-file",str(body_file),"--actor-id",str(actor.get("id")),"--actor-login",str(actor.get("login","")),"--expected-digest",digest],env=env,capture_output=True,text=True)
            if validation.returncode:
                detail=" ".join(validation.stderr.split())[:240]
                summary.append(f"Issue #{issue['number']}: actor or contract validation failed; skipped. {detail}")
                note_due_not_selected(issue,record,"actor or request contract validation failed")
                continue
            visibility=subprocess.run([sys.executable,"scripts/check_target_visibility.py","--body-file",str(body_file),"--actor-id",str(actor.get("id"))],env=env,capture_output=True,text=True)
            if visibility.returncode:
                detail=" ".join(visibility.stderr.split())[:160]
                summary.append(f"Issue #{issue['number']}: target visibility check failed; skipped. {detail}")
                note_due_not_selected(issue,record,"target visibility validation failed")
                continue
        initial_dispatch,attempt=queue_attempt_state(record)
        if not initial_dispatch and attempt>=6:
            record["status"]="manual_review"
            record["reason"]="maximum automatic rate-limit retry count reached"
            api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
            index_manual_review(token,owner,name,repository,repository_id,issue,record,manual_reviews)
            summary.append(f"Issue #{issue['number']}: maximum retry count reached; manual review required.")
            note_due_not_selected(issue,record,"maximum automatic retry count reached")
            continue
        try:
            admitted_sha=admitted_gateway_revision(record)
        except ValueError:
            record["status"]="manual_review"
            record["reason"]="queue record lacks the immutable Gateway SHA captured at admission; execution was withheld"
            api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
            index_manual_review(token,owner,name,repository,repository_id,issue,record,manual_reviews)
            summary.append(f"Issue #{issue['number']}: admitted Gateway revision is missing or invalid; manual review required.")
            note_due_not_selected(issue,record,"immutable admitted Gateway SHA is missing or invalid")
            continue
        shadow_candidate=admission_candidate_record(request,record,issue,now)
        if shadow_candidate is not None:
            if len(shadow_requests)<MAX_ADMISSION_SHADOW_CANDIDATES:
                shadow_requests.append(shadow_candidate)
            else:
                shadow_requests_truncated=True
        slot_disposition=queue_batch_slot_disposition(len(ready),ready_repositories,request.repository)
        if slot_disposition=="target_serialization":
            summary.append(f"Issue #{issue['number']}: another request for this target is already in the batch; deferred to the next drain.")
            note_due_not_selected(issue,record,"another request for this target is already in the current batch")
            continue
        queue_run_id=os.environ.get("GITHUB_RUN_ID","")
        queue_run_url=(os.environ.get("GITHUB_SERVER_URL","https://github.com")+"/"+repository+"/actions/runs/"+queue_run_id) if queue_run_id.isdigit() else ""
        lease_minutes=lease_minutes_for_parallel_batch()
        record.update(status="dispatching",dispatch_authorized=False,attempt=attempt+1,execution_gateway_sha=current_sha,
            queue_run_id=queue_run_id,queue_run_url=queue_run_url,lease_minutes=lease_minutes,
            lease_until=(datetime.now(timezone.utc)+timedelta(minutes=lease_minutes)).replace(microsecond=0).isoformat().replace("+00:00","Z"))
        if batch_authorization is not None:
            if batch_authorization.get("authorization_type") == "owner_standing_policy":
                record["owner_standing_authorization"] = batch_authorization
            else:
                record["batch_authorization"]=batch_authorization
        api(token,"PATCH",f"/repos/{owner}/{name}/issues/comments/{comment['id']}",{"body":render(record)})
        ready.append({"issue_number":str(issue["number"]),"issue_labels":[label.get("name") for label in issue.get("labels",[]) if isinstance(label,dict) and isinstance(label.get("name"),str)],"request_id":request.request_id,"request_digest":digest,"actor_id":str(actor["id"]),"repository":request.repository,"idempotency_key":str(request.params.get("idempotency_key","")),"operation":request.operation,"queue_attempt":str(record["attempt"]),"queue_run_id":queue_run_id,"preview_run_url":record.get("preview_run",""),"gateway_sha":admitted_sha,"self_dispatches_inbox":is_serialized_inbox_self_dispatch(request,repository)})
        try: selected_wait_seconds.append(max(0,now-epoch(str(issue.get("created_at","")))))
        except (ValueError,OverflowError): pass
        summary.append(f"Issue #{issue['number']}: scheduled Apply attempt {record['attempt']} with {lease_minutes}-minute lease.")
    if scan_mode=="recovery_only" and not recovery_inventory_complete:
        summary.append("Recovery-only reconciliation inventory reached its per-run page/record bound; unobserved queue records are explicitly deferred to the next scheduled run. No Apply admission occurred.")
    if recovery_dispatching_deferred:
        summary.append(f"Recovery-only reconciliation deferred {recovery_dispatching_deferred} additional dispatching records after the {MAX_RECOVERY_DISPATCHING_RECORDS}-record per-run limit; no replay occurred.")
    if scan_mode=="inventory_only":
        completeness="complete" if inventory_index_meta and inventory_index_meta["complete"] else "bounded partial"
        truncated=", ".join(inventory_index_meta["truncated_indexes"]) if inventory_index_meta else "unknown"
        summary.append("Read-only inventory completed ("+completeness+"); truncated indexes: "+(truncated or "none")+". No queue records were leased, dispatched, or modified.")
        if ready or METRICS["api_writes"]!=0:
            raise RuntimeError("inventory_only must not schedule requests or perform API writes")
    write_output(ready)
    candidate_path=os.environ.get("GATEWAY_ADMISSION_CANDIDATES_FILE","")
    if candidate_path and scan_mode in {"all","active_queue"}:
        candidate_snapshot={
            "schema_version":1,
            "observed_at_epoch":now,
            "active_requests":shadow_active_requests,
            "requests":shadow_requests,
            "active_requests_truncated":shadow_active_requests_truncated,
            "requests_truncated":shadow_requests_truncated,
        }
        Path(candidate_path).write_text(
            json.dumps(candidate_snapshot,sort_keys=True,separators=(",",":"))+"\n",
            encoding="utf-8",
        )
    deferred_ids=[item["request_id"] for item in due_not_selected if item.get("request_id")]
    output_path=os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path,"a",encoding="utf-8") as output:
            output.write("deferred_request_ids="+json.dumps(deferred_ids,separators=(",",":"))+"\\n")
    for line in summary:
        print(line)
    oldest_wait=max(selected_wait_seconds,default=0)
    oldest_queued_age=max(queued_age_seconds,default=0)
    oldest_due_queue_age=max(due_queue_age_seconds,default=0)
    same_group_self_dispatch=any(item.get("self_dispatches_inbox") is True for item in ready)
    next_scan={"trigger":"same_group_dispatch_already_pending" if same_group_self_dispatch else "queue_continuation_after_apply" if ready else "scheduled_queue_scan",
        "continuation_dispatch_expected":bool(ready) and not same_group_self_dispatch,
        "scheduled_fallback_at":next_scheduled_queue_scan(now)}
    runner_state=runner_state_snapshot()
    queue_group="gateway-inbox-manual-review-state-reconciliation" if scan_mode=="orphan_reconcile" else "gateway-inbox-state-reconciliation"
    concurrency_state={"queue_group":queue_group,
        "recovery_group":"gateway-inbox-lease-recovery","cancel_in_progress":False,
        "workflow_runs":queue_workflow_state(
            token,owner,name,int(time.time()),include_inventory=scan_mode!="active_queue"
        )}
    elapsed_ms=int((time.monotonic()-scan_started)*1000)
    lag_warning=queue_lag_warning(oldest_queued_age)
    metrics={**METRICS,**mutation_evidence_summary(MUTATION_EVIDENCE),
        "scan_mode":scan_mode,"scan_elapsed_ms":elapsed_ms,"issues_scanned":len(issues),
        "requests_selected":len(ready),"batch_limit":queue_max_batch(),
        "queued_requests_seen":queued_requests_seen,"due_requests_seen":due_requests_seen,
        "oldest_selected_wait_seconds":oldest_wait,"oldest_queued_age_seconds":oldest_queued_age,
        "queue_lag_warning":lag_warning,
        "oldest_due_queue_age_seconds":oldest_due_queue_age,
        "due_requests_not_selected":due_not_selected,
        "due_requests_not_selected_omitted":max(0,due_requests_seen-len(ready)-len(due_not_selected)),
        "next_scan":next_scan,"runner_state":runner_state,"concurrency_state":concurrency_state,
        "manual_review_count":inventory_counts["manual_review"] if scan_mode=="inventory_only" else len(manual_reviews),
        "inventory_counts":inventory_counts if scan_mode=="inventory_only" else {},
        "inventory_complete":inventory_index_meta["complete"] if inventory_index_meta else None,
        "inventory_truncated_indexes":inventory_index_meta["truncated_indexes"] if inventory_index_meta else [],
        "recovery_inventory_complete":recovery_inventory_complete if scan_mode=="recovery_only" else None,
        "recovery_dispatching_records_seen":recovery_dispatching_seen if scan_mode=="recovery_only" else 0,
        "recovery_dispatching_records_deferred":recovery_dispatching_deferred if scan_mode=="recovery_only" else 0}
    manual_review_ages=METRICS["manual_review_age_seconds"]
    preventable_false_positives=(
        METRICS["reconciliation_resolution_counts"].get("no_reachable_change",0)
        +METRICS["reconciliation_resolution_counts"].get("no_target_mutation",0)
        +METRICS["reconciliation_resolution_counts"].get("semantic_postcondition_verified",0)
    )
    legitimate_unresolved=sum(METRICS["reconciliation_unresolved_reason_counts"].values())
    reconciliation_metrics={
        "manual_review_by_reason":dict(METRICS["reconciliation_reason_counts"]),
        "unresolved_manual_review_by_reason":dict(METRICS["reconciliation_unresolved_reason_counts"]),
        "resolution_outcomes":dict(METRICS["reconciliation_resolution_counts"]),
        "manual_review_count":len(manual_reviews),
        "oldest_manual_review_age_seconds":max(manual_review_ages,default=0),
        "average_manual_review_age_seconds":round(sum(manual_review_ages)/len(manual_review_ages),2) if manual_review_ages else 0,
        "preventable_false_positive_count":preventable_false_positives,
        "legitimate_unresolved_count":legitimate_unresolved,
        "preventable_manual_review_false_positive_rate":(
            round(preventable_false_positives/(preventable_false_positives+legitimate_unresolved),4)
            if preventable_false_positives+legitimate_unresolved else 0
        ),
    }
    target=os.environ.get("GITHUB_STEP_SUMMARY")
    if target and scan_mode=="inventory_only":
        report=["# Gateway queue read-only inventory","",
            "- Read-only mode: no queue leases, Apply dispatches, marker edits, label edits, or Issue closures.",
            f"- Indexed Issues: {len(issues)}",f"- Queue records: {inventory_counts['records']}",
            f"- Inventory completeness: {'complete' if inventory_index_meta and inventory_index_meta['complete'] else 'bounded partial'}",
            f"- Truncated indexes: {', '.join(inventory_index_meta['truncated_indexes']) if inventory_index_meta and inventory_index_meta['truncated_indexes'] else 'none'}",
            f"- Manual-review index Issues (unique, bounded): {inventory_counts['manual_review_indexed_issues']}",
            f"- Index bounds: {MAX_INVENTORY_PAGES} pages / {MAX_INVENTORY_ISSUES} records per index; {MAX_INVENTORY_TOTAL_ISSUES} combined unique Issues",
            f"- Status counts: queued={inventory_counts['queued']}, dispatching={inventory_counts['dispatching']}, manual_review={inventory_counts['manual_review']}, completed={inventory_counts['completed']}, failed={inventory_counts['failed']}, other={inventory_counts['other_status']}",
            f"- Malformed markers: {inventory_counts['malformed_markers']}",f"- Unmarked request Issues: {inventory_counts['unmarked_gateway_issues']}",
            f"- Result-comment candidates: {inventory_counts['result_comment_candidates']}",
            f"- Identity mismatches: source={inventory_counts['source_identity_mismatches']}, request={inventory_counts['request_identity_mismatches']}, invalid_contract={inventory_counts['invalid_request_contracts']}",
            f"- API calls: {METRICS['api_calls']} (reads {METRICS['api_reads']}, writes {METRICS['api_writes']})",
            f"- REST comment pages: {METRICS['comments_pages']}",f"- GraphQL comment batches: {METRICS['graphql_comment_batches']}",
            f"- GraphQL comment point cost: {METRICS['graphql_comment_cost']}",f"- Rate-limit responses: {METRICS['rate_limit_responses']}",
            "", "No source Issue or target repository was modified."]
        write_queue_step_summary(report)
    if lag_warning:
        print(f"::warning title=Gateway Apply queue lag::{lag_warning}")
    if target and scan_mode!="inventory_only":
        report=["# Gateway queue drain","",*(("- "+x) for x in summary), "",*queue_lag_summary_lines(lag_warning),
            f"- Scanned Issues: {len(issues)}",f"- Selected requests: {len(ready)} / {queue_max_batch()}",
            f"- Dispatch worker limit: {METRICS['dispatch_max_workers']}",
            f"- Queued requests seen: {queued_requests_seen}; due requests seen: {due_requests_seen}",
            f"- Oldest selected wait (seconds): {oldest_wait}",
            f"- Oldest queued request age (seconds): {oldest_queued_age}",
            f"- Oldest due queued age (seconds): {oldest_due_queue_age}",
            f"- Next scan trigger: {next_scan['trigger']}; scheduled fallback (UTC): {next_scan['scheduled_fallback_at']}",
            f"- Continuation dispatch expected: {next_scan['continuation_dispatch_expected']}",
            f"- Runner: {runner_state['runner_name'] or 'unknown'} / {runner_state['runner_os'] or 'unknown'}; job={runner_state['github_job'] or 'unknown'}; run={runner_state['github_run_id'] or 'unknown'}",
            f"- Queue concurrency: {concurrency_state['queue_group']} (cancel-in-progress=false); recovery={concurrency_state['recovery_group']}",
            f"- Queue/recovery workflow runs: {json.dumps({key:concurrency_state['workflow_runs'][key] for key in ('queue','recovery')},sort_keys=True)}",
            *repository_queued_run_report(concurrency_state["workflow_runs"].get("repository_queued_runs",{})),
            "", "## Due requests not selected", "",
            "| Issue | Reason | Retry at (UTC) |", "|---|---|---|",
            *( [f"| [Issue #{item['issue_number']}](https://github.com/{repository}/issues/{item['issue_number']}) | {item['reason']} | {item.get('retry_at','')} |" for item in due_not_selected] if due_not_selected else ["| — | No due requests were left unselected. | — |"]),
            f"- Omitted due-request decisions (report cap): {metrics['due_requests_not_selected_omitted']}",
            f"- Scan elapsed (ms): {elapsed_ms}",
            f"- API calls: {METRICS['api_calls']} (reads {METRICS['api_reads']}, writes {METRICS['api_writes']})",
            f"- Issue pages: {METRICS['issues_pages']}",f"- REST comment pages: {METRICS['comments_pages']}",
            f"- GraphQL comment batches: {METRICS['graphql_comment_batches']}",
            f"- GraphQL comment point cost: {METRICS['graphql_comment_cost']}",
            f"- GraphQL comment fallback Issues: {METRICS['graphql_comment_fallback_issues']}",
            f"- GraphQL windows missing a trusted queue marker: {METRICS['graphql_comment_marker_fallback_issues']}",
            f"- Actions run lookups: {METRICS['actions_run_lookups']}",
            f"- HTTP error responses: {METRICS['http_error_responses']}",f"- Handled expected HTTP errors: {METRICS['handled_http_errors']}",f"- Unhandled API errors: {max(0,METRICS['api_errors']-METRICS['handled_http_errors'])}",f"- Transport errors: {METRICS['transport_errors']}",f"- Rate-limit responses: {METRICS['rate_limit_responses']}",
            "", "## Reconciliation metrics", "",
            f"- Manual-review reasons: `{json.dumps(reconciliation_metrics['manual_review_by_reason'],sort_keys=True)}`",
            f"- Resolution outcomes: `{json.dumps(reconciliation_metrics['resolution_outcomes'],sort_keys=True)}`",
            f"- Oldest manual-review age (seconds): {reconciliation_metrics['oldest_manual_review_age_seconds']}",
            f"- Preventable manual-review false-positive rate: {reconciliation_metrics['preventable_manual_review_false_positive_rate']}",
            "", "## Manual review queue", "",
            *(["Manual-review records are reconciled by the dedicated event-driven and scheduled workflow."]
              if scan_mode=="active_queue" else
              ["Targeted result event only; no Apply admission is performed."]
              if scan_mode=="targeted_reconcile" else
              ["Closed terminal-result recovery only; no Apply admission is performed."]
              if scan_mode=="terminal_recovery" else manual_review_report(manual_reviews))]
        Path(target).write_text("\n".join(report)+"\n",encoding="utf-8")
    print(f"Queue wake-up: next_scan={next_scan['trigger']} scheduled_fallback_at={next_scan['scheduled_fallback_at']} due_not_selected={len(due_not_selected)} oldest_queued_age_seconds={oldest_queued_age} runner={runner_state['runner_name']} job={runner_state['github_job']} queue_group={concurrency_state['queue_group']} recovery_group={concurrency_state['recovery_group']} workflow_run_state={json.dumps({key:concurrency_state['workflow_runs'][key] for key in ('queue','recovery')},sort_keys=True)} repository_queued_runs={concurrency_state['workflow_runs'].get('repository_queued_runs',{}).get('observed_runs',0)}/{concurrency_state['workflow_runs'].get('repository_queued_runs',{}).get('total_count')} oldest_run_age_seconds={concurrency_state['workflow_runs'].get('repository_queued_runs',{}).get('oldest_queued_age_seconds')}")
    print(f"Queue scan metrics: mode={scan_mode} elapsed_ms={elapsed_ms} scanned={len(issues)} selected={len(ready)} batch_limit={queue_max_batch()} dispatch_max_workers={METRICS['dispatch_max_workers']} api_calls={METRICS['api_calls']} api_reads={METRICS['api_reads']} api_writes={METRICS['api_writes']} comments_pages={METRICS['comments_pages']} graphql_comment_batches={METRICS['graphql_comment_batches']} graphql_comment_cost={METRICS['graphql_comment_cost']} graphql_comment_fallback_issues={METRICS['graphql_comment_fallback_issues']} graphql_comment_marker_fallback_issues={METRICS['graphql_comment_marker_fallback_issues']} actions_run_lookups={METRICS['actions_run_lookups']} http_error_responses={METRICS['http_error_responses']} handled_http_errors={METRICS['handled_http_errors']} unhandled_api_errors={max(0,METRICS['api_errors']-METRICS['handled_http_errors'])} transport_errors={METRICS['transport_errors']} rate_limit_responses={METRICS['rate_limit_responses']} manual_review={inventory_counts['manual_review'] if scan_mode=='inventory_only' else len(manual_reviews)}")
    result={"scheduled":len(ready),"scanned":len(issues),"batch_limit":queue_max_batch(),
        "dispatch_max_workers":dispatch_max_workers(),
        "oldest_selected_wait_seconds":oldest_wait,"oldest_queued_age_seconds":oldest_queued_age,
        "due_requests_not_selected":due_not_selected,"next_scan":next_scan,
        "runner_state":runner_state,"concurrency_state":concurrency_state,
        "metrics":metrics,"reconciliation_metrics":reconciliation_metrics,"manual_review":manual_reviews,
        "inventory":inventory_counts if scan_mode=="inventory_only" else None,
        "inventory_index":inventory_index_meta if scan_mode=="inventory_only" else None}
    if scan_mode=="inventory_only":
        output_path=os.environ.get("QUEUE_INVENTORY_OUTPUT","")
        if output_path:
            Path(output_path).write_text(json.dumps(result,sort_keys=True)+"\n",encoding="utf-8")
    print(json.dumps(result,sort_keys=True)); return 0
def handle_queue_api_error(exc: QueueAPIError) -> int:
    from gateway.rate_limit import is_rate_limit_response, safe_github_diagnostic_headers, retry_at_iso

    headers = safe_github_diagnostic_headers(exc.headers)
    limited = is_rate_limit_response(exc.status, exc.headers, exc.message)
    retry_at = retry_at_iso(headers) if limited else ""
    payload = {
        "category": "RATE_LIMITED" if limited else "API_ERROR",
        "http_status": exc.status,
        "headers": headers,
        "retry_at": retry_at,
        **mutation_evidence_summary(MUTATION_EVIDENCE),
    }
    print(json.dumps(payload, sort_keys=True), file=sys.stderr)
    if limited:
        write_output([])
        write_queue_step_summary([
            "### Gateway queue scan deferred by explicit GitHub rate limit",
            f"- HTTP status: {exc.status}",
            f"- Retry at (UTC): {retry_at}",
            f"- Available response headers: `{json.dumps(headers, sort_keys=True)}`",
            "- No Apply dispatch was authorized by this scan.",
            "- Durable queue records remain recoverable by the scheduled scanner.",
        ])
        output_path = os.environ.get("GITHUB_OUTPUT")
        if output_path:
            with open(output_path, "a", encoding="utf-8") as output:
                output.write("rate_limit_deferred=true\n")
                output.write(f"rate_limit_http_status={exc.status}\n")
                output.write(f"rate_limit_retry_at={retry_at}\n")
                output.write("rate_limit_headers_json=" + json.dumps(
                    headers, sort_keys=True, separators=(",", ":")
                ) + "\n")
    return 0 if limited else 1


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except QueueAPIError as exc:
        raise SystemExit(handle_queue_api_error(exc))
