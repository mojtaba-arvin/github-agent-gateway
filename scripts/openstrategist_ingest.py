#!/usr/bin/env python3
"""Collect bounded public GitHub evidence with exact-repository App tokens."""
from __future__ import annotations

import argparse
import hashlib
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.api_cli import write_usage_artifact
from gateway.api_usage import ApiUsageCollector, capture_api_usage

try:
    from scripts.openstrategist_collection import (
        CollectionError,
        GitHubAppClient,
        create_app_jwt,
        discover_public_repositories,
        is_recently_active_public_repository,
    )
except ModuleNotFoundError:
    from openstrategist_collection import (
        CollectionError,
        GitHubAppClient,
        create_app_jwt,
        discover_public_repositories,
        is_recently_active_public_repository,
    )

try:
    from scripts.openstrategist_exact_objects import collect_exact_objects, parse_exact_ids
except ModuleNotFoundError:
    from openstrategist_exact_objects import collect_exact_objects, parse_exact_ids

MAX_BATCH_SIZE = 5
DESTINATION_REPOSITORY = "mojtaba-arvin/openstrategist"
EVIDENCE_ROOT = "data/ingestion/github"
CANDIDATE_ROOT = "data/source-candidates/github"


def validate_json(path: Path, schema_path: Path) -> dict[str, Any]:
    try:
        from jsonschema import Draft202012Validator, FormatChecker
    except ImportError as exc:
        raise CollectionError("pinned jsonschema dependency is required") from exc
    payload = json.loads(path.read_text(encoding="utf-8"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(payload))
    if errors:
        raise CollectionError(f"schema validation failed ({len(errors)} errors)")
    return payload


def select_batch(repositories: list[dict[str, Any]], run_number: int, batch_size: int) -> list[dict[str, Any]]:
    if not repositories:
        return []
    if not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise ValueError(f"batch size must be between 1 and {MAX_BATCH_SIZE}")
    batches_per_cycle = (len(repositories) + batch_size - 1) // batch_size
    batch_index = (max(run_number, 1) - 1) % batches_per_cycle
    start = batch_index * batch_size
    return repositories[start : start + batch_size]


def collector_environment(token: str, usage_path: Path | None = None, collector_root: Path | None = None) -> dict[str, str]:
    environment = os.environ.copy()
    for key in (
        "GATEWAY_APP_PRIVATE_KEY",
        "GATEWAY_APP_ID",
        "GITHUB_TOKEN",
        "ACTIONS_RUNTIME_TOKEN",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    ):
        environment.pop(key, None)
    environment["GH_TOKEN"] = token
    environment["GITHUB_ACTIONS"] = "true"
    if collector_root is not None:
        environment["PYTHONPATH"] = str(collector_root)
    if usage_path is not None:
        environment["GATEWAY_API_USAGE_FILE"] = str(usage_path)
        environment["GATEWAY_API_USAGE_CREDENTIAL_KIND"] = "installation"
    return environment


def audit_bundle_file(bundle_path: Path, collector_root: Path) -> None:
    environment = os.environ.copy()
    for key in (
        "GATEWAY_APP_PRIVATE_KEY",
        "GATEWAY_APP_ID",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "ACTIONS_RUNTIME_TOKEN",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    ):
        environment.pop(key, None)
    try:
        subprocess.run(
            [
                sys.executable,
                str(collector_root / "scripts" / "audit_evidence_bundle.py"),
                str(bundle_path),
            ],
            cwd=collector_root,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.CalledProcessError:
        raise CollectionError("Evidence Bundle privacy audit failed") from None


def safe_bundle_filename(bundle_id: str) -> str:
    if not bundle_id or "/" in bundle_id:
        raise CollectionError("Evidence Bundle ID cannot be represented as a safe filename")
    return f"{bundle_id.replace(':', '-')}.json"

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def mark_candidate_unavailable(
    candidate: dict[str, Any], *, state: str, reason: str, observed_at: str | None = None
) -> dict[str, Any]:
    if state not in ("suspended", "unavailable"):
        raise ValueError("candidate availability state is not supported")
    if (
        candidate["lifecycle"]["state"] != state
        or candidate["lifecycle"].get("availability_reason") != reason
    ):
        candidate["lifecycle"]["state"] = state
        candidate["lifecycle"]["availability_reason"] = reason
        candidate["updated_at"] = observed_at or utc_now()
    return candidate


def mark_access_failures_unavailable(
    results: list[dict[str, Any]],
    existing_dir: Path | None,
    output_dir: Path,
    collector_root: Path,
) -> None:
    if existing_dir is None or not existing_dir.is_dir():
        return
    access_failures = {
        "github_credential_rejected",
        "github_permission_denied",
        "github_not_found_or_not_authorized",
        "source_scope_changed",
    }
    schema_path = collector_root / "schemas" / "source-candidate.schema.json"
    for item in results:
        if item.get("status") != "failed" or item.get("failure_code") not in access_failures:
            continue
        candidate_path = existing_dir / f"{item['repository_id']}.json"
        if not candidate_path.is_file():
            continue
        candidate = validate_json(candidate_path, schema_path)
        candidate = mark_candidate_unavailable(
            candidate,
            state="unavailable",
            reason="exact-repository read access or public visibility recheck failed; exact cause is unknown",
        )
        output_path = output_dir / f"{item['repository_id']}.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(candidate, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        item["status"] = "unavailable"
        item["coverage_gaps"] = 1
        item["failure_code"] = "source_access_unavailable"


def reconcile_unseen_candidates(
    existing_dir: Path | None,
    output_dir: Path,
    collector_root: Path,
    active_repository_ids: set[int],
    active_installation_ids: set[int],
    suspended_installation_ids: set[int],
    unavailable_installation_ids: set[int] | None = None,
    unavailable_installation_errors: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    if existing_dir is None or not existing_dir.is_dir():
        return []
    schema_path = collector_root / "schemas" / "source-candidate.schema.json"
    results: list[dict[str, Any]] = []
    for path in sorted(existing_dir.glob("*.json")):
        if not path.stem.isdigit() or int(path.stem) in active_repository_ids:
            continue
        candidate = validate_json(path, schema_path)
        raw_installation_id = candidate["provenance"].get("installation_id")
        installation_id = int(raw_installation_id) if isinstance(raw_installation_id, str) and raw_installation_id.isdigit() else None
        if installation_id is not None and installation_id in suspended_installation_ids:
            state = "suspended"
            reason = "source installation is suspended; repository access is unavailable"
        elif installation_id is not None and unavailable_installation_ids and installation_id in unavailable_installation_ids:
            state = "unavailable"
            failure_code = (unavailable_installation_errors or {}).get(
                installation_id, "installation_inventory_unavailable"
            )
            reason = f"source installation repository inventory unavailable ({failure_code})"
        elif installation_id is not None and installation_id in active_installation_ids:
            state = "unavailable"
            reason = "repository is absent from the current eligible public inventory (recent activity, visibility, archive, fork, or selection may have changed); exact cause is unknown"
        else:
            state = "unavailable"
            reason = "source installation is absent from the current active inventory; exact cause is unknown"
        candidate = mark_candidate_unavailable(candidate, state=state, reason=reason)
        output_path = output_dir / f"{path.stem}.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(candidate, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        results.append({
            "repository_id": int(path.stem),
            "full_name": candidate.get("display_name", "unknown"),
            "status": state,
            "evidence_count": 0,
            "coverage_gaps": 1,
            "failure_code": "source_scope_unavailable",
            "failure_reason": reason,
        })
    return results


def merge_candidate_state(
    candidate: dict[str, Any], existing: dict[str, Any] | None
) -> dict[str, Any]:
    if existing is None:
        return candidate
    signature_fields = ("display_name", "source_resources", "associations", "classification")
    new_signature = {key: candidate[key] for key in signature_fields}
    new_signature["installation_id"] = candidate["provenance"].get("installation_id")
    old_signature = {key: existing[key] for key in signature_fields}
    old_signature["installation_id"] = existing["provenance"].get("installation_id")
    candidate["created_at"] = existing["created_at"]
    candidate["lifecycle"]["first_seen_at"] = existing["lifecycle"]["first_seen_at"]
    if new_signature == old_signature and existing["lifecycle"]["state"] == "active":
        return existing
    candidate["updated_at"] = candidate["provenance"]["observed_at"]
    candidate["lifecycle"]["last_seen_at"] = candidate["updated_at"]
    return candidate


def checkpoint_for(
    bundle: dict[str, Any], repository_id: int, run_id: str,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if existing is not None and existing.get("bundle_id") == bundle["bundle_id"]:
        return existing
    return {
        "schema_version": 1,
        "repository_id": str(repository_id),
        "project_id": bundle["project_id"],
        "bundle_id": bundle["bundle_id"],
        "evidence_count": len(bundle["evidence"]),
        "last_changed_run_id": str(run_id),
    }


def safe_failure_code(exc: Exception) -> str:
    message = str(exc).lower()
    if "rate limit" in message or "http 429" in message:
        return "github_rate_limited"
    if "http 401" in message:
        return "github_credential_rejected"
    if "http 403" in message:
        return "github_permission_denied"
    if "http 404" in message:
        return "github_not_found_or_not_authorized"
    if "http 5" in message or "temporarily unavailable" in message:
        return "github_transient_server_error"
    if "transport" in message:
        return "github_transport_error"
    if "schema validation" in message:
        return "evidence_schema_invalid"
    if "privacy audit" in message:
        return "evidence_privacy_audit_failed"
    if "identity" in message or "visibility" in message:
        return "source_scope_changed"
    if isinstance(exc, (subprocess.TimeoutExpired, TimeoutError)):
        return "collector_timeout"
    if isinstance(exc, subprocess.CalledProcessError):
        return "collector_execution_failed"
    if isinstance(exc, (OSError,)):
        return "collector_io_error"
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_json_response"
    return type(exc).__name__


def markdown_summary(summary: dict[str, Any]) -> str:
    lines = [
        "# OpenStrategist automated collection",
        "",
        f"- Gateway run: `{summary['run_id']}` (attempt {summary['run_attempt']})",
        f"- Public repositories discovered: {summary['discovered']}",
        f"- Requested repository IDs: {summary.get('requested', summary['selected'])}",
        f"- Currently eligible and selected: {summary['selected']}",
        f"- Successfully collected: {summary['succeeded']}",
        f"- Failed or unavailable: {summary['failed']}",
        f"- Skipped because not currently eligible: {summary.get('skipped', 0)}",
        f"- Evidence records: {summary['evidence_count']}",
        f"- Active App installations: {summary.get('source_discovery', {}).get('active_installations', 'unknown')}",
        f"- Eligible App installations: {summary.get('source_discovery', {}).get('eligible_installations', 'unknown')}",
        f"- Unavailable installation inventories: {summary.get('source_discovery', {}).get('unavailable_installations', 'unknown')}",
        f"- Installation inventory failure codes: {', '.join(summary.get('source_discovery', {}).get('unavailable_installation_failure_codes', [])) or 'none'}",
        "",
        "## Per-source result",
        "",
        "| Repository ID | Public repository | Result | Evidence | Coverage gaps | Failure code | Failure detail |",
        "|---:|---|---|---:|---:|---|---|",
    ]
    for item in summary["results"]:
        name = item.get("full_name", "unknown")
        if isinstance(name, str) and "/" in name and all(part.replace("-", "").replace("_", "").replace(".", "").isalnum() for part in name.split("/", 1)):
            label = f"[{name}](https://github.com/{name})"
        else:
            label = "unavailable"
        detail = str(item.get("failure_reason") or "—").replace("|", "/").replace("\\n", " ").replace("\\r", " ")[:160]
        lines.append(
            f"| {item.get('repository_id', '—')} | {label} | {item['status']} | "
            f"{item.get('evidence_count', 0)} | {item.get('coverage_gaps', 0)} | {item.get('failure_code', '—')} | {detail} |"
        )
    lines.extend(["", "Only public, non-fork, non-archived repositories pushed within the previous 14 days are eligible. Only minimized metadata and evidence are included; no source code, free-text Issue/PR content, credentials, or private payloads are exported.", ""])
    return "\n".join(lines)


def owner_portfolio_repository_ids(
    destination_root: Path,
    *,
    expected_owner_id: int | None = None,
    expected_owner_login: str | None = None,
) -> set[int]:
    """Derive provisional-source scope and bind it to the authenticated Gateway requester."""
    manifest_path = destination_root / "data" / "portfolio" / "manifest.json"
    policy_path = destination_root / "policies" / "autonomy" / "v1" / "self-owned-pilot.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("the current owner portfolio manifest or autonomy policy is unavailable or invalid") from exc

    if not isinstance(manifest, dict) or not isinstance(policy, dict):
        raise ValueError("the owner portfolio manifest or autonomy policy has an invalid shape")
    owner = manifest.get("owner")
    policy_owner = policy.get("owner")
    scope = policy.get("scope")
    operations = policy.get("operations")
    if manifest.get("inventory_state") != "complete" or not isinstance(manifest.get("repositories"), list):
        raise ValueError("the owner portfolio manifest must be complete")
    if (
        not isinstance(owner, dict)
        or type(owner.get("github_user_id")) is not int
        or not isinstance(owner.get("login"), str)
        or not isinstance(policy_owner, dict)
        or type(policy_owner.get("github_user_id")) is not int
        or not isinstance(policy_owner.get("login"), str)
        or not isinstance(scope, dict)
    ):
        raise ValueError("the owner portfolio identity or autonomy scope is invalid")
    if owner["github_user_id"] != policy_owner["github_user_id"] or owner["login"].casefold() != policy_owner["login"].casefold():
        raise ValueError("the portfolio owner does not match the autonomy policy owner")
    if expected_owner_id is not None or expected_owner_login is not None:
        if (
            type(expected_owner_id) is not int or expected_owner_id <= 0
            or not isinstance(expected_owner_login, str) or not expected_owner_login.strip()
        ):
            raise ValueError("the trusted Gateway requester identity is invalid")
        if (
            owner["github_user_id"] != expected_owner_id
            or owner["login"].casefold() != expected_owner_login.casefold()
        ):
            raise ValueError("the owner portfolio identity does not match the trusted Gateway requester")
    if scope.get("repository_selection") != "owner_owned" or scope.get("include_private") is not False or scope.get("include_archived") is not False or scope.get("require_verified_owner") is not True:
        raise ValueError("the autonomy policy does not authorize verified public owner-owned collection")
    if policy.get("status") != "enabled" or not isinstance(operations, dict) or "evidence.collect" not in operations.get("allowed", []):
        raise ValueError("the autonomy policy does not enable evidence collection")

    allowlist = scope.get("allowlist", [])
    denylist = scope.get("denylist", [])
    if not isinstance(allowlist, list) or not all(isinstance(item, str) for item in allowlist):
        raise ValueError("the autonomy policy allowlist is invalid")
    if not isinstance(denylist, list) or not all(isinstance(item, str) for item in denylist):
        raise ValueError("the autonomy policy denylist is invalid")

    result: set[int] = set()
    seen: set[int] = set()
    for repository in manifest["repositories"]:
        if not isinstance(repository, dict):
            raise ValueError("the owner portfolio manifest contains an invalid repository entry")
        raw_id = repository.get("repository_id")
        if not isinstance(raw_id, str) or not raw_id.isdigit() or int(raw_id) <= 0:
            raise ValueError("the owner portfolio manifest contains an invalid repository ID")
        repository_id = int(raw_id)
        if repository_id in seen:
            raise ValueError("the owner portfolio manifest contains duplicate repository IDs")
        seen.add(repository_id)
        repository_owner = repository.get("owner")
        if not isinstance(repository_owner, dict):
            raise ValueError("the owner portfolio manifest contains an invalid repository owner")
        if (
            type(repository_owner.get("github_user_id")) is not int
            or not isinstance(repository_owner.get("login"), str)
            or repository_owner["github_user_id"] != owner["github_user_id"]
            or repository_owner["login"].casefold() != owner["login"].casefold()
        ):
            raise ValueError("the owner portfolio manifest contains a repository with an unverified owner")
        full_name = repository.get("full_name")
        if not isinstance(full_name, str) or "/" not in full_name:
            raise ValueError("the owner portfolio manifest contains an invalid public repository locator")
        if (
            repository.get("eligible_for_collection") is not True
            or repository.get("access_scope") != "owner"
            or repository.get("visibility") != "public"
            or repository.get("archived") is not False
            or repository.get("disabled") is not False
            or repository.get("lifecycle_state") != "active"
        ):
            continue
        if allowlist and full_name not in allowlist:
            continue
        if full_name in denylist:
            continue
        result.add(repository_id)
    if not result:
        raise ValueError("the current autonomy policy and owner manifest produce no eligible source repositories")
    return result


def allowlisted_repository_ids(
    collector_root: Path,
    destination_root: Path | None = None,
    *,
    expected_owner_id: int | None = None,
    expected_owner_login: str | None = None,
) -> set[int]:
    """Union explicit project mappings with requester-bound provisional owner sources."""
    mapping_root = destination_root if destination_root is not None else collector_root
    mapping_path = mapping_root / "data" / "projects" / "collector-map.json"
    try:
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("the reviewed collector map is unavailable or invalid") from exc
    projects = mapping.get("projects") if isinstance(mapping, dict) else None
    if not isinstance(projects, list):
        raise ValueError("the reviewed collector map has no project list")
    result: set[int] = set()
    for project in projects:
        if not isinstance(project, dict) or not isinstance(project.get("repository_ids"), list):
            raise ValueError("the reviewed collector map contains an invalid project entry")
        for value in project["repository_ids"]:
            if isinstance(value, str) and value.isdigit():
                repository_id = int(value)
            elif type(value) is int and value > 0:
                repository_id = value
            else:
                raise ValueError("the reviewed collector map contains an invalid repository ID")
            if repository_id <= 0 or repository_id in result:
                raise ValueError("the reviewed collector map contains duplicate or invalid repository IDs")
            result.add(repository_id)
    if destination_root is not None:
        result.update(owner_portfolio_repository_ids(
            destination_root,
            expected_owner_id=expected_owner_id,
            expected_owner_login=expected_owner_login,
        ))
    if not result:
        raise ValueError("the reviewed collector map and owner policy have no allowlisted repository IDs")
    return result


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collector-root", required=True, type=Path)
    parser.add_argument("--destination-root", type=Path, help="Current OpenStrategist checkout containing the owner manifest and autonomy policy")
    parser.add_argument("--expected-owner-id", type=int, help="Authenticated Gateway requester GitHub user ID")
    parser.add_argument("--expected-owner-login", help="Authenticated Gateway requester login")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--summary-json", required=True, type=Path)
    parser.add_argument("--summary-markdown", required=True, type=Path)
    parser.add_argument("--existing-candidates-dir", type=Path)
    parser.add_argument("--existing-checkpoints-dir", type=Path)
    parser.add_argument("--batch-size", type=int, default=MAX_BATCH_SIZE)
    parser.add_argument("--run-number", type=int, default=1)
    parser.add_argument("--max-pages-per-endpoint", type=int, default=1)
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", "local"))
    parser.add_argument("--run-attempt", default=os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    parser.add_argument("--exact-source-repository-ids", default="")
    parser.add_argument("--exact-object-numbers", default="")
    parser.add_argument("--exact-workflow-run-ids", default="")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= MAX_BATCH_SIZE:
        parser.error(f"--batch-size must be between 1 and {MAX_BATCH_SIZE}")
    if args.max_pages_per_endpoint != 1:
        parser.error("the approved OpenStrategist collector scope permits exactly one page per endpoint")

    try:
        exact_repository_ids = parse_exact_ids(
            args.exact_source_repository_ids, field="--exact-source-repository-ids", maximum=5
        )
        exact_object_numbers = parse_exact_ids(
            args.exact_object_numbers, field="--exact-object-numbers"
        )
        exact_workflow_run_ids = parse_exact_ids(
            args.exact_workflow_run_ids, field="--exact-workflow-run-ids"
        )
        if args.destination_root is not None and (args.expected_owner_id is None or not args.expected_owner_login):
            raise ValueError("the authenticated Gateway requester identity is required with the destination owner policy")
        allowed_repository_ids = allowlisted_repository_ids(
            args.collector_root,
            args.destination_root,
            expected_owner_id=args.expected_owner_id,
            expected_owner_login=args.expected_owner_login,
        )
        if not exact_repository_ids:
            raise ValueError("exact source repository IDs are required; batch discovery is disabled")
        if not set(exact_repository_ids).issubset(allowed_repository_ids):
            raise ValueError("requested source repository IDs must be a subset of the reviewed project map and owner-policy allowlist")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    app_id = os.environ.get("GATEWAY_APP_ID", "")
    private_key = os.environ.get("GATEWAY_APP_PRIVATE_KEY", "")
    try:
        app_jwt = create_app_jwt(app_id, private_key)
        app_client = GitHubAppClient(app_jwt, credential_kind="app_jwt")
        inventory = discover_public_repositories(app_client)
    except CollectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    repositories = [
        repository
        for installation in inventory["installations"]
        for repository in installation["repositories"]
    ]
    repositories.sort(key=lambda item: (item["repository_id"], item["full_name"].lower()))

    if exact_object_numbers or exact_workflow_run_ids:
        try:
            summary = collect_exact_objects(
                app_client=app_client,
                inventory=inventory,
                collector_root=args.collector_root,
                output_dir=args.output_dir,
                repository_ids=exact_repository_ids,
                object_numbers=exact_object_numbers,
                workflow_run_ids=exact_workflow_run_ids,
                existing_checkpoints_dir=args.existing_checkpoints_dir,
                run_id=str(args.run_id),
                run_attempt=str(args.run_attempt),
            )
            for bundle_path in sorted((args.output_dir / "bundles").glob("**/*.json")):
                audit_bundle_file(bundle_path, args.collector_root)
        except (CollectionError, OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"ERROR: exact-object collection failed ({safe_failure_code(exc)})", file=sys.stderr)
            return 2
        args.summary_json.parent.mkdir(parents=True, exist_ok=True)
        args.summary_json.write_text(
            json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        args.summary_markdown.parent.mkdir(parents=True, exist_ok=True)
        args.summary_markdown.write_text(markdown_summary(summary), encoding="utf-8")
        print(
            f"OpenStrategist exact collection: repositories={summary['selected']} "
            f"succeeded={summary['succeeded']} failed={summary['failed']} "
            f"evidence={summary['evidence_count']}"
        )
        return 0 if summary["failed"] == 0 else 2

    requested_ids = set(exact_repository_ids)
    selected = [
        repository for repository in repositories
        if repository["repository_id"] in requested_ids
    ]
    selected_ids = {repository["repository_id"] for repository in selected}
    missing_live_ids = requested_ids - selected_ids
    if (exact_object_numbers or exact_workflow_run_ids) and missing_live_ids:
        print("ERROR: exact-object collection requires every requested repository to be currently eligible in the Gateway App inventory.", file=sys.stderr)
        return 2
    selected.sort(key=lambda item: (item["repository_id"], item["full_name"].lower()))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "bundles").mkdir(exist_ok=True)
    (args.output_dir / "candidates").mkdir(exist_ok=True)
    (args.output_dir / "checkpoints").mkdir(exist_ok=True)

    results: list[dict[str, Any]] = []
    evidence_count = 0
    for repository_id in sorted(missing_live_ids):
        existing_candidate = (
            args.existing_candidates_dir / f"{repository_id}.json"
            if args.existing_candidates_dir else None
        )
        if existing_candidate is None or not existing_candidate.is_file():
            results.append({
                "repository_id": repository_id,
                "full_name": "unavailable",
                "status": "skipped",
                "evidence_count": 0,
                "coverage_gaps": 1,
                "failure_code": "source_not_currently_eligible",
            })
    for repository in selected:
        repository_id = repository["repository_id"]
        full_name = repository["full_name"]
        result: dict[str, Any] = {
            "repository_id": repository_id,
            "full_name": full_name,
            "status": "failed",
            "evidence_count": 0,
            "coverage_gaps": 0,
        }
        try:
            token = app_client.create_installation_token(
                repository["installation_id"], repository_ids=[repository_id]
            )
            source_client = GitHubAppClient(token, credential_kind="installation")
            metadata, _ = source_client.request("GET", f"/repos/{full_name}")
            if (
                not isinstance(metadata, dict)
                or metadata.get("id") != repository_id
                or not is_recently_active_public_repository(metadata)
            ):
                raise CollectionError("source identity or public visibility changed; collection denied")

            source_output = args.output_dir / "source" / str(repository_id)
            source_output.mkdir(parents=True, exist_ok=True)
            bundle_dir = source_output / "bundles"
            bundle_dir.mkdir(exist_ok=True)
            candidate_path = source_output / "source-candidate.json"
            environment = collector_environment(token, source_output / "api-usage.json", args.collector_root)
            command = [
                sys.executable,
                str(args.collector_root / "scripts" / "github_collector.py"),
                "--repository", full_name,
                "--repository-id", str(repository_id),
                "--project-id", f"github-repository-{repository_id}",
                "--candidate-output", str(candidate_path),
                "--installation-id", str(repository["installation_id"]),
                "--output-dir", str(bundle_dir),
                "--max-pages-per-endpoint", str(args.max_pages_per_endpoint),
                "--max-pr-checks", "5",
            ]
            subprocess.run(
                command,
                cwd=args.collector_root,
                env=environment,
                check=True,
                capture_output=True,
                text=True,
                timeout=300,
            )
            candidate = validate_json(candidate_path, args.collector_root / "schemas" / "source-candidate.schema.json")
            existing_candidate = None
            if args.existing_candidates_dir:
                existing_candidate_path = args.existing_candidates_dir / f"{repository_id}.json"
                if existing_candidate_path.is_file():
                    existing_candidate = validate_json(
                        existing_candidate_path, args.collector_root / "schemas" / "source-candidate.schema.json"
                    )
            candidate = merge_candidate_state(candidate, existing_candidate)
            candidate_path.write_text(json.dumps(candidate, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            candidate = validate_json(candidate_path, args.collector_root / "schemas" / "source-candidate.schema.json")

            bundle_paths = sorted(bundle_dir.glob("bundle-*.json"))
            if len(bundle_paths) != 1:
                raise CollectionError("collector did not produce exactly one Evidence Bundle")
            bundle = validate_json(bundle_paths[0], args.collector_root / "schemas" / "evidence-bundle.schema.json")
            audit_bundle_file(bundle_paths[0], args.collector_root)
            if candidate["project_id"] != bundle["project_id"] or candidate["source_resources"][0]["resource_id"] != str(repository_id):
                raise CollectionError("candidate and Evidence Bundle source identity mismatch")

            destination_bundle_dir = args.output_dir / "bundles" / str(repository_id)
            destination_bundle_dir.mkdir(parents=True, exist_ok=True)
            destination_bundle = destination_bundle_dir / safe_bundle_filename(bundle["bundle_id"])
            destination_bundle.write_bytes(bundle_paths[0].read_bytes())
            destination_candidate = args.output_dir / "candidates" / f"{repository_id}.json"
            destination_candidate.write_bytes(candidate_path.read_bytes())

            existing_checkpoint = None
            if args.existing_checkpoints_dir:
                existing_checkpoint_path = args.existing_checkpoints_dir / f"{repository_id}.json"
                if existing_checkpoint_path.is_file():
                    existing_checkpoint = json.loads(existing_checkpoint_path.read_text(encoding="utf-8"))
            checkpoint = checkpoint_for(bundle, repository_id, str(args.run_id), existing_checkpoint)
            checkpoint_path = args.output_dir / "checkpoints" / f"{repository_id}.json"
            checkpoint_path.write_text(json.dumps(checkpoint, indent=2, sort_keys=True) + "\n", encoding="utf-8")

            gaps = sum(1 for item in bundle["coverage"] if item["status"] in ("partial", "unavailable", "unknown"))
            result.update({
                "status": "collected",
                "evidence_count": len(bundle["evidence"]),
                "coverage_gaps": gaps,
                "bundle_id": bundle["bundle_id"],
                "bundle_sha256": sha256_file(destination_bundle),
                "candidate_sha256": sha256_file(destination_candidate),
            })
            evidence_count += len(bundle["evidence"])
        except (CollectionError, OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            result["status"] = "failed"
            result["failure_code"] = safe_failure_code(exc)
        results.append(result)

    mark_access_failures_unavailable(
        results,
        args.existing_candidates_dir,
        args.output_dir / "candidates",
        args.collector_root,
    )
    reconciled = reconcile_unseen_candidates(
        args.existing_candidates_dir,
        args.output_dir / "candidates",
        args.collector_root,
        {item["repository_id"] for item in repositories},
        set(inventory.get("active_installation_ids", [])),
        set(inventory.get("suspended_installation_ids", [])),
        set(inventory.get("unavailable_installation_ids", [])),
        {
            int(item["installation_id"]): str(item["failure_code"])
            for item in inventory.get("unavailable_installation_errors", [])
            if isinstance(item, dict)
            and type(item.get("installation_id")) is int
            and isinstance(item.get("failure_code"), str)
        },
    )
    results.extend(reconciled)

    summary = {
        "schema_version": 1,
        "run_id": str(args.run_id),
        "run_attempt": str(args.run_attempt),
        "discovered": len(repositories),
        "requested": len(exact_repository_ids),
        "selected": len(selected),
        "succeeded": sum(item["status"] == "collected" for item in results),
        "failed": sum(item["status"] in ("failed", "unavailable") for item in results),
        "skipped": sum(item["status"] == "skipped" for item in results),
        "evidence_count": evidence_count,
        "source_discovery": {
            "active_installations": inventory.get("active_installation_count", len(inventory.get("active_installation_ids", []))),
            "eligible_installations": inventory.get("eligible_installation_count", inventory.get("installation_count", 0)),
            "unavailable_installations": inventory.get("unavailable_installation_count", len(inventory.get("unavailable_installation_ids", []))),
            "unavailable_installation_failure_codes": sorted({
                str(item.get("failure_code"))
                for item in inventory.get("unavailable_installation_errors", [])
                if isinstance(item, dict) and isinstance(item.get("failure_code"), str)
            }),
        },
        "results": results,
        "destination_repository": DESTINATION_REPOSITORY,
        "evidence_root": EVIDENCE_ROOT,
        "candidate_root": CANDIDATE_ROOT,
    }
    args.summary_json.parent.mkdir(parents=True, exist_ok=True)
    args.summary_json.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    args.summary_markdown.parent.mkdir(parents=True, exist_ok=True)
    args.summary_markdown.write_text(markdown_summary(summary), encoding="utf-8")
    print(
        f"OpenStrategist collection: discovered={summary['discovered']} selected={summary['selected']} "
        f"succeeded={summary['succeeded']} failed={summary['failed']} evidence={evidence_count}"
    )
    return 0


def main() -> int:
    usage = ApiUsageCollector("openstrategist.evidence_ingestion", "OPENSTRATEGIST-SOURCE")
    try:
        with capture_api_usage(usage):
            return _main()
    finally:
        write_usage_artifact(usage)


if __name__ == "__main__":
    raise SystemExit(main())
