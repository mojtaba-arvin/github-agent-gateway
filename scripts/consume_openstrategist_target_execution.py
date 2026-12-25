#!/usr/bin/env python3
"""Fail-closed consumer for OpenStrategist v1.2 owner-delegated target actions."""

from __future__ import annotations

import argparse
import base64
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from jsonschema import Draft202012Validator, FormatChecker

GATEWAY_REPO = "mojtaba-arvin/github-agent-gateway"
OPENSTRATEGIST_REPO = "mojtaba-arvin/openstrategist"
PREFLIGHT_WORKFLOW = ".github/workflows/execution-controller.yml"
CONSUMER_WORKFLOW = ".github/workflows/openstrategist-target-execution-consumer.yml"
PLAN_SCHEMA = Path(__file__).resolve().parents[1] / "schemas/openstrategist-target-execution-plan-v1.2.schema.json"
MAX_ARTIFACT_BYTES = 2_000_000
OWNER_ID = 6056661
OWNER_LOGIN = "mojtaba-arvin"
DELEGATION_REF = "data/projects/gate1-cohort-v1.json#delegation"
DENIED_PATHS = (
    ".github/workflows/**", ".github/actions/**", ".github/agent-capabilities.md",
    "AGENTS.md", "CODEOWNERS", "**/CODEOWNERS", ".env*", "**/.env*",
    "secrets/**", "**/secrets/**", "*.pem", "**/*.pem", "*.key", "**/*.key",
    "policies/**", "**/policies/**", "SECURITY.md",
)


class ConsumerError(RuntimeError):
    pass


