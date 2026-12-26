"""Consume an exact OpenStrategist preflight artifact and persist its result via a PR."""
from __future__ import annotations
import hashlib, json, os, re, subprocess, sys, tempfile, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TARGET = "mojtaba-arvin/openstrategist"
TARGET_ID = 1484734686
OWNER_ID = 6056661
OWNER_LOGIN = "mojtaba-arvin"
PREFLIGHT = ".github/workflows/execution-controller.yml"
DOWNSTREAM = ".github/workflows/openstrategist-evidence-processing.yml"
DOWNSTREAM_ID = "openstrategist-evidence-processing.yml"
COLLECTOR = ".github/workflows/collect-github-evidence.yml"
COLLECTOR_ID = "collect-github-evidence.yml"
OBSERVER = ".github/workflows/execution-outcome-observation.yml"
OBSERVER_ID = "execution-outcome-observation.yml"
MAX_ARTIFACT_BYTES = 2_000_000
PR_MERGE_TIMEOUT_SECONDS = 2_700
COLLECTOR_RUN_TIMEOUT_SECONDS = 1_260
DOWNSTREAM_TIMEOUT_MARGIN_SECONDS = 60
OBSERVER_RUN_TIMEOUT_SECONDS = 1_260

class ConsumerError(RuntimeError):
    pass

def need(ok: bool, code: str) -> None:
    if not ok:
        raise ConsumerError(code)


def execution_record_timestamp(target_run: dict[str, Any] | None, fallback: str) -> str:
    """Use the downstream dispatch's creation time so its run-start evidence is post-action."""
    if target_run is None:
        return fallback
    value = target_run.get("created_at")
    need(isinstance(value, str) and bool(value), "downstream_created_at_missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ConsumerError("downstream_created_at_invalid") from None
    need(parsed.tzinfo is not None, "downstream_created_at_invalid")
    return value

def gh(
    args: list[str],
    cwd: Path | None = None,
    payload: dict[str, Any] | None = None,
    *,
    allow_empty: bool = False,
) -> Any:
    command = ["gh", "api", *args]
    stdin = None
    if payload is not None:
        command += ["--input", "-"]
        stdin = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    result = subprocess.run(command, cwd=cwd, input=stdin, text=True, capture_output=True,
                            env=os.environ.copy(), check=False)
    if result.returncode:
        raise ConsumerError("github_api_failed:" + " ".join(args[:2]))
    output = result.stdout.strip()
    if not output:
        if allow_empty:
            return None
        raise ConsumerError("github_api_empty_response")
    try:
        return json.loads(output)
    except json.JSONDecodeError:
        raise ConsumerError("github_api_invalid_json") from None

def cli(args: list[str], cwd: Path | None = None, timeout: int = 120) -> str:
    result = subprocess.run(["gh", *args], cwd=cwd, text=True, capture_output=True,
                            env=os.environ.copy(), check=False, timeout=timeout)
    if result.returncode:
        raise ConsumerError("github_cli_failed:" + " ".join(args[:3]))
    return result.stdout.strip()

def validate_plan(plan: dict[str, Any], request: dict[str, Any] | None,
                  expected_request_id: str, expected_head_sha: str) -> str:
    need(plan.get("schema_version") == "1.1", "unsupported_plan_schema")
    need(re.fullmatch(r"execution:sha256:[0-9a-f]{64}", str(plan.get("execution_id", ""))) is not None,
         "invalid_execution_id")
    repo, actor, audit = plan.get("repository") or {}, plan.get("actor") or {}, plan.get("audit") or {}
    need(repo.get("id") == TARGET_ID and repo.get("full_name") == TARGET and repo.get("owner_id") == OWNER_ID,
         "preflight_repository_identity_mismatch")
    need(actor.get("id") == OWNER_ID and actor.get("login") == OWNER_LOGIN, "preflight_actor_mismatch")
    need(plan.get("action") == "workflow.dispatch" and plan.get("base_sha") == expected_head_sha,
         "preflight_action_or_sha_mismatch")
    need(audit.get("gateway_request_id") == expected_request_id, "preflight_request_id_mismatch")
    need(audit.get("repository_id") == TARGET_ID, "preflight_audit_repository_mismatch")
    if plan.get("disposition") == "denied":
        need((plan.get("decision") or {}).get("allowed") is False, "denied_plan_allowed")
        need(plan.get("route") == "none" and plan.get("gateway_request") is None and request is None,
             "denied_plan_contains_dispatch")
        return "denied"
    need(plan.get("disposition") == "authorized_pending_execution", "unsupported_plan_disposition")
    need(isinstance(plan.get("decision_id"), str) and bool(plan["decision_id"]), "missing_decision_id")
    need((plan.get("decision") or {}).get("allowed") is True and plan.get("route") == "gateway",
         "authorized_plan_invalid")
    need(isinstance(request, dict), "authorized_plan_request_missing")
    need(request.get("execution_id") == plan.get("execution_id"), "request_execution_id_mismatch")
    need(request.get("plan_sha256") == plan.get("_plan_sha256"), "request_plan_digest_mismatch")
    payload = request.get("request")
    need(payload == plan.get("gateway_request"), "request_payload_mismatch")
    need(payload.get("operation") == "workflow.dispatch"
         and (payload.get("target") or {}).get("repository") == TARGET, "downstream_target_mismatch")
    params = payload.get("params") or {}
    workflow = params.get("workflow")
    need(workflow in {DOWNSTREAM, COLLECTOR} and params.get("ref") == "main"
         and params.get("request_id_input") == "gateway_request_id", "downstream_workflow_not_allowlisted")
    inputs = params.get("inputs") or {}
    if workflow == DOWNSTREAM:
        need(set(inputs) == {"process_repository_corpus","persist_ledger","persist_decision_proposals","verification_nonce"},
             "downstream_input_allowlist_mismatch")
        need(inputs.get("process_repository_corpus") == "true"
             and inputs.get("persist_ledger") == "false"
             and inputs.get("persist_decision_proposals") == "false", "downstream_persistence_forbidden")
        need(re.fullmatch(r"[A-Za-z0-9._-]{1,64}", str(inputs.get("verification_nonce",""))) is not None,
             "invalid_verification_nonce")
    else:
        need(set(inputs) == {"mapping_path","max_pages_per_endpoint"},
             "collector_input_allowlist_mismatch")
        need(inputs.get("mapping_path") == "data/projects/collector-map.json",
             "collector_mapping_path_not_allowlisted")
        try:
            page_limit = int(inputs.get("max_pages_per_endpoint", ""))
        except (TypeError, ValueError):
            page_limit = 0
        need(1 <= page_limit <= 10, "collector_page_limit_invalid")
    need(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}", str(payload.get("request_id",""))) is not None,
         "invalid_downstream_request_id")
    return "authorized"

def downstream_run_timeout_seconds(cwd: Path) -> int:
    """Derive the wait budget from the target processing job's declared timeout."""
    workflow_path = cwd / DOWNSTREAM
    need(workflow_path.is_file(), "downstream_workflow_definition_missing")
    content = workflow_path.read_text(encoding="utf-8")
    process_job = re.search(
        r"(?ms)^  process:\\s*\\n(.*?)(?=^  [A-Za-z0-9_-]+:\\s*$|\\Z)",
        content,
    )
    need(process_job is not None, "downstream_process_job_missing")
    timeout_match = re.search(
        r"(?m)^\\s+timeout-minutes:\\s*([1-9][0-9]*)\\s*$",
        process_job.group(1),
    )
    need(timeout_match is not None, "downstream_workflow_timeout_missing")
    minutes = int(timeout_match.group(1))
    need(1 <= minutes <= 360, "downstream_workflow_timeout_invalid")
    return minutes * 60 + DOWNSTREAM_TIMEOUT_MARGIN_SECONDS


def wait_run(workflow: str, request_id: str, sha: str, cwd: Path, timeout: int | None = None) -> dict[str, Any]:
    if timeout is None:
        timeout = (
            COLLECTOR_RUN_TIMEOUT_SECONDS
            if workflow == COLLECTOR
            else downstream_run_timeout_seconds(cwd)
        )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        workflow_id = {DOWNSTREAM: DOWNSTREAM_ID, COLLECTOR: COLLECTOR_ID}.get(workflow)
        need(workflow_id is not None, "downstream_workflow_not_allowlisted")
        data = gh([f"repos/{TARGET}/actions/workflows/{workflow_id}/runs?event=workflow_dispatch&branch=main&per_page=100"], cwd)
        runs = data.get("workflow_runs") if isinstance(data, dict) else None
        need(isinstance(runs, list), "workflow_run_inventory_invalid")
        found = [r for r in runs if r.get("path","").split("@",1)[0] == workflow
                 and r.get("event") == "workflow_dispatch" and r.get("head_branch") == "main"
                 and r.get("head_sha") == sha and request_id in str(r.get("display_title") or r.get("name") or "")]
        need(len(found) <= 1, "ambiguous_workflow_run")
        if found and found[0].get("status") == "completed":
            return found[0]
        time.sleep(5)
    raise ConsumerError("workflow_run_timeout")