def need(condition: bool, code: str) -> None:
    if not condition:
        raise ConsumerError(code)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def canonical_sha256(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return sha256_bytes(encoded)


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConsumerError(f"json_read_failed:{path.name}") from exc


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def safe_data_path(root: Path, relative: str) -> Path:
    need(isinstance(relative, str) and relative.startswith("data/") and "\\" not in relative,
         "unsafe_openstrategist_path")
    root_path = root.resolve()
    data_root = (root_path / "data").resolve()
    need(data_root.is_relative_to(root_path), "openstrategist_path_escape")
    path = (root_path / relative).resolve()
    need(path.is_relative_to(data_root), "openstrategist_path_escape")
    return path


def run_command(args: list[str], cwd: Path, token: str | None = None,
                input_text: str | None = None, timeout: int = 120) -> str:
    env = os.environ.copy()
    if token:
        env["GH_TOKEN"] = token
    result = subprocess.run(args, cwd=cwd, env=env, input=input_text, text=True,
                            capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        raise ConsumerError(f"command_failed:{Path(args[0]).name}:{result.returncode}")
    return result.stdout.strip()


def gh_api(endpoint: str, token: str, cwd: Path, method: str = "GET",
           body: dict[str, Any] | None = None) -> Any:
    args = ["gh", "api", endpoint]
    if method != "GET":
        args += ["--method", method]
    input_text = None
    if body is not None:
        args += ["--input", "-"]
        input_text = json.dumps(body)
    output = run_command(args, cwd, token=token, input_text=input_text)
    if not output:
        return {}
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:
        raise ConsumerError("github_api_json_invalid") from exc


def download_preflight(run_id: int, open_token: str, open_dir: Path,
                       expected_preflight_request_id: str,
                       gateway_request_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    run = gh_api(f"repos/{OPENSTRATEGIST_REPO}/actions/runs/{run_id}", open_token, open_dir)
    need(run.get("id") == run_id and run.get("path", "").split("@", 1)[0] == PREFLIGHT_WORKFLOW,
         "preflight_run_identity_mismatch")
    need(run.get("event") == "workflow_dispatch" and run.get("head_branch") == "main",
         "preflight_not_dispatched_on_main")
    need(run.get("status") == "completed" and run.get("conclusion") == "success",
         "preflight_run_not_successful")
    head_sha = run.get("head_sha")
    need(re.fullmatch(r"[0-9a-f]{40}", str(head_sha or "")) is not None, "preflight_head_sha_invalid")

    artifact_name = f"execution-preflight-{run_id}"
    listing = gh_api(f"repos/{OPENSTRATEGIST_REPO}/actions/runs/{run_id}/artifacts?per_page=100",
                     open_token, open_dir)
    artifacts = [item for item in listing.get("artifacts", []) if item.get("name") == artifact_name]
    need(len(artifacts) == 1, "exact_preflight_artifact_missing_or_ambiguous")
    artifact = artifacts[0]
    need(artifact.get("expired") is False and type(artifact.get("size_in_bytes")) is int
         and 0 < artifact["size_in_bytes"] <= MAX_ARTIFACT_BYTES, "preflight_artifact_invalid")

    with tempfile.TemporaryDirectory(prefix="gate1-preflight-") as temp:
        run_command(["gh", "run", "download", str(run_id), "--repo", OPENSTRATEGIST_REPO,
                     "--name", artifact_name, "--dir", temp], open_dir, token=open_token)
        files = {path.name: path for path in Path(temp).rglob("*") if path.is_file()}
        need(set(files).issubset({"execution-plan.json", "gateway-request.json"})
             and {"execution-plan.json", "gateway-request.json"} <= set(files),
             "preflight_artifact_file_set_invalid")
        plan_bytes = files["execution-plan.json"].read_bytes()
        plan = json.loads(plan_bytes)
        request_file = load_json(files["gateway-request.json"])
    schema = load_json(PLAN_SCHEMA)
    errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(plan))
    need(not errors, "target_execution_plan_schema_invalid")
    plan["_plan_sha256"] = sha256_bytes(plan_bytes)
    need(plan["source_sha"] == head_sha, "preflight_source_sha_mismatch")
    need(plan["preflight_request_id"] == expected_preflight_request_id,
         "preflight_request_id_mismatch")
    need(plan["gateway_request_id"] == gateway_request_id, "gateway_request_id_mismatch")
    need(request_file.get("execution_id") == plan["execution_id"], "artifact_execution_id_mismatch")
    need(request_file.get("plan_sha256") == plan["_plan_sha256"], "artifact_plan_digest_mismatch")
    need(request_file.get("request") == plan["gateway_request"], "artifact_gateway_request_mismatch")
    request = plan["gateway_request"]
    need(request.get("request_id") == gateway_request_id, "gateway_request_payload_id_mismatch")
    need(request.get("operation") == "workflow.dispatch", "gateway_request_operation_invalid")
    need(request.get("target", {}).get("repository") == GATEWAY_REPO, "gateway_request_target_invalid")
    params = request.get("params", {})
    need(params.get("workflow") == CONSUMER_WORKFLOW and params.get("ref") == "main"
         and params.get("request_id_input") == "gateway_request_id"
         and params.get("source_issue_number_input") == "gateway_source_issue_number"
         and params.get("actor_id_input") == "gateway_requester_id"
         and params.get("actor_login_input") == "gateway_requester_login"
         and params.get("idempotency_key") == gateway_request_id,
         "gateway_consumer_workflow_binding_invalid")
    inputs = params.get("inputs", {})
    need(set(inputs) == {"preflight_run_id", "expected_preflight_request_id"}
         and str(inputs.get("preflight_run_id")) == str(run_id)
         and inputs.get("expected_preflight_request_id") == expected_preflight_request_id,
         "gateway_preflight_inputs_mismatch")
    return plan, request_file, run


def import_execution_controller(open_dir: Path):
    scripts = str(open_dir / "scripts")
    root = str(open_dir)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        import execution_controller
        return execution_controller
    except Exception as exc:
        raise ConsumerError("openstrategist_execution_contract_unavailable") from exc


def validate_project_mapping(plan: dict[str, Any], open_dir: Path,
                             ec: Any) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    cohort = load_json(open_dir / "data/projects/gate1-cohort-v1.json")
    registry = load_json(open_dir / "data/projects/registry.json")
    ec.validate_registry(registry)
    delegation = cohort.get("delegation", {})
    need(delegation.get("owner_id") == OWNER_ID and delegation.get("policy_id") == plan["policy_id"]
         and str(delegation.get("policy_version")) == plan["policy_version"],
         "gate1_delegation_binding_invalid")
    need(plan["policy_id"] == "openstrategist-owner-portfolio-gate1"
         and plan["policy_version"] == "1.2", "gate1_policy_version_invalid")

    projects = [item for item in cohort.get("projects", []) if item.get("project_id") == plan["project_id"]]
    need(len(projects) == 1, "project_not_in_gate1_cohort")
    cohort_project = projects[0]
    resources = [item for item in registry.get("source_resources", [])
                 if item.get("source_resource_id") == cohort_project.get("source_resource_id")]
    need(len(resources) == 1, "project_repository_mapping_missing_or_ambiguous")
    resource = resources[0]
    target = plan["target_repository"]
    expected_id = resource.get("immutable_id")
    need(str(expected_id).isdigit() and target["id"] == int(expected_id),
         "target_repository_id_mismatch")
    need(resource.get("owner", {}).get("provider_id") == OWNER_ID == target["owner_id"],
         "target_repository_owner_mismatch")
    need(resource.get("locator") == target["full_name"] == cohort_project.get("source_repository"),
         "target_repository_full_name_mismatch")
    need(resource.get("visibility") == target["visibility"] == "public",
         "target_repository_visibility_mismatch")
    need(resource.get("default_branch") == target["default_branch"],
         "target_repository_default_branch_mismatch")
    need(target["default_branch_sha"] == plan["base_sha"], "target_repository_base_sha_mismatch")
    project_entries = [item for item in registry.get("projects", [])
                       if item.get("project_id") == plan["project_id"]]
    need(len(project_entries) == 1, "project_registry_entry_missing_or_ambiguous")
    return cohort, delegation, project_entries[0]


def validate_action_payload(plan: dict[str, Any], decision: dict[str, Any],
                            delegation: dict[str, Any]) -> None:
    action = plan["action"]
    payload = plan["target_action"]
    need(payload.get("type") == action, "target_action_type_mismatch")
    action_for_decision = "issue.update" if action == "issue.close" else "pull_request.create"
    allowed = {
        "prioritize": {"issue.create", "issue.update", "pull_request.create", "pull_request.merge"},
        "scope": {"issue.create", "issue.update", "pull_request.create", "pull_request.merge"},
        "maintenance": {"branch.create", "branch.update", "pull_request.create", "pull_request.merge"},
        "release": {"release.publish", "pull_request.create", "pull_request.merge"},
        "stop_continue": {"issue.update", "pull_request.create", "pull_request.merge"},
    }
    action_class = plan["action_class"]
    need(action_class in delegation.get("allowed_action_classes", []), "action_class_not_delegated")
    need(action_for_decision in allowed.get(action_class, set()), "action_not_allowed_for_decision_class")
    need(decision.get("allowed_action_class") == action_class, "decision_action_class_mismatch")

    bounds = decision.get("execution_bounds", {})
    need(plan["execution_bounds"] == bounds, "execution_bounds_plan_decision_mismatch")
    for key in ("max_files_per_pr", "max_lines_per_pr", "max_changes_per_cycle",
                "max_prs_per_cycle", "max_prs_per_project", "max_concurrent_projects"):
        need(type(bounds.get(key)) is int and bounds[key] <= delegation.get(key, 0),
             f"execution_bound_exceeds_delegation:{key}")
    for key in ("auto_merge_after_checks", "require_all_checks_success",
                "require_review_threads_resolved"):
        need(bounds.get(key) is True and delegation.get(key) is True,
             f"execution_bound_disabled:{key}")
    prohibited = set(bounds.get("prohibited_operations", []))
    need(set(delegation.get("prohibited", [])) <= prohibited, "execution_prohibitions_incomplete")
    need(delegation.get("direct_main_write_allowed") is False, "direct_main_write_not_prohibited")
    need(bounds.get("allowed_paths"), "execution_allowed_paths_missing")

    if action == "pull_request.create":
        files = payload.get("files", [])
        need(0 < len(files) <= min(bounds["max_files_per_pr"], delegation["max_files_per_pr"]),
             "pull_request_file_count_exceeded")
        seen: set[str] = set()
        total_lines = 0
        total_bytes = 0
        for item in files:
            path = item["path"]
            need(not path.startswith("/") and ".." not in Path(path).parts
                 and "\\" not in path and path not in seen, "pull_request_path_invalid")
            seen.add(path)
            need(not any(fnmatch.fnmatchcase(path, pattern) for pattern in DENIED_PATHS),
                 "pull_request_prohibited_path")
            need(any(fnmatch.fnmatchcase(path, pattern) for pattern in bounds["allowed_paths"]),
                 "pull_request_path_outside_decision_allowlist")
            content = item["content"]
            need("\x00" not in content, "pull_request_binary_content_rejected")
            total_lines += len(content.splitlines())
            total_bytes += len(content.encode("utf-8"))
        need(total_lines <= min(bounds["max_lines_per_pr"], delegation["max_lines_per_pr"]),
             "pull_request_line_limit_exceeded")
        need(total_bytes <= 200_000, "pull_request_payload_too_large")
    else:
        need(payload["project_marker"] == plan["project_id"], "issue_close_project_marker_mismatch")
        need(payload["state_reason"] in {"completed", "not_planned"}, "issue_close_reason_invalid")


def validate_openstrategist_state(plan: dict[str, Any], open_dir: Path,
                                  ec: Any) -> dict[str, Any]:
    cohort, delegation, project = validate_project_mapping(plan, open_dir, ec)
    decision_path = safe_data_path(open_dir, plan["decision_record_ref"])
    decision_bytes = decision_path.read_bytes()
    need(sha256_bytes(decision_bytes) == plan["decision_record_sha256"],
         "decision_record_digest_mismatch")
    decision = json.loads(decision_bytes)
    ec.validate_decision_record(decision)
    need(decision.get("schema_version") == "1.2" and decision.get("decision_id") == plan["decision_id"],
         "owner_decision_record_v1_2_required")
    need(decision.get("project_id") == plan["project_id"]
         and decision.get("proposal_id") == plan["proposal_id"]
         and decision.get("selected_option_id") == plan["selected_option_id"],
         "decision_record_project_proposal_binding_mismatch")
    decision_owner = decision.get("decision_owner") or {}
    need(decision.get("owner_status") == "assigned"
         and decision.get("disposition") in {"accepted", "modified"}
         and str(decision_owner.get("actor_id")) == str(OWNER_ID)
         and bool(decision_owner.get("role")),
         "owner_decision_not_authorized")
    need(decision.get("delegation_ref") == DELEGATION_REF,
         "decision_delegation_binding_mismatch")
    need(decision.get("policy_id") == plan["policy_id"]
         and str(decision.get("policy_version")) == plan["policy_version"],
         "decision_policy_binding_mismatch")
    scope = decision.get("repository_scope", {})
    target = plan["target_repository"]
    need(scope.get("repository_id") == target["id"]
         and scope.get("full_name") == target["full_name"]
         and scope.get("default_branch") == target["default_branch"]
         and scope.get("visibility") == target["visibility"]
         and scope.get("project_id") == plan["project_id"],
         "decision_repository_scope_mismatch")
    need(decision.get("measurement_contract_ref") == plan["measurement_contract_ref"]
         and decision.get("measurement_contract_sha256") == plan["measurement_contract_sha256"],
         "decision_measurement_contract_binding_mismatch")

    proposal_path = safe_data_path(open_dir, plan["proposal_ref"])
    proposal_bytes = proposal_path.read_bytes()
    need(sha256_bytes(proposal_bytes) == plan["proposal_sha256"], "proposal_digest_mismatch")
    proposal = json.loads(proposal_bytes)
    need(proposal.get("status") not in {"superseded", "withdrawn", "rejected", "archived"},
         "proposal_not_current")
    need(proposal.get("proposal_id") == plan["proposal_id"]
         and proposal.get("version") == plan["proposal_version"]
         and proposal.get("project_id") == plan["project_id"]
         and proposal.get("selected_option_id") == plan["selected_option_id"],
         "current_proposal_binding_mismatch")

    contracts = []
    for objective in project.get("objectives", []):
        if objective.get("status") not in {"active", "in_progress"}:
            continue
        for contract in objective.get("measurement_contracts", []):
            contract_id = contract.get("contract_id") or contract.get("indicator_id") or contract.get("id")
            if contract_id and (plan["measurement_contract_ref"].endswith(str(contract_id))
                                or plan["measurement_contract_ref"] == contract.get("ref")):
                contracts.append(contract)
    need(len(contracts) == 1, "measurement_contract_not_registered_or_ambiguous")
    contract = contracts[0]
    need(contract.get("status", "active") == "active", "measurement_contract_not_active")
    need(contract.get("source_resource_id") == next(
        item["source_resource_id"] for item in cohort["projects"]
        if item["project_id"] == plan["project_id"]
    ), "measurement_contract_source_resource_mismatch")
    need(contract.get("decision_owner") == OWNER_LOGIN
         and str(decision_owner.get("actor_id")) == str(OWNER_ID),
         "measurement_contract_decision_owner_mismatch")
    need(bool(contract.get("evidence_owner")), "measurement_contract_evidence_owner_missing")
    baseline_record = contract.get("baseline", {})
    target_record = contract.get("target", {})
    need(type(baseline_record.get("sample_size")) is int
         and baseline_record["sample_size"] >= contract.get("minimum_sample_size", 1),
         "measurement_contract_baseline_sample_below_minimum")
    evaluation_window = contract.get("evaluation_window", {})
    try:
        window_start = datetime.fromisoformat(evaluation_window["start"].replace("Z", "+00:00"))
        window_end = datetime.fromisoformat(evaluation_window["end"].replace("Z", "+00:00"))
    except (KeyError, ValueError, TypeError) as exc:
        raise ConsumerError("measurement_contract_evaluation_window_invalid") from exc
    need(window_start < window_end, "measurement_contract_evaluation_window_invalid")
    need(canonical_sha256(contract) == plan["measurement_contract_sha256"],
         "measurement_contract_digest_mismatch")

    evidence_path = safe_data_path(open_dir, plan["evidence_ledger_ref"])
    evidence_ledger = load_json(evidence_path)
    need(evidence_ledger.get("ledger_digest") == plan["evidence_ledger_digest"],
         "evidence_ledger_digest_mismatch")
    evidence_by_id = ec._validate_evidence_ledger(evidence_ledger)
    need(plan["execution_ledger_ref"] == "data/executions/ledger.json",
         "execution_ledger_reference_invalid")
    execution_ledger = ec.load_execution_ledger(open_dir / "data/executions/ledger.json")
    need(execution_ledger.get("ledger_digest") == plan["execution_ledger_digest"],
         "execution_ledger_digest_mismatch")
    required_evidence = set(plan["input_evidence_ids"])
    baseline = set(contract.get("baseline_evidence_ids", [])) | set(contract.get("baseline", {}).get("evidence_ids", []))
    target_evidence = set(contract.get("target_evidence_ids", [])) | set(contract.get("target", {}).get("evidence_ids", []))
    contract_evidence = baseline | target_evidence
    need(baseline and target_evidence and contract_evidence <= required_evidence,
         "measurement_contract_requires_baseline_and_target_evidence")
    need(required_evidence <= set(evidence_by_id), "input_evidence_not_in_ledger")
    cohort_source = next(item["source_resource_id"] for item in cohort["projects"]
                         if item["project_id"] == plan["project_id"])
    expected_source_id = cohort_source.rsplit(":", 1)[-1]
    superseded_ids = {item.get("supersedes") for item in evidence_by_id.values() if item.get("supersedes")}
    for evidence_id in required_evidence:
        evidence = evidence_by_id[evidence_id]
        source = evidence.get("source", {})
        attribution = evidence.get("attribution", {})
        need(evidence.get("evidence_class") == "source_observed",
             "baseline_target_evidence_must_be_source_observed")
        need(attribution.get("state") == "project_specific"
             and plan["project_id"] in attribution.get("project_ids", [])
             and plan["project_id"] in evidence.get("bundle_project_ids", []),
             "evidence_not_attributed_to_exact_project")
        need(str(source.get("resource_id")) in {
            expected_source_id, cohort_source, plan["target_repository"]["full_name"]
        }, "evidence_source_project_mismatch")
        need(evidence_id not in superseded_ids, "evidence_record_superseded")
    proposal_upstream = proposal.get("upstream", {})
    proposal_evidence = proposal.get("input_evidence_ids", proposal_upstream.get("evidence_ids", []))
    proposal_hypotheses = proposal.get("hypothesis_ids", proposal_upstream.get("hypothesis_ids", []))
    need(set(proposal_evidence) <= required_evidence, "proposal_evidence_binding_mismatch")
    need(set(proposal_hypotheses) == set(plan["hypothesis_ids"]),
         "proposal_hypothesis_binding_mismatch")
    need(proposal.get("measurement_contract_ref") == plan["measurement_contract_ref"],
         "proposal_measurement_contract_binding_mismatch")
    decision_files = sorted((open_dir / "data/decision-records").glob("*.json"))
    current_decisions = []
    for path in decision_files:
        candidate = load_json(path)
        if candidate.get("project_id") == plan["project_id"] and candidate.get("proposal_id") == plan["proposal_id"]:
            current_decisions.append(candidate)
    need(current_decisions, "current_decision_record_missing")
    latest = max(current_decisions, key=lambda item: str(item.get("decision_at") or ""))
    need(latest.get("decision_id") == plan["decision_id"], "decision_record_superseded")

    case_path = safe_data_path(open_dir, plan["case_record_ref"])
    case_bytes = case_path.read_bytes()
    need(sha256_bytes(case_bytes) == plan["case_record_sha256"], "case_record_digest_mismatch")
    case = json.loads(case_bytes)
    case_schema = load_json(open_dir / "schemas/strategic-pilot-case-v1.2.schema.json")
    errors = list(Draft202012Validator(case_schema, format_checker=FormatChecker()).iter_errors(case))
    need(not errors, "strategic_pilot_case_schema_invalid")
    need(case.get("project", {}).get("project_id") == plan["project_id"],
         "case_project_binding_mismatch")
    need(case.get("sampling", {}).get("public_repositories_only") is True,
         "case_public_repository_scope_required")
    authorization = case.get("authorization", {})
    need(authorization.get("target_repo_write_allowed") is True
         and authorization.get("manual_owner_input_required") is False
         and authorization.get("consent_form_required") is False
         and authorization.get("owner_id") == OWNER_ID,
         "case_owner_delegation_not_authorized")
    need(plan["action_class"] in authorization.get("allowed_action_classes", [])
         and authorization.get("delegation_ref") == DELEGATION_REF
         and authorization.get("policy_id") == plan["policy_id"]
         and str(authorization.get("policy_version")) == plan["policy_version"],
         "case_delegation_binding_mismatch")
    case_scope = authorization.get("project_scope", {})
    need(case_scope.get("project_id") == plan["project_id"]
         and case_scope.get("repository_id") == target["id"]
         and case_scope.get("full_name") == target["full_name"]
         and case_scope.get("default_branch") == target["default_branch"],
         "case_repository_scope_mismatch")
    p3 = case.get("p3", {})
    need(p3.get("status") == "complete"
         and p3.get("decision_record_ref") == plan["decision_record_ref"]
         and p3.get("proposal_id") == plan["proposal_id"]
         and p3.get("selected_option_id") == plan["selected_option_id"]
         and p3.get("action_class") == plan["action_class"]
         and p3.get("repository_id") == target["id"]
         and p3.get("repository_full_name") == target["full_name"]
         and p3.get("measurement_contract_ref") == plan["measurement_contract_ref"]
         and p3.get("measurement_contract_sha256") == plan["measurement_contract_sha256"]
         and set(plan["input_evidence_ids"]) <= set(p3.get("evidence_refs", [])),
         "case_p3_decision_binding_mismatch")
    need(case.get("owner_delegated_execution", {}).get("status") in {"pending", "not_executed"},
         "case_execution_already_finalized")

    validate_action_payload(plan, decision, delegation)
    source_digests = {
        "data/projects/gate1-cohort-v1.json": sha256_bytes((open_dir / "data/projects/gate1-cohort-v1.json").read_bytes()),
        "data/projects/registry.json": sha256_bytes((open_dir / "data/projects/registry.json").read_bytes()),
        "data/executions/ledger.json": sha256_bytes((open_dir / "data/executions/ledger.json").read_bytes()),
        "data/evidence-ledger/ledger.json": sha256_bytes(evidence_path.read_bytes()),
        "data/evidence-ledger/ledger.json.gz": sha256_bytes((open_dir / "data/evidence-ledger/ledger.json.gz").read_bytes()),
        plan["decision_record_ref"]: sha256_bytes(decision_bytes),
        plan["proposal_ref"]: sha256_bytes(proposal_bytes),
        plan["case_record_ref"]: sha256_bytes(case_bytes),
        "schemas/decision-record-v1.2.schema.json": sha256_bytes((open_dir / "schemas/decision-record-v1.2.schema.json").read_bytes()),
        "schemas/execution-record-v1.2.schema.json": sha256_bytes((open_dir / "schemas/execution-record-v1.2.schema.json").read_bytes()),
        "schemas/execution-ledger-v1.schema.json": sha256_bytes((open_dir / "schemas/execution-ledger-v1.schema.json").read_bytes()),
        "schemas/evidence-ledger-storage-manifest-v1.schema.json": sha256_bytes((open_dir / "schemas/evidence-ledger-storage-manifest-v1.schema.json").read_bytes()),
        "schemas/strategic-pilot-case-v1.2.schema.json": sha256_bytes((open_dir / "schemas/strategic-pilot-case-v1.2.schema.json").read_bytes()),
        "scripts/execution_controller.py": sha256_bytes((open_dir / "scripts/execution_controller.py").read_bytes()),
        "scripts/project_registry.py": sha256_bytes((open_dir / "scripts/project_registry.py").read_bytes()),
        "scripts/evidence_ledger_storage.py": sha256_bytes((open_dir / "scripts/evidence_ledger_storage.py").read_bytes()),
        "scripts/autonomy_policy.py": sha256_bytes((open_dir / "scripts/autonomy_policy.py").read_bytes()),
        "schemas/project-registry-v1.schema.json": sha256_bytes((open_dir / "schemas/project-registry-v1.schema.json").read_bytes()),
        "schemas/evidence-ledger-v1.schema.json": sha256_bytes((open_dir / "schemas/evidence-ledger-v1.schema.json").read_bytes()),
        "__decision_records_listing__": canonical_sha256(sorted(path.relative_to(open_dir).as_posix() for path in (open_dir / "data/decision-records").glob("*.json"))),
        **{path.relative_to(open_dir).as_posix(): sha256_bytes(path.read_bytes())
           for path in sorted((open_dir / "data/decision-records").glob("*.json"))},
    }
    return {"cohort": cohort, "delegation": delegation, "project": project,
            "decision": decision, "proposal": proposal, "contract": contract,
            "evidence_ledger": evidence_ledger, "execution_ledger": execution_ledger,
            "case": case, "case_path": case_path,
            "evidence_by_id": evidence_by_id, "source_digests": source_digests}


def validate_cycle_capacity(plan: dict[str, Any], context: dict[str, Any],
                            open_token: str, open_dir: Path) -> None:
    cohort = context["cohort"]
    try:
        cycle_start = datetime.fromisoformat(cohort["effective_from"].replace("Z", "+00:00"))
    except (KeyError, ValueError, TypeError) as exc:
        raise ConsumerError("gate1_cycle_start_invalid") from exc
    records = context["execution_ledger"].get("records", [])
    cycle_writes = []
    for record in records:
        if record.get("execution_id") == plan["execution_id"] or record.get("target_repo_write_performed") is not True:
            continue
        try:
            recorded_at = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00"))
        except (KeyError, ValueError, TypeError) as exc:
            raise ConsumerError("execution_ledger_record_timestamp_invalid") from exc
        if recorded_at >= cycle_start:
            cycle_writes.append(record)
    existing_current = any(item.get("execution_id") == plan["execution_id"] for item in records)
    write_increment = 0 if existing_current else 1
    need(len(cycle_writes) + write_increment <= plan["execution_bounds"]["max_changes_per_cycle"],
         "gate1_max_changes_per_cycle_exceeded")

    cycle_prs = [item for item in cycle_writes
                 if item.get("action") in {"pull_request.create", "pull_request.merge"}
                 or item.get("pull_request_number") is not None]
    is_pr_action = plan["action"] == "pull_request.create"
    pr_increment = 1 if is_pr_action and not existing_current else 0
    need(len(cycle_prs) + pr_increment <= plan["execution_bounds"]["max_prs_per_cycle"],
         "gate1_max_prs_per_cycle_exceeded")
    project_prs = [item for item in cycle_prs if item.get("project_id") == plan["project_id"]]
    need(len(project_prs) + pr_increment <= plan["execution_bounds"]["max_prs_per_project"],
         "gate1_max_prs_per_project_exceeded")

    open_prs = gh_api(f"repos/{OPENSTRATEGIST_REPO}/pulls?state=open&per_page=100", open_token, open_dir)
    marker = "<!-- openstrategist-gate1-execution-record:v1 -->"
    pending = [item for item in open_prs if marker in (item.get("body") or "")]
    other_pending = [item for item in pending if plan["execution_id"] not in (item.get("body") or "")]
    need(not other_pending, "previous_gate1_execution_record_pr_pending")
    need(len(pending) <= 1, "duplicate_pending_gate1_execution_record_pr")


def verify_target_repository(plan: dict[str, Any], token: str, cwd: Path) -> None:
    target = plan["target_repository"]
    repo = gh_api(f"repos/{target['full_name']}", token, cwd)
    need(repo.get("id") == target["id"] and repo.get("owner", {}).get("id") == target["owner_id"]
         and repo.get("full_name") == target["full_name"]
         and repo.get("visibility") == target["visibility"]
         and repo.get("default_branch") == target["default_branch"],
         "live_target_repository_identity_mismatch")
    branch_ref = gh_api(f"repos/{target['full_name']}/git/ref/heads/{quote(target['default_branch'], safe='')}",
                        token, cwd)
    live_sha = branch_ref.get("object", {}).get("sha")
    need(live_sha == target["default_branch_sha"] == plan["base_sha"],
         "stale_target_default_branch_sha")


def verify_branch_protection(full_name: str, branch: str, token: str,
                             cwd: Path) -> list[dict[str, Any]]:
    protection = gh_api(f"repos/{full_name}/branches/{quote(branch, safe='')}/protection", token, cwd)
    checks = protection.get("required_status_checks") or {}
    if checks.get("checks"):
        required = [{"context": item.get("context"), "app_id": item.get("app_id")}
                    for item in checks["checks"] if item.get("context")]
    else:
        required = [{"context": item, "app_id": None} for item in checks.get("contexts", []) if item]
    need(required, "target_branch_has_no_required_checks")
    need((protection.get("enforce_admins") or {}).get("enabled") is True,
         "target_branch_admin_enforcement_missing")
    need((protection.get("allow_force_pushes") or {}).get("enabled") is False,
         "target_branch_force_push_protection_missing")
    need((protection.get("allow_deletions") or {}).get("enabled") is False,
         "target_branch_deletion_protection_missing")
    reviews = protection.get("required_pull_request_reviews") or {}
    bypass = reviews.get("bypass_pull_request_allowances") or {}
    need(not any(bypass.get(key) for key in ("users", "teams", "apps")),
         "target_branch_review_bypass_configured")
    unique = {(item["context"], item.get("app_id")) for item in required}
    return [{"context": context, "app_id": app_id} for context, app_id in sorted(unique, key=lambda x: (x[0], x[1] or 0))]


def gh_graphql(query: str, token: str, cwd: Path, variables: dict[str, Any]) -> Any:
    return gh_api("graphql", token, cwd, method="POST",
                  body={"query": query, "variables": variables})


def check_runs_ready(full_name: str, head_sha: str, required: list[dict[str, Any]],
                     token: str, cwd: Path) -> tuple[bool, bool, list[dict[str, Any]]]:
    data = gh_api(f"repos/{full_name}/commits/{head_sha}/check-runs?per_page=100", token, cwd)
    status_data = gh_api(f"repos/{full_name}/commits/{head_sha}/status", token, cwd)
    runs = data.get("check_runs", [])
    statuses = status_data.get("statuses", [])
    summaries = []
    ready = True
    failed = False
    for item in required:
        matches = [run for run in runs if run.get("name") == item["context"]
                   and (item.get("app_id") is None or (run.get("app") or {}).get("id") == item["app_id"])]
        status_matches = ([status for status in statuses if status.get("context") == item["context"]]
                          if item.get("app_id") is None else [])
        check_success = bool(matches) and all(
            run.get("status") == "completed" and run.get("conclusion") == "success" for run in matches
        )
        status_success = bool(status_matches) and all(status.get("state") == "success" for status in status_matches)
        success = check_success or status_success
        check_failed = any(
            run.get("status") == "completed" and run.get("conclusion") not in {"success", "neutral", "skipped"}
            for run in matches
        ) or any(status.get("state") in {"failure", "error"} for status in status_matches)
        summaries.append({"name": item["context"], "app_id": item.get("app_id"),
                          "status": "completed" if success else "pending",
                          "conclusion": "success" if success else ("failure" if check_failed else "pending")})
        ready = ready and success
        failed = failed or check_failed
    return ready, failed, summaries

def wait_for_checks(full_name: str, head_sha: str, required: list[dict[str, Any]],
                    token: str, cwd: Path, timeout: int = 1200) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    latest: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        ready, failed, latest = check_runs_ready(full_name, head_sha, required, token, cwd)
        if failed:
            raise ConsumerError("target_required_check_failed")
        if ready:
            return latest
        time.sleep(5)
    raise ConsumerError("target_required_checks_timeout")


def wait_for_review_threads(full_name: str, number: int, token: str,
                            cwd: Path, timeout: int = 600) -> None:
    query = """query($owner:String!,$name:String!,$number:Int!){
      repository(owner:$owner,name:$name){pullRequest(number:$number){
        reviewThreads(first:100){nodes{isResolved} pageInfo{hasNextPage}}
      }}
    }"""
    owner, name = full_name.split("/", 1)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = gh_graphql(query, token, cwd, {"owner": owner, "name": name, "number": number})
        need(not result.get("errors"), "target_review_thread_query_failed")
        threads = result.get("data", {}).get("repository", {}).get("pullRequest", {}).get("reviewThreads", {})
        nodes = threads.get("nodes", [])
        if threads.get("pageInfo", {}).get("hasNextPage") is False and all(
            item.get("isResolved") is True for item in nodes
        ):
            return
        time.sleep(5)
    raise ConsumerError("target_pull_request_review_threads_unresolved")


def delete_merged_branch(full_name: str, branch: str, token: str, cwd: Path) -> None:
    ref = f"repos/{full_name}/git/refs/heads/{quote(branch, safe='')}"
    try:
        gh_api(ref, token, cwd, method="DELETE")
    except ConsumerError:
        pass
    try:
        gh_api(ref, token, cwd)
    except ConsumerError:
        return
    raise ConsumerError("target_branch_delete_readback_failed")


def verify_linked_issue_and_branch_policy(plan: dict[str, Any], branch: str,
                                         token: str, cwd: Path,
                                         allow_closed: bool) -> None:
    target = plan["target_repository"]
    payload = plan["target_action"]
    linked = payload["linked_issue"]
    issue = gh_api(f"repos/{target['full_name']}/issues/{linked['number']}", token, cwd)
    need(issue.get("id") == linked["id"] and issue.get("title") == linked["expected_title"],
         "linked_target_issue_identity_mismatch")
    need(not issue.get("pull_request"), "linked_target_issue_is_pull_request")
    labels = {item.get("name") for item in issue.get("labels", [])}
    need(set(linked["expected_labels"]) <= labels, "linked_target_issue_labels_mismatch")
    need(plan["project_id"] in (issue.get("body") or "")
         and linked["project_marker"] in (issue.get("body") or ""),
         "linked_target_issue_project_binding_missing")
    need(issue.get("state") == "closed" if allow_closed else issue.get("state") == "open",
         "linked_target_issue_state_mismatch")

    policy_ref = payload["branch_policy_ref"]
    need(not policy_ref.startswith("/") and ".." not in Path(policy_ref).parts
         and "\\" not in policy_ref, "target_branch_policy_path_invalid")
    policy = gh_api(f"repos/{target['full_name']}/contents/{quote(policy_ref, safe='/')}?ref={plan['base_sha']}",
                    token, cwd)
    raw = base64.b64decode(policy.get("content", ""))
    need(sha256_bytes(raw) == payload["branch_policy_sha256"], "target_branch_policy_digest_mismatch")
    policy_text = raw.decode("utf-8")
    fence = chr(96) * 3
    match = re.search(r"(?is)(?:branch names|branch naming).{0,800}?" + re.escape(fence) + r"regex\s*(.*?)" + re.escape(fence), policy_text)
    if not match:
        match = re.search(re.escape(fence) + r"regex\s*(.*?)" + re.escape(fence), policy_text, re.S)
    need(match is not None, "target_branch_policy_regex_missing")
    pattern = match.group(1).strip()
    try:
        valid = re.fullmatch(pattern, branch) is not None
    except re.error as exc:
        raise ConsumerError("target_branch_policy_regex_invalid") from exc
    need(valid, "target_branch_name_violates_repository_policy")


def execute_pull_request(plan: dict[str, Any], token: str, cwd: Path, write_state: dict[str, bool]) -> dict[str, Any]:
    target = plan["target_repository"]
    full_name = target["full_name"]
    required = verify_branch_protection(full_name, target["default_branch"], token, cwd)
    linked = plan["target_action"]["linked_issue"]
    branch = f"{plan['target_action']['branch_type']}/issue-{linked['number']}-{plan['target_action']['branch_slug']}"
    marker = f"<!-- openstrategist-execution-id: {plan['execution_id']} -->"
    owner = full_name.split("/", 1)[0]
    existing = gh_api(f"repos/{full_name}/pulls?state=all&head={owner}:{quote(branch, safe='')}&per_page=20",
                      token, cwd)
    matches = [item for item in existing if marker in (item.get("body") or "")]
    need(len(matches) <= 1, "duplicate_target_execution_pull_request")
    if matches:
        write_state["performed"] = True
        pr = gh_api(f"repos/{full_name}/pulls/{matches[0]['number']}", token, cwd)
        need(pr.get("state") == "open" or pr.get("merged") is True,
             "target_execution_pr_closed_unmerged")
        need(pr.get("base", {}).get("ref") == target["default_branch"]
             and (pr.get("base", {}).get("repo") or {}).get("id") == target["id"]
             and pr.get("head", {}).get("ref") == branch
             and (pr.get("head", {}).get("repo") or {}).get("id") == target["id"],
             "target_execution_pr_repository_or_base_mismatch")
        verify_linked_issue_and_branch_policy(plan, branch, token, cwd, allow_closed=pr.get("merged") is True)
        head_sha = pr.get("head", {}).get("sha")
    else:
        verify_linked_issue_and_branch_policy(plan, branch, token, cwd, allow_closed=False)
        branch_ref = f"repos/{full_name}/git/ref/heads/{quote(branch, safe='')}"
        try:
            gh_api(branch_ref, token, cwd)
            write_state["performed"] = True
            raise ConsumerError("target_execution_branch_exists_without_matching_pr")
        except ConsumerError as exc:
            if str(exc) != "command_failed:gh:1":
                raise
        base_commit = gh_api(f"repos/{full_name}/git/commits/{plan['base_sha']}", token, cwd)
        entries = []
        for item in plan["target_action"]["files"]:
            blob = gh_api(f"repos/{full_name}/git/blobs", token, cwd, method="POST",
                          body={"content": item["content"], "encoding": "utf-8"})
            entries.append({"path": item["path"], "mode": "100644", "type": "blob", "sha": blob["sha"]})
        tree = gh_api(f"repos/{full_name}/git/trees", token, cwd, method="POST",
                      body={"base_tree": base_commit["tree"]["sha"], "tree": entries})
        commit = gh_api(f"repos/{full_name}/git/commits", token, cwd, method="POST",
                        body={"message": f"feat(gate1): {plan['target_action']['title'][:60]}",
                              "tree": tree["sha"], "parents": [plan["base_sha"]]})
        gh_api(f"repos/{full_name}/git/refs", token, cwd, method="POST",
               body={"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        write_state["performed"] = True
        body = (plan["target_action"]["body"] + "\n\n"
                f"Closes #{linked['number']}\n"
                f"Project: {plan['project_id']}\nDecision: {plan['decision_record_ref']}\n"
                f"Measurement contract: {plan['measurement_contract_ref']}\n"
                f"Evidence ledger digest: {plan['evidence_ledger_digest']}\n"
                f"Gateway request: {plan['gateway_request_id']}\n\n{marker}")
        pr = gh_api(f"repos/{full_name}/pulls", token, cwd, method="POST",
                    body={"title": plan["target_action"]["title"], "body": body,
                          "head": branch, "base": target["default_branch"]})
        head_sha = commit["sha"]
    need(isinstance(head_sha, str) and re.fullmatch(r"[0-9a-f]{40}", head_sha),
         "target_pull_request_head_sha_invalid")

    if pr.get("merged") is True:
        delete_merged_branch(full_name, branch, token, cwd)
        return {"action": "pull_request.merge", "status": "completed",
                "pull_request_number": pr["number"], "pull_request_url": pr["html_url"],
                "head_sha": head_sha, "merge_sha": pr.get("merge_commit_sha"),
                "changed_paths": [item["path"] for item in plan["target_action"]["files"]],
                "checks": [{"name": item["context"], "status": "completed", "conclusion": "success"}
                           for item in required],
                "checks_passed": True, "branch": branch, "target_repo_write_performed": True,
                "event_type": "pull_request_merged", "event_at": pr.get("merged_at"),
                "stop_or_rollback_status": "completed"}

    summaries = wait_for_checks(full_name, head_sha, required, token, cwd)
    wait_for_review_threads(full_name, pr["number"], token, cwd)
    mutation = """mutation($id:ID!){enablePullRequestAutoMerge(input:{pullRequestId:$id,mergeMethod:SQUASH}){
      pullRequest{autoMergeRequest{enabledAt}}
    }}"""
    mutation_result = gh_graphql(mutation, token, cwd, {"id": pr["node_id"]})
    need(not mutation_result.get("errors"), "target_auto_merge_enable_failed")
    pr_readback = gh_api(f"repos/{full_name}/pulls/{pr['number']}", token, cwd)
    need(pr_readback.get("auto_merge") is not None, "target_auto_merge_not_enabled")

    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        pr_readback = gh_api(f"repos/{full_name}/pulls/{pr['number']}", token, cwd)
        if pr_readback.get("merged") is True:
            delete_merged_branch(full_name, branch, token, cwd)
            return {"action": "pull_request.merge", "status": "completed",
                    "pull_request_number": pr["number"], "pull_request_url": pr["html_url"],
                    "head_sha": head_sha, "merge_sha": pr_readback.get("merge_commit_sha"),
                    "changed_paths": [item["path"] for item in plan["target_action"]["files"]],
                    "checks": summaries, "checks_passed": True, "branch": branch,
                    "target_repo_write_performed": True, "event_type": "pull_request_merged",
                    "event_at": pr_readback.get("merged_at"), "stop_or_rollback_status": "completed"}
        time.sleep(5)
    return {"action": "pull_request.create", "status": "pending", "pull_request_number": pr["number"],
            "pull_request_url": pr["html_url"], "head_sha": head_sha, "merge_sha": None,
            "changed_paths": [item["path"] for item in plan["target_action"]["files"]],
            "checks": summaries, "checks_passed": True, "branch": branch,
            "target_repo_write_performed": True, "event_type": "none",
            "stop_or_rollback_status": "auto_merge_enabled_pending"}

def execute_issue_close(plan: dict[str, Any], token: str, cwd: Path, write_state: dict[str, bool]) -> dict[str, Any]:
    target = plan["target_repository"]
    payload = plan["target_action"]
    endpoint = f"repos/{target['full_name']}/issues/{payload['issue_number']}"
    issue = gh_api(endpoint, token, cwd)
    need(issue.get("id") == payload["issue_id"] and issue.get("title") == payload["expected_title"],
         "target_issue_identity_mismatch")
    need(not issue.get("pull_request"), "target_issue_is_pull_request")
    labels = {item.get("name") for item in issue.get("labels", [])}
    need(set(payload["expected_labels"]) <= labels, "target_issue_labels_mismatch")
    need(plan["project_id"] in (issue.get("body") or "")
         and payload["project_marker"] in (issue.get("body") or ""),
         "target_issue_project_binding_missing")
    marker = f"<!-- openstrategist-execution-id: {plan['execution_id']} -->"
    comments = gh_api(f"{endpoint}/comments?per_page=100", token, cwd)
    existing = [item for item in comments if marker in (item.get("body") or "")]
    if issue.get("state") == "closed":
        need(existing and issue.get("state_reason") == payload["state_reason"],
             "target_issue_closed_without_matching_execution")
        write_state["performed"] = True
        return {"action": "issue.update", "status": "completed", "issue_number": payload["issue_number"],
                "issue_url": issue.get("html_url"), "head_sha": None, "merge_sha": None,
                "changed_paths": [], "checks": [
                    {"name": "issue-identity", "status": "completed", "conclusion": "success"},
                    {"name": "issue-close-readback", "status": "completed", "conclusion": "success"}
                ], "checks_passed": True, "target_repo_write_performed": True,
                "event_type": "issue_state_change", "event_at": issue.get("closed_at") or utc_now(),
                "stop_or_rollback_status": "completed"}
    need(issue.get("state") == "open", "target_issue_not_open")
    if not existing:
        gh_api(f"{endpoint}/comments", token, cwd, method="POST",
               body={"body": f"Owner-delegated Gate 1 action executed under {plan['decision_record_ref']}. "
                             f"Evidence ledger digest: {plan['evidence_ledger_digest']}.\n\n{marker}"})
        write_state["performed"] = True
    gh_api(endpoint, token, cwd, method="PATCH",
           body={"state": "closed", "state_reason": payload["state_reason"]})
    write_state["performed"] = True
    readback = gh_api(endpoint, token, cwd)
    need(readback.get("state") == "closed" and readback.get("state_reason") == payload["state_reason"],
         "target_issue_close_readback_failed")
    return {"action": "issue.update", "status": "completed", "issue_number": payload["issue_number"],
            "issue_url": readback.get("html_url"), "head_sha": None, "merge_sha": None,
            "changed_paths": [], "checks": [
                {"name": "issue-identity", "status": "completed", "conclusion": "success"},
                {"name": "issue-close-readback", "status": "completed", "conclusion": "success"}
            ], "checks_passed": True, "target_repo_write_performed": True,
            "event_type": "issue_state_change", "event_at": readback.get("closed_at") or utc_now(),
            "stop_or_rollback_status": "completed"}

def build_execution_record(plan: dict[str, Any], context: dict[str, Any],
                           target_result: dict[str, Any], actor: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "1.2",
        "execution_id": plan["execution_id"],
        "project_id": plan["project_id"],
        "measurement_contracts": [context["contract"]],
        "hypothesis_ids": plan["hypothesis_ids"],
        "repository_id": plan["target_repository"]["id"],
        "repository_full_name": plan["target_repository"]["full_name"],
        "decision_record_ref": plan["decision_record_ref"],
        "delegation_ref": DELEGATION_REF,
        "action_class": plan["action_class"],
        "action": target_result["action"],
        "request_id": plan["preflight_request_id"],
        "gateway_request_id": plan["gateway_request_id"],
        "idempotency_key": plan["idempotency_key"],
        "source_sha": plan["source_sha"],
        "base_sha": plan["base_sha"],
        "head_sha": target_result.get("head_sha"),
        "merge_sha": target_result.get("merge_sha"),
        "changed_paths": target_result.get("changed_paths", []),
        "checks": target_result.get("checks", []),
        "checks_passed": target_result.get("checks_passed") is True,
        "disposition": "executed",
        "stop_or_rollback_status": target_result["stop_or_rollback_status"],
        "target_repo_write_performed": target_result["target_repo_write_performed"],
        "event_type": target_result["event_type"],
        "event_at": target_result.get("event_at"),
        "pull_request_number": target_result.get("pull_request_number"),
        "pull_request_url": target_result.get("pull_request_url"),
        "actor": actor,
        "timestamp": utc_now(),
        "result": target_result,
    }


def update_case_record(case: dict[str, Any], plan: dict[str, Any],
                       record: dict[str, Any], target_result: dict[str, Any]) -> dict[str, Any]:
    pending = target_result["status"] == "pending"
    record_ref = f"data/executions/ledger.json#{record['execution_id']}"
    case["p3"].update({
        "execution_record_ref": record_ref,
        "decision_record_ref": plan["decision_record_ref"],
        "action_class": plan["action_class"],
        "repository_id": plan["target_repository"]["id"],
        "repository_full_name": plan["target_repository"]["full_name"],
        "measurement_contract_ref": plan["measurement_contract_ref"],
        "measurement_contract_sha256": plan["measurement_contract_sha256"],
        "proposal_id": plan["proposal_id"],
        "selected_option_id": plan["selected_option_id"],
    })
    case["owner_delegated_execution"] = {
        "status": "pending" if pending else "executed",
        "delegation_ref": DELEGATION_REF,
        "decision_record_ref": plan["decision_record_ref"],
        "execution_record_ref": record_ref,
        "project_id": plan["project_id"],
        "repository_id": plan["target_repository"]["id"],
        "repository_full_name": plan["target_repository"]["full_name"],
        "allowed_action_class": plan["action_class"],
        "action": target_result["action"],
        "target_repo_write_performed": True,
        "event_type": target_result["event_type"],
        "event_at": target_result.get("event_at"),
        "pull_request_number": target_result.get("pull_request_number"),
        "pull_request_url": target_result.get("pull_request_url"),
        "head_sha": target_result.get("head_sha"),
        "merge_sha": target_result.get("merge_sha"),
        "checks_passed": target_result["checks_passed"],
        "evidence_refs": plan["input_evidence_ids"],
        "stop_or_rollback_status": target_result["stop_or_rollback_status"],
        "limitation": "Auto-merge is enabled; target branch protection still controls final merge." if pending else None,
    }
    case["maintainer_approved_change"] = {
        "status": "not_observed",
        "event_type": "none",
        "event_at": None,
        "repository_ref": None,
        "object_ref": None,
        "actor_ref_pseudonymous": None,
        "github_actor_role": "unknown",
        "actor_role_evidence_ref": None,
        "proposal_link_ref": None,
        "action_change_category": "unknown",
        "evidence_refs": [],
        "manual_confirmation_used": False,
        "target_repo_write_performed": False,
    }
    return case


def persist_openstrategist_update(open_dir: Path, open_token: str, ec: Any,
                                  plan: dict[str, Any], context: dict[str, Any],
                                  record: dict[str, Any], case: dict[str, Any],
                                  case_path: Path) -> dict[str, Any]:
    run_command(["git", "fetch", "origin", "main"], open_dir, token=open_token)
    for relative, expected_digest in context["source_digests"].items():
        if relative == "__decision_records_listing__":
            names = run_command(["git", "ls-tree", "-r", "--name-only", "origin/main", "data/decision-records"], open_dir).splitlines()
            current_digest = canonical_sha256(sorted(name for name in names if name.endswith(".json")))
        else:
            current_digest = run_command(["bash", "-lc",
                f"set -o pipefail; git show origin/main:{relative} | sha256sum | cut -d ' ' -f1"], open_dir)
        need(current_digest == expected_digest, "openstrategist_authorization_source_changed")
    branch = f"feat/gate1-execution-{record['execution_id'].split(':')[-1][:12]}"
    existing_prs = gh_api(
        f"repos/{OPENSTRATEGIST_REPO}/pulls?state=all&head=mojtaba-arvin:{quote(branch, safe='')}&per_page=20",
        open_token, open_dir)
    marked = [item for item in existing_prs if record["execution_id"] in (item.get("body") or "")]
    need(len(marked) <= 1, "duplicate_execution_record_pr")
    if marked:
        pr = gh_api(f"repos/{OPENSTRATEGIST_REPO}/pulls/{marked[0]['number']}", open_token, open_dir)
        if pr.get("merged") is True:
            return {"status": "merged", "pull_request_number": pr["number"],
                    "pull_request_url": pr["html_url"]}
    else:
        run_command(["git", "checkout", "-B", branch, "origin/main"], open_dir)
        ledger_path = open_dir / "data/executions/ledger.json"
        ledger = ec.load_execution_ledger(ledger_path)
        existing = [item for item in ledger.get("records", [])
                    if item.get("execution_id") == record["execution_id"]]
        need(len(existing) <= 1, "duplicate_execution_record")
        if existing:
            need(existing[0].get("idempotency_key") == record["idempotency_key"],
                 "execution_record_idempotency_conflict")
            return {"status": "already_recorded", "pull_request_number": None,
                    "pull_request_url": None}
        ec.validate_execution_record(record)
        updated_ledger = ec.append_execution_record(ledger, record)
        write_json(ledger_path, updated_ledger)
        write_json(case_path, case)
        run_command(["git", "config", "user.name", "github-actions[bot]"], open_dir)
        run_command(["git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"], open_dir)
        run_command(["gh", "auth", "setup-git"], open_dir, token=open_token)
        run_command(["git", "add", str(ledger_path.relative_to(open_dir)),
                     str(case_path.relative_to(open_dir))], open_dir)
        run_command(["git", "commit", "-m", "feat(execution): record owner-delegated target action"], open_dir)
        run_command(["git", "push", "origin", branch], open_dir, token=open_token)
        pr = gh_api(f"repos/{OPENSTRATEGIST_REPO}/pulls", open_token, open_dir, method="POST",
                    body={"title": "feat(execution): record Gate 1 target action",
                          "head": branch, "base": "main",
                          "body": f"Record owner-delegated Gate 1 execution {record['execution_id']}.\n\n"
                                  f"Target: {record['repository_full_name']}\nAction: {record['action']}\n"
                                  f"Target PR: {record.get('pull_request_url') or ''}\n"
                                  f"Target issue: {(record.get('result') or {}).get('issue_url') or ''}\n"
                                  f"Decision: {record['decision_record_ref']}\n"
                                  f"Evidence digest: {plan['evidence_ledger_digest']}\n\n"
                                  "<!-- openstrategist-gate1-execution-record:v1 -->\n"
                                  "Submitted through the protected PR lifecycle; no direct main write."})
    run_command(["gh", "pr", "merge", str(pr["number"]), "--repo", OPENSTRATEGIST_REPO,
                 "--auto", "--squash"], open_dir, token=open_token)
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        readback = gh_api(f"repos/{OPENSTRATEGIST_REPO}/pulls/{pr['number']}", open_token, open_dir)
        if readback.get("merged") is True:
            return {"status": "merged", "pull_request_number": pr["number"],
                    "pull_request_url": pr["html_url"]}
        time.sleep(5)
    return {"status": "pending", "pull_request_number": pr["number"],
            "pull_request_url": pr["html_url"]}

def write_result(result: dict[str, Any]) -> None:
    path = Path(os.environ.get("RESULT_FILE", "target-execution-result.json"))
    write_json(path, result)
    print(json.dumps(result, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("inspect", "execute"), required=True)
    args = parser.parse_args()
    open_dir = Path(os.environ["OPENSTRATEGIST_DIR"]).resolve()
    open_token = os.environ["OPENSTRATEGIST_GH_TOKEN"]
    run_id = int(os.environ["PREFLIGHT_RUN_ID"])
    expected_preflight_request_id = os.environ["EXPECTED_PREFLIGHT_REQUEST_ID"]
    gateway_request_id = os.environ["GATEWAY_REQUEST_ID"]
    target_write_performed = False
    write_state = {"performed": False}
    plan = None
    try:
        plan, _, run = download_preflight(run_id, open_token, open_dir,
                                          expected_preflight_request_id, gateway_request_id)
        ec = import_execution_controller(open_dir)
        context = validate_openstrategist_state(plan, open_dir, ec)
        run_command(["git", "fetch", "origin", "main"], open_dir, token=open_token)
        for relative, expected_digest in context["source_digests"].items():
            if relative == "__decision_records_listing__":
                names = run_command(["git", "ls-tree", "-r", "--name-only", "origin/main", "data/decision-records"], open_dir).splitlines()
                current_digest = canonical_sha256(sorted(name for name in names if name.endswith(".json")))
            else:
                current_digest = run_command(["bash", "-lc",
                    f"set -o pipefail; git show origin/main:{relative} | sha256sum | cut -d ' ' -f1"], open_dir)
            need(current_digest == expected_digest, "openstrategist_authorization_source_changed")
        validate_cycle_capacity(plan, context, open_token, open_dir)
        if args.phase == "inspect":
            output = Path(os.environ["GITHUB_OUTPUT"])
            with output.open("a", encoding="utf-8") as handle:
                handle.write("target_owner=mojtaba-arvin\n")
                handle.write(f"target_repository={plan['target_repository']['full_name'].split('/', 1)[1]}\n")
                handle.write(f"target_action={plan['action']}\n")
            write_result({"status": "ready", "execution_id": plan["execution_id"],
                          "target_repository": plan["target_repository"]["full_name"],
                          "action": plan["action"], "preflight_head_sha": run["head_sha"]})
            return 0

        target_token = os.environ["TARGET_GH_TOKEN"]
        verify_target_repository(plan, target_token, open_dir)
        target_result = (execute_pull_request(plan, target_token, open_dir, write_state)
                         if plan["action"] == "pull_request.create"
                         else execute_issue_close(plan, target_token, open_dir, write_state))
        target_write_performed = write_state["performed"] or target_result.get("target_repo_write_performed") is True
        actor = gh_api("user", target_token, open_dir)
        record = build_execution_record(plan, context, target_result,
                                        {"id": actor.get("id"), "login": actor.get("login")})
        case = update_case_record(context["case"], plan, record, target_result)
        case_schema = load_json(open_dir / "schemas/strategic-pilot-case-v1.2.schema.json")
        errors = list(Draft202012Validator(case_schema, format_checker=FormatChecker()).iter_errors(case))
        need(not errors, "updated_case_schema_invalid")
        persistence = persist_openstrategist_update(open_dir, open_token, ec, plan, context, record,
                                                    case, context["case_path"])
        status = "completed" if target_result["status"] == "completed" and persistence["status"] in {"merged", "already_recorded"} else "pending"
        write_result({"status": status, "execution_id": plan["execution_id"],
                      "target_repository": plan["target_repository"]["full_name"],
                      "action": plan["action"], "target_result": target_result,
                      "execution_record_pr": persistence,
                      "target_repo_write_performed": True})
        return 0
    except Exception as exc:
        code = str(exc) if isinstance(exc, ConsumerError) else f"consumer_error:{type(exc).__name__}"
        failure = {"status": "blocked" if args.phase == "inspect" else "failed",
                   "reason": code,
                   "target_repo_write_performed": target_write_performed or write_state["performed"]}
        if plan:
            failure.update({"execution_id": plan.get("execution_id"),
                            "target_repository": plan.get("target_repository", {}).get("full_name"),
                            "action": plan.get("action")})
        write_result(failure)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