def select_existing_workflow_run(runs: list[dict[str, Any]], request_id: str,
                                   expected_sha: str, workflow: str) -> dict[str, Any] | None:
    need(workflow in {DOWNSTREAM, COLLECTOR}, "downstream_workflow_not_allowlisted")
    matches = [
        run for run in runs
        if run.get("path", "").split("@", 1)[0] == workflow
        and run.get("event") == "workflow_dispatch"
        and run.get("head_branch") == "main"
        and request_id in str(run.get("display_title") or run.get("name") or "")
    ]
    need(len(matches) <= 1, "ambiguous_workflow_run")
    if not matches:
        return None
    need(matches[0].get("head_sha") == expected_sha,
         "downstream_request_id_reused_with_different_sha")
    return matches[0]


def select_existing_downstream_run(runs: list[dict[str, Any]], request_id: str,
                                   expected_sha: str) -> dict[str, Any] | None:
    return select_existing_workflow_run(runs, request_id, expected_sha, DOWNSTREAM)


def find_existing_downstream_run(request_id: str, expected_sha: str,
                                 cwd: Path, workflow: str = DOWNSTREAM) -> dict[str, Any] | None:
    workflow_id = {DOWNSTREAM: DOWNSTREAM_ID, COLLECTOR: COLLECTOR_ID}.get(workflow)
    need(workflow_id is not None, "downstream_workflow_not_allowlisted")
    data = gh([f"repos/{TARGET}/actions/workflows/{workflow_id}/runs?event=workflow_dispatch&branch=main&per_page=100"], cwd)
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    need(isinstance(runs, list), "workflow_run_inventory_invalid")
    return select_existing_workflow_run(runs, request_id, expected_sha, workflow)


def find_existing_execution_record(ledger: dict[str, Any], execution_id: str) -> dict[str, Any] | None:
    records = ledger.get("records") if isinstance(ledger, dict) else None
    need(isinstance(records, list), "execution_ledger_invalid")
    matches = [item for item in records if isinstance(item, dict) and item.get("execution_id") == execution_id]
    need(len(matches) <= 1, "duplicate_execution_id")
    return matches[0] if matches else None


def execution_records_match(existing: dict[str, Any], expected: dict[str, Any]) -> bool:
    volatile = {"recorded_at", "record_digest", "timestamp"}
    stable_existing = {key: value for key, value in existing.items() if key not in volatile}
    stable_expected = {key: value for key, value in expected.items() if key not in volatile}
    return stable_existing == stable_expected


def find_execution_record_commit_sha(execution_id: str, cwd: Path) -> str:
    commits = gh([f"repos/{TARGET}/commits?path=data/executions/ledger.json&per_page=100"], cwd)
    need(isinstance(commits, list), "execution_record_commit_inventory_invalid")
    candidates = [
        item for item in commits
        if isinstance(item, dict)
        and isinstance(item.get("sha"), str)
        and (item.get("commit") or {}).get("message", "").splitlines()[0]
            .startswith("feat(execution): record gateway execution outcome")
    ]
    matches = []
    for item in candidates:
        detail = gh([f"repos/{TARGET}/commits/{item['sha']}"], cwd)
        files = detail.get("files") if isinstance(detail, dict) else None
        need(isinstance(files, list), "execution_record_commit_files_invalid")
        if any(file.get("filename") == "data/executions/ledger.json"
               and execution_id in str(file.get("patch") or "") for file in files):
            matches.append(item["sha"])
    need(len(matches) == 1, "execution_record_commit_missing_or_ambiguous")
    return matches[0]


def main() -> int:
    target_dir = Path(os.environ["OPENSTRATEGIST_DIR"])
    run_id = int(os.environ["PREFLIGHT_RUN_ID"])
    expected_request_id = os.environ["EXPECTED_PREFLIGHT_REQUEST_ID"]
    outer_request_id = os.environ["GATEWAY_REQUEST_ID"]
    run = gh([f"repos/{TARGET}/actions/runs/{run_id}"], target_dir)
    need(run.get("id") == run_id and run.get("path","").split("@",1)[0] == PREFLIGHT,
         "preflight_run_identity_mismatch")
    need(run.get("event") == "workflow_dispatch" and run.get("head_branch") == "main",
         "preflight_not_gateway_dispatched_on_main")
    need(run.get("status") == "completed" and run.get("conclusion") == "success",
         "preflight_run_not_successful")
    head_sha = run.get("head_sha")
    need(re.fullmatch(r"[0-9a-f]{40}", str(head_sha or "")) is not None, "preflight_head_sha_invalid")
    artifact_name = f"execution-preflight-{run_id}"
    listing = gh([f"repos/{TARGET}/actions/runs/{run_id}/artifacts?per_page=100"], target_dir)
    artifacts = [a for a in listing.get("artifacts",[]) if a.get("name") == artifact_name]
    need(len(artifacts) == 1, "exact_preflight_artifact_missing_or_ambiguous")
    artifact = artifacts[0]
    need(artifact.get("expired") is False and type(artifact.get("size_in_bytes")) is int
         and 0 < artifact["size_in_bytes"] <= MAX_ARTIFACT_BYTES, "preflight_artifact_invalid")
    with tempfile.TemporaryDirectory(prefix="openstrategist-preflight-") as temp:
        cli(["run","download",str(run_id),"--repo",TARGET,"--name",artifact_name,"--dir",temp], target_dir)
        files = {p.name:p for p in Path(temp).rglob("*") if p.is_file()}
        need("execution-plan.json" in files and set(files).issubset({"execution-plan.json","gateway-request.json"}),
             "preflight_artifact_file_set_invalid")
        plan_bytes = files["execution-plan.json"].read_bytes()
        plan = json.loads(plan_bytes)
        from jsonschema import Draft202012Validator, FormatChecker
        plan_schema = json.loads((target_dir / "schemas/execution-plan-v1.schema.json").read_text(encoding="utf-8"))
        plan_errors = list(Draft202012Validator(plan_schema, format_checker=FormatChecker()).iter_errors(plan))
        need(not plan_errors, "execution_plan_schema_validation_failed")
        request_file = json.loads(files["gateway-request.json"].read_text()) if "gateway-request.json" in files else None
        plan["_plan_sha256"] = hashlib.sha256(plan_bytes).hexdigest()
        disposition = validate_plan(plan, request_file, expected_request_id, head_sha)
        plan.pop("_plan_sha256", None)
        result = {
            "preflight_run_id": run_id, "preflight_run_url": run.get("html_url"),
            "preflight_head_sha": head_sha, "artifact_id": artifact.get("id"),
            "artifact_name": artifact_name, "execution_plan_sha256": hashlib.sha256(plan_bytes).hexdigest(),
            "preflight_disposition": disposition, "decision": plan.get("decision"),
        }
        checks = [{"name":"execution-preflight","status":"completed","conclusion":"success",
                   "run_id":run_id,"head_sha":head_sha,"html_url":run.get("html_url")}]
        ledger_path = target_dir / "data/executions/ledger.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        existing_record = find_existing_execution_record(ledger, plan["execution_id"])
        record_disposition = "not_executed"
        target_run = None
        if disposition == "authorized":
            payload = request_file["request"]
            params = payload["params"]
            workflow = params["workflow"]
            workflow_id = {DOWNSTREAM: DOWNSTREAM_ID, COLLECTOR: COLLECTOR_ID}.get(workflow)
            need(workflow_id is not None, "downstream_workflow_not_allowlisted")
            existing_run = find_existing_downstream_run(payload["request_id"], plan["base_sha"], target_dir, workflow)
            if existing_record is not None:
                existing_result = existing_record.get("result") or {}
                need(existing_record.get("disposition") in {"executed", "failed"}
                     and existing_result.get("downstream_request_id") == payload["request_id"],
                     "execution_record_conflict")
                need(existing_run is not None, "existing_execution_downstream_missing")
                if existing_run.get("status") != "completed":
                    existing_run = wait_run(params["workflow"], payload["request_id"], plan["base_sha"], target_dir)
                need(existing_run.get("id") == existing_result.get("downstream_run_id"),
                     "existing_execution_downstream_mismatch")
                target_run = existing_run
            else:
                if existing_run is None:
                    ref = gh([f"repos/{TARGET}/git/ref/heads/main"], target_dir)
                    live_sha = (ref.get("object") or {}).get("sha")
                    need(live_sha == plan.get("base_sha"), "stale_main_sha_before_dispatch")
                    inputs = dict(params["inputs"])
                    inputs[params["request_id_input"]] = payload["request_id"]
                    gh([f"repos/{TARGET}/actions/workflows/{workflow_id}/dispatches"], target_dir,
                       {"ref":params["ref"],"inputs":inputs}, allow_empty=True)
                target_run = wait_run(params["workflow"], payload["request_id"], plan["base_sha"], target_dir)
            record_disposition = "executed" if target_run.get("conclusion") == "success" else "failed"
            result.update({
                "downstream_request_id":payload["request_id"],
                "downstream_workflow_path":params["workflow"],
                "downstream_run_id":target_run.get("id"),"downstream_run_url":target_run.get("html_url"),
                "downstream_run_attempt":target_run.get("run_attempt"),
                "downstream_head_sha":target_run.get("head_sha"),
                "downstream_conclusion":target_run.get("conclusion"),
                "downstream_created_at":target_run.get("created_at"),
            })
            checks.append({"name":"downstream-evidence-processing","status":target_run.get("status"),
                           "conclusion":target_run.get("conclusion"),"run_id":target_run.get("id"),
                           "head_sha":target_run.get("head_sha"),"html_url":target_run.get("html_url")})

        sys.path.insert(0,str(target_dir))
        from scripts.execution_controller import append_execution_record, build_execution_record
        now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z")
        record_result = {**result, "execution_record_id":plan["execution_id"]}
        record = build_execution_record(
            plan,timestamp=execution_record_timestamp(target_run, now),disposition=record_disposition,result=record_result,
            stop_or_rollback_status="policy_denied" if disposition=="denied" else (
                "completed" if record_disposition=="executed" else "execution_failed"),
            head_sha=target_run.get("head_sha") if target_run else plan.get("head_sha"),checks=checks,
        )
        pr = None
        if existing_record is not None:
            need(execution_records_match(existing_record, record), "execution_record_conflict")
            record = existing_record
            merge_sha = find_execution_record_commit_sha(plan["execution_id"], target_dir)
            record_status = "reused"
        else:
            updated = append_execution_record(ledger,record)
            need(updated != ledger, "execution_record_append_failed")
            ledger_path.write_text(json.dumps(updated,ensure_ascii=False,indent=2,sort_keys=True)+"\n")
            branch = "feat/issue-227-execution-record-" + plan["execution_id"].split(":")[-1][:12]
            subprocess.run(["git","checkout","-b",branch],cwd=target_dir,check=True,capture_output=True,text=True)
            subprocess.run(["git","config","user.name","github-actions[bot]"],cwd=target_dir,check=True)
            subprocess.run(["git","config","user.email","41898282+github-actions[bot]@users.noreply.github.com"],cwd=target_dir,check=True)
            subprocess.run(["git","add","data/executions/ledger.json"],cwd=target_dir,check=True)
            subprocess.run(["git","commit","-m","feat(execution): record gateway execution outcome"],cwd=target_dir,check=True,capture_output=True,text=True)
            subprocess.run(["git","push","origin",branch],cwd=target_dir,check=True,capture_output=True,text=True)
            body=("## Summary\n- Append the exact-SHA Gateway preflight and terminal result to the immutable Execution Ledger.\n"
                  "- A denied plan is recorded only as not_executed; denied plans are never dispatched.\n"
                  "- Execution and outcome observation remain separate.\n\n"
                  f"Execution ID: {plan['execution_id']}\nProposal: {plan['proposal_id']}\nDecision: {plan['decision_id']}\n"
                  f"Disposition: {record_disposition}\n\nRefs #70, #71, #227.")
            url=cli(["pr","create","--repo",TARGET,"--base","main","--head",branch,
                     "--title","feat(execution): record gateway execution outcome","--body",body],target_dir)
            number=int(re.search(r"/pull/([0-9]+)",url).group(1))
            cli(["pr","merge",str(number),"--repo",TARGET,"--auto","--squash"],target_dir)
            pr={"number":number,"url":url,"branch":branch}
            deadline=time.monotonic()+PR_MERGE_TIMEOUT_SECONDS
            while time.monotonic()<deadline:
                live=gh([f"repos/{TARGET}/pulls/{number}"],target_dir)
                if live.get("merged") is True:
                    merge_sha=live.get("merge_commit_sha")
                    break
                need(live.get("state")=="open","execution_record_pr_closed_without_merge")
                time.sleep(10)
            else:
                raise ConsumerError("execution_record_pr_merge_timeout")
            record_status = "created"
        subprocess.run(["git","fetch","origin","main:refs/remotes/origin/main"],cwd=target_dir,check=True,capture_output=True,text=True)
        persisted=subprocess.run(["git","show","origin/main:data/executions/ledger.json"],cwd=target_dir,
                                 check=True,capture_output=True,text=True).stdout
        records=json.loads(persisted).get("records",[])
        found=[x for x in records if x.get("execution_id")==plan["execution_id"]]
        need(len(found)==1 and found[0]==record,"execution_record_readback_mismatch")
        result.update({"execution_record_id":plan["execution_id"],"record_pull_request":pr,
                       "execution_record_merge_sha":merge_sha,"execution_record_readback":"verified","execution_record_status":record_status})
        if disposition == "denied" or record_disposition in {"executed", "failed"}:
            # The observer is push-triggered by the merged Execution Ledger change.
            deadline=time.monotonic()+OBSERVER_RUN_TIMEOUT_SECONDS
            observer=None
            while time.monotonic()<deadline:
                data=gh([f"repos/{TARGET}/actions/workflows/{OBSERVER_ID}/runs?branch=main&per_page=50"],target_dir)
                found=[x for x in data.get("workflow_runs",[]) if x.get("path","").split("@",1)[0]==OBSERVER
                       and x.get("head_sha")==merge_sha and x.get("event")=="push"]
                need(len(found)<=1,"ambiguous_observer_run")
                if found and found[0].get("status")=="completed":
                    observer=found[0]; break
                time.sleep(5)
            need(observer is not None,"observer_run_timeout")
            result.update({"observer_run_id":observer.get("id"),"observer_run_url":observer.get("html_url"),
                           "observer_conclusion":observer.get("conclusion")})
            if observer.get("conclusion")=="success":
                with tempfile.TemporaryDirectory(prefix="openstrategist-outcome-") as outdir:
                    cli(["run","download",str(observer["id"]),"--repo",TARGET,
                         "--name",f"execution-outcomes-{observer['id']}","--dir",outdir],target_dir)
                    candidates=list(Path(outdir).rglob("outcome-evaluation.json"))
                    need(len(candidates)==1,"outcome_evaluation_artifact_missing")
                    result["outcome_evaluation"]=json.loads(candidates[0].read_text(encoding="utf-8"))
            else:
                result["outcome_evaluation"]={"classification":"inconclusive","reason":"observer_failed"}
        else:
            result["outcome_evaluation"]={"classification":"not_evaluated","reason":"no downstream action dispatched"}
        final={"schema_version":1,"status":"success","operation":"openstrategist.execution.consume",
               "request_id":outer_request_id,"target_repository":TARGET,"data":result}
        Path(os.environ["RESULT_FILE"]).write_text(json.dumps(final,ensure_ascii=False,indent=2,sort_keys=True)+"\n")
        print(json.dumps({"status":"success","execution_id":plan["execution_id"],
                          "disposition":record_disposition,"record_readback":"verified",
                          "execution_record_status":record_status,
                          "observer_run_id":result.get("observer_run_id")},sort_keys=True))
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ConsumerError,OSError,ValueError,KeyError,subprocess.SubprocessError) as exc:
        print(json.dumps({"status":"error","reason":str(exc)[:240]},sort_keys=True))
        raise SystemExit(1)
