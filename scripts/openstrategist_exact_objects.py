"""Exact-object GitHub evidence collection for the OpenStrategist Gateway path.

Only immutable repository IDs and exact issue/PR/workflow-run locators are accepted.
The collector exports minimized structured metadata; it never exports free text.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

try:
    from scripts.openstrategist_collection import CollectionError, GitHubAppClient, is_recently_active_public_repository
except ModuleNotFoundError:
    from openstrategist_collection import CollectionError, GitHubAppClient, is_recently_active_public_repository


MAX_EXACT_REPOSITORIES = 25
MAX_EXACT_OBJECTS_PER_KIND = 100


def parse_exact_ids(raw: str, *, field: str, maximum: int = MAX_EXACT_OBJECTS_PER_KIND) -> list[int]:
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{field} must be a JSON array of positive integers") from exc
    if not isinstance(values, list) or len(values) > maximum:
        raise ValueError(f"{field} must be an array with at most {maximum} entries")
    if any(type(value) is not int or value <= 0 for value in values):
        raise ValueError(f"{field} entries must be positive integers")
    if len(set(values)) != len(values):
        raise ValueError(f"{field} must not contain duplicate identifiers")
    return values


def _milestone(item: dict[str, Any]) -> dict[str, Any] | None:
    value = item.get("milestone")
    if not isinstance(value, dict):
        return None
    return {
        key: value[key]
        for key in ("id", "number", "state", "created_at", "updated_at", "due_on", "closed_at")
        if key in value
    }


def _labels(item: dict[str, Any]) -> list[str]:
    labels = item.get("labels")
    if not isinstance(labels, list):
        return []
    return sorted(
        label["name"] for label in labels
        if isinstance(label, dict) and isinstance(label.get("name"), str)
    )


def _safe_error(exc: Exception) -> str:
    message = str(exc).lower()
    if "http 404" in message:
        return "exact source object is not available to the installed App"
    if "http 403" in message:
        return "the installed App is not permitted to read this exact source object"
    if "rate limit" in message or "http 429" in message:
        return "GitHub API rate limit prevented this exact-object query"
    if "http 401" in message:
        return "the exact-repository installation token was rejected"
    return "the exact-object query failed; inspect the sanitized workflow result"


def _coverage(
    collector: Any,
    repository_name: str,
    repository_id: int,
    scope: str,
    request_url: str,
    *,
    status: str,
    reason: str | None,
    cursor: str | None = None,
) -> dict[str, Any]:
    observed = collector.utc_now()
    return {
        "source_ref": collector.source_ref(repository_name, str(repository_id)),
        "scope": scope,
        "status": status,
        "reason": reason,
        "observed_from": observed,
        "observed_to": observed,
        "cursor": cursor,
        **collector.query_provenance(
            str(repository_id), scope, request_url, max_pages=1,
            status=status, reason=reason, cursor=cursor,
        ),
    }


def _evidence(
    collector: Any,
    repository_id: int,
    kind: str,
    item: dict[str, Any],
    *,
    project_id: str,
    observed_at: str,
    coverage_status: str,
    coverage_reason: str | None,
    extra_payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    record = collector.make_evidence(
        str(repository_id), kind, item, project_id=project_id,
        observed_at=observed_at, recorded_at=observed_at,
        capture_method="github_actions",
        coverage_status=coverage_status, coverage_reason=coverage_reason,
    )
    if record is None:
        return None
    if extra_payload:
        record["payload"].update(extra_payload)
    payload_digest = collector.sha256_text(collector.canonical_json(record["payload"]))
    record["provenance"]["payload_digest"] = "sha256:" + payload_digest
    object_id = str(record["source"]["object_id"])
    record["evidence_id"] = "github:sha256:" + collector.sha256_text(
        f"{repository_id}|{kind}|{object_id}|{payload_digest}|{collector.NORMALIZER_VERSION}"
    )
    return record


def _linked_prs_from_timeline(events: Any) -> list[dict[str, Any]]:
    if not isinstance(events, list):
        return []
    linked: dict[tuple[int | None, int], dict[str, Any]] = {}
    for event in events:
        if not isinstance(event, dict) or event.get("event") != "cross-referenced":
            continue
        source = event.get("source") if isinstance(event.get("source"), dict) else {}
        issue = source.get("issue") if isinstance(source.get("issue"), dict) else {}
        if "pull_request" not in issue or type(issue.get("number")) is not int or type(issue.get("id")) is not int:
            continue
        repository = issue.get("repository") if isinstance(issue.get("repository"), dict) else {}
        repository_id = repository.get("id") if type(repository.get("id")) is int else None
        key = (repository_id, issue["number"])
        linked[key] = {
            "id": issue["id"],
            "number": issue["number"],
            **({"repository_id": repository_id} if repository_id else {}),
            "state": issue.get("state"),
            "created_at": issue.get("created_at"),
            "updated_at": issue.get("updated_at"),
            "closed_at": issue.get("closed_at"),
            "merged_at": issue.get("pull_request", {}).get("merged_at")
            if isinstance(issue.get("pull_request"), dict) else None,
        }
    return [linked[key] for key in sorted(linked, key=lambda value: (value[0] or 0, value[1]))]


def _check_runs(
    client: GitHubAppClient,
    collector: Any,
    full_name: str,
    repository_id: int,
    project_id: str,
    observed_at: str,
    check_runs_path: str,
    coverage: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    url = "https://api.github.com" + check_runs_path
    scope = "exact:check_runs:" + check_runs_path.split("/check-runs", 1)[0].rsplit("/", 1)[-1]
    try:
        payload, headers = client.request("GET", check_runs_path)
        items = payload.get("check_runs", []) if isinstance(payload, dict) else []
        if not isinstance(items, list):
            raise CollectionError("GitHub returned an invalid check-runs collection")
        status = "partial" if headers.get("link") else "complete_for_declared_scope"
        reason = "check-run pagination is capped at one exact response page" if headers.get("link") else None
        cursor = "page=1" if headers.get("link") else None
        coverage.append(_coverage(
            collector, full_name, repository_id, scope, url,
            status=status, reason=reason, cursor=cursor,
        ))
        linked = []
        for item in items:
            if not isinstance(item, dict):
                continue
            record = _evidence(
                collector, repository_id, "check_run", item, project_id=project_id,
                observed_at=observed_at, coverage_status=status, coverage_reason=reason,
            )
            if record:
                evidence.append(record)
            app = item.get("app") if isinstance(item.get("app"), dict) else {}
            linked.append({
                "id": item.get("id"),
                "name": item.get("name"),
                "status": item.get("status"),
                "conclusion": item.get("conclusion"),
                "started_at": item.get("started_at"),
                "completed_at": item.get("completed_at"),
                "head_sha": item.get("head_sha"),
                "app_slug": app.get("slug"),
            })
        return linked
    except (CollectionError, ValueError) as exc:
        coverage.append(_coverage(
            collector, full_name, repository_id, scope, url,
            status="unavailable", reason=_safe_error(exc),
        ))
        return []


def _status_contexts(
    client: GitHubAppClient,
    collector: Any,
    full_name: str,
    repository_id: int,
    project_id: str,
    observed_at: str,
    head_sha: str,
    coverage: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
) -> int:
    owner, name = full_name.split("/", 1)
    query = """
    query($owner: String!, $name: String!, $sha: GitObjectID!) {
      repository(owner: $owner, name: $name) {
        object(oid: $sha) {
          ... on Commit {
            oid
            statusCheckRollup {
              state
              contexts(first: 100) {
                totalCount
                nodes {
                  __typename
                  ... on StatusContext {
                    id
                    context
                    state
                    createdAt
                  }
                }
                pageInfo {
                  hasNextPage
                  endCursor
                }
              }
            }
          }
        }
      }
    }
    """
    request_url = "https://api.github.com/graphql"
    scope = f"exact:commit_statuses:{head_sha}"
    try:
        payload, _ = client.request(
            "POST",
            "/graphql",
            {"query": query, "variables": {"owner": owner, "name": name, "sha": head_sha}},
        )
        if not isinstance(payload, dict) or payload.get("errors"):
            raise CollectionError("GitHub statusCheckRollup query failed")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        repository = data.get("repository") if isinstance(data.get("repository"), dict) else {}
        commit = repository.get("object") if isinstance(repository.get("object"), dict) else {}
        if commit.get("oid") != head_sha:
            raise CollectionError("statusCheckRollup returned a different commit")
        rollup = commit.get("statusCheckRollup")
        if not isinstance(rollup, dict):
            raise CollectionError("statusCheckRollup is unavailable for the exact commit")
        contexts = rollup.get("contexts")
        if not isinstance(contexts, dict) or not isinstance(contexts.get("nodes"), list):
            raise CollectionError("statusCheckRollup contexts are malformed")
        page_info = contexts.get("pageInfo")
        if not isinstance(page_info, dict) or type(page_info.get("hasNextPage")) is not bool:
            raise CollectionError("statusCheckRollup pagination metadata is missing")
        has_next = page_info["hasNextPage"]
        nodes = contexts["nodes"]
        total_context_count = contexts.get("totalCount")
        rollup_state = rollup.get("state")
        if type(total_context_count) is not int or total_context_count < len(nodes):
            raise CollectionError("statusCheckRollup total context count is invalid")
        if not isinstance(rollup_state, str) or not rollup_state:
            raise CollectionError("statusCheckRollup state is missing")
        status_nodes = [node for node in nodes if isinstance(node, dict) and node.get("__typename") == "StatusContext"]
        status = "partial" if has_next else "complete_for_declared_scope"
        if has_next:
            reason = "statusCheckRollup contexts are capped at one exact response page"
        elif not status_nodes:
            reason = "statusCheckRollup returned zero StatusContext nodes; explicit empty-context result"
        else:
            reason = None
        coverage.append(_coverage(
            collector, full_name, repository_id, scope, request_url,
            status=status, reason=reason,
            cursor=page_info.get("endCursor") if has_next else None,
        ))
        rollup_item = {
            "id": f"status-check-rollup:{head_sha}",
            "context": "__status_check_rollup__",
            "state": rollup_state,
            "created_at": observed_at,
            "updated_at": observed_at,
            "sha": head_sha,
        }
        rollup_record = _evidence(
            collector, repository_id, "commit_status", rollup_item,
            project_id=project_id, observed_at=observed_at,
            coverage_status=status, coverage_reason=reason,
            extra_payload={
                "snapshot_type": "status_check_rollup",
                "rollup_state": rollup_state,
                "total_rollup_context_count": total_context_count,
                "status_context_count_on_page": len(status_nodes),
                "status_contexts_complete": not has_next,
                "status_contexts_empty": bool(not has_next and not status_nodes),
                "exact_head_sha": head_sha,
            },
        )
        if rollup_record:
            evidence.append(rollup_record)
        for node in status_nodes:
            if not all(isinstance(node.get(key), str) and node.get(key) for key in ("id", "context", "state", "createdAt")):
                raise CollectionError("statusCheckRollup returned a malformed StatusContext")
            item = {
                "id": node["id"],
                "context": node["context"],
                "state": node["state"],
                "created_at": node["createdAt"],
                "updated_at": node["createdAt"],
                "sha": head_sha,
            }
            record = _evidence(
                collector, repository_id, "commit_status", item,
                project_id=project_id, observed_at=observed_at,
                coverage_status=status, coverage_reason=reason,
            )
            if record:
                evidence.append(record)
        return len(status_nodes)
    except (CollectionError, ValueError) as exc:
        coverage.append(_coverage(
            collector, full_name, repository_id, scope, request_url,
            status="unavailable", reason=_safe_error(exc),
        ))
        return 0


def _exact_failure_details(
    coverage: list[dict[str, Any]], primary_collected: int, expected_count: int
) -> dict[str, str]:
    if primary_collected >= expected_count:
        return {}
    reasons = list(dict.fromkeys(
        item.get("reason", "").strip()
        for item in coverage
        if isinstance(item, dict)
        and item.get("status") in ("unavailable", "unknown", "partial")
        and isinstance(item.get("reason"), str)
        and item.get("reason", "").strip()
    ))
    reason = "; ".join(reasons)[:240] or "No primary evidence record was produced for the exact object."
    return {
        "failure_code": "exact_object_unavailable" if primary_collected == 0 else "exact_collection_partial",
        "failure_reason": reason,
    }


def collect_exact_objects(
    *,
    app_client: GitHubAppClient,
    inventory: dict[str, Any],
    collector_root: Path,
    output_dir: Path,
    repository_ids: list[int],
    object_numbers: list[int],
    workflow_run_ids: list[int],
    existing_checkpoints_dir: Path | None,
    run_id: str,
    run_attempt: str,
) -> dict[str, Any]:
    if not repository_ids or len(repository_ids) > MAX_EXACT_REPOSITORIES:
        raise ValueError("exact mode requires between 1 and 25 allowlisted source repository IDs")
    if not object_numbers and not workflow_run_ids:
        raise ValueError("exact mode requires at least one issue/PR number or workflow-run ID")
    if len(set(repository_ids)) != len(repository_ids):
        raise ValueError("exact source repository IDs must be unique")

    eligible = {
        repository["repository_id"]: (installation["installation_id"], repository)
        for installation in inventory.get("installations", [])
        for repository in installation.get("repositories", [])
        if isinstance(repository, dict) and type(repository.get("repository_id")) is int
    }
    missing = [repository_id for repository_id in repository_ids if repository_id not in eligible]
    if missing:
        raise ValueError("one or more exact source repository IDs are not in the current public, active App allowlist")

    collector_path = collector_root / "scripts" / "github_collector.py"
    if not collector_path.is_file():
        raise ValueError("pinned OpenStrategist collector source is unavailable")
    import importlib.util
    spec = importlib.util.spec_from_file_location("_openstrategist_source_collector", collector_path)
    if spec is None or spec.loader is None:
        raise ValueError("pinned OpenStrategist collector could not be loaded")
    collector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(collector)

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "bundles").mkdir(exist_ok=True)
    (output_dir / "candidates").mkdir(exist_ok=True)
    (output_dir / "checkpoints").mkdir(exist_ok=True)
    results: list[dict[str, Any]] = []
    total_evidence = 0

    for repository_id in repository_ids:
        installation_id, discovered = eligible[repository_id]
        full_name = discovered["full_name"]
        project_id = f"github-repository-{repository_id}"
        result: dict[str, Any] = {
            "repository_id": repository_id,
            "full_name": full_name,
            "status": "failed",
            "evidence_count": 0,
            "coverage_gaps": 0,
            "exact_objects_requested": len(object_numbers) + len(workflow_run_ids),
        }
        try:
            token = app_client.create_installation_token(
                installation_id, repository_ids=[repository_id]
            )
            source_client = GitHubAppClient(token, credential_kind="installation")
            metadata, _ = source_client.request("GET", f"/repositories/{repository_id}")
            if (
                not isinstance(metadata, dict)
                or metadata.get("id") != repository_id
                or not is_recently_active_public_repository(metadata)
                or metadata.get("full_name") != full_name
            ):
                raise CollectionError("exact source repository identity or public visibility changed")
            repository_api_path = f"/repos/{full_name}"
            observed_at = collector.utc_now()
            evidence: list[dict[str, Any]] = []
            coverage: list[dict[str, Any]] = []
            primary_collected = 0

            for number in object_numbers:
                issue_path = f"{repository_api_path}/issues/{number}"
                issue_url = "https://api.github.com" + issue_path
                try:
                    issue, _ = source_client.request("GET", issue_path)
                    if not isinstance(issue, dict) or type(issue.get("id")) is not int:
                        raise CollectionError("exact issue locator returned an invalid object")
                    if "pull_request" in issue:
                        object_path = f"{repository_api_path}/pulls/{number}"
                        obj, _ = source_client.request("GET", object_path)
                        if not isinstance(obj, dict):
                            raise CollectionError("exact pull-request locator returned an invalid object")
                        pr_base = obj.get("base") if isinstance(obj.get("base"), dict) else {}
                        base_repo = pr_base.get("repo") if isinstance(pr_base.get("repo"), dict) else {}
                        issue_node_id = issue.get("node_id")
                        if (
                            not isinstance(issue_node_id, str)
                            or not issue_node_id
                            or obj.get("node_id") != issue_node_id
                            or issue.get("number") != number
                            or obj.get("number") != number
                            or not isinstance(base_repo, dict)
                            or base_repo.get("id") != repository_id
                        ):
                            raise CollectionError("exact pull-request locator returned a different repository object")
                        kind = "pull_request"
                        object_url = "https://api.github.com" + object_path
                        extra = {
                            "labels": _labels(obj),
                            "milestone": _milestone(obj),
                        }
                        head = obj.get("head") if isinstance(obj.get("head"), dict) else {}
                        head_sha = head.get("sha")
                        linked_runs: list[dict[str, Any]] = []
                        linked_checks: list[dict[str, Any]] = []
                        if isinstance(head_sha, str) and len(head_sha) == 40:
                            runs_path = f"{repository_api_path}/actions/runs?head_sha={head_sha}&per_page=100"
                            runs_url = "https://api.github.com" + runs_path
                            try:
                                runs_payload, runs_headers = source_client.request("GET", runs_path)
                                runs = runs_payload.get("workflow_runs", []) if isinstance(runs_payload, dict) else []
                                linked_runs = [
                                    {
                                        "id": run.get("id"),
                                        "name": run.get("name"),
                                        "event": run.get("event"),
                                        "status": run.get("status"),
                                        "conclusion": run.get("conclusion"),
                                        "created_at": run.get("created_at"),
                                        "updated_at": run.get("updated_at"),
                                    }
                                    for run in runs if isinstance(run, dict)
                                ]
                                status = "partial" if runs_headers.get("link") else "complete_for_declared_scope"
                                reason = "linked workflow-run query is capped at one response page" if runs_headers.get("link") else None
                                coverage.append(_coverage(collector, full_name, repository_id, f"exact:pull_request:{number}:workflow_runs", runs_url, status=status, reason=reason, cursor="page=1" if runs_headers.get("link") else None))
                            except CollectionError as exc:
                                coverage.append(_coverage(collector, full_name, repository_id, f"exact:pull_request:{number}:workflow_runs", runs_url, status="unavailable", reason=_safe_error(exc)))
                            checks_path = f"{repository_api_path}/commits/{head_sha}/check-runs?per_page=100"
                            linked_checks = _check_runs(
                                source_client, collector, full_name, repository_id, project_id,
                                observed_at, checks_path, coverage, evidence,
                            )
                            _status_contexts(
                                source_client, collector, full_name, repository_id, project_id,
                                observed_at, head_sha, coverage, evidence,
                            )
                        extra["linked_workflow_runs"] = linked_runs
                        extra["linked_check_runs"] = linked_checks
                    else:
                        obj = issue
                        kind = "issue"
                        object_url = issue_url
                        extra = {
                            "milestone": _milestone(obj),
                            "linked_pull_requests": [],
                        }
                        timeline_path = f"{repository_api_path}/issues/{number}/timeline?per_page=100"
                        timeline_url = "https://api.github.com" + timeline_path
                        try:
                            events, timeline_headers = source_client.request("GET", timeline_path)
                            linked = _linked_prs_from_timeline(events)
                            extra["linked_pull_requests"] = linked
                            status = "partial" if timeline_headers.get("link") else "complete_for_declared_scope"
                            reason = "issue timeline is capped at one response page" if timeline_headers.get("link") else None
                            coverage.append(_coverage(collector, full_name, repository_id, f"exact:issue:{number}:timeline", timeline_url, status=status, reason=reason, cursor="page=1" if timeline_headers.get("link") else None))
                        except CollectionError as exc:
                            coverage.append(_coverage(collector, full_name, repository_id, f"exact:issue:{number}:timeline", timeline_url, status="unavailable", reason=_safe_error(exc)))
                    record = _evidence(
                        collector, repository_id, kind, obj, project_id=project_id,
                        observed_at=observed_at, coverage_status="complete_for_declared_scope",
                        coverage_reason=None, extra_payload=extra,
                    )
                    if record:
                        evidence.append(record)
                        primary_collected += 1
                    coverage.append(_coverage(
                        collector, full_name, repository_id, f"exact:{kind}:{number}",
                        object_url, status="complete_for_declared_scope", reason=None,
                    ))
                except (CollectionError, ValueError) as exc:
                    coverage.append(_coverage(
                        collector, full_name, repository_id, f"exact:issue_or_pr:{number}",
                        issue_url, status="unavailable", reason=_safe_error(exc),
                    ))

            for run_id_value in workflow_run_ids:
                run_path = f"{repository_api_path}/actions/runs/{run_id_value}"
                run_url = "https://api.github.com" + run_path
                try:
                    run, _ = source_client.request("GET", run_path)
                    if not isinstance(run, dict) or run.get("id") != run_id_value:
                        raise CollectionError("exact workflow-run locator returned a different object")
                    run_repository = run.get("repository") if isinstance(run.get("repository"), dict) else {}
                    if run_repository.get("id") not in (None, repository_id):
                        raise CollectionError("exact workflow-run locator belongs to a different repository")
                    check_suite = run.get("check_suite_id")
                    linked_checks: list[dict[str, Any]] = []
                    if type(check_suite) is int and check_suite > 0:
                        checks_path = f"{repository_api_path}/check-suites/{check_suite}/check-runs?per_page=100"
                        linked_checks = _check_runs(
                            source_client, collector, full_name, repository_id, project_id,
                            observed_at, checks_path, coverage, evidence,
                        )
                    linked_prs = []
                    for pr in run.get("pull_requests", []) if isinstance(run.get("pull_requests"), list) else []:
                        if not isinstance(pr, dict):
                            continue
                        linked_prs.append({
                            "number": pr.get("number"),
                            "base_repository_id": (pr.get("base") or {}).get("repo", {}).get("id")
                            if isinstance((pr.get("base") or {}).get("repo"), dict) else None,
                            "head_repository_id": (pr.get("head") or {}).get("repo", {}).get("id")
                            if isinstance((pr.get("head") or {}).get("repo"), dict) else None,
                            "head_sha": (pr.get("head") or {}).get("sha"),
                        })
                    record = _evidence(
                        collector, repository_id, "workflow_run", run, project_id=project_id,
                        observed_at=observed_at, coverage_status="complete_for_declared_scope",
                        coverage_reason=None,
                        extra_payload={
                            "workflow_id": run.get("workflow_id"),
                            "run_attempt": run.get("run_attempt"),
                            "head_branch": run.get("head_branch"),
                            "check_suite_id": check_suite,
                            "linked_pull_requests": linked_prs,
                            "linked_check_runs": linked_checks,
                        },
                    )
                    if record:
                        evidence.append(record)
                        primary_collected += 1
                    coverage.append(_coverage(
                        collector, full_name, repository_id, f"exact:workflow_run:{run_id_value}",
                        run_url, status="complete_for_declared_scope", reason=None,
                    ))
                except (CollectionError, ValueError) as exc:
                    coverage.append(_coverage(
                        collector, full_name, repository_id, f"exact:workflow_run:{run_id_value}",
                        run_url, status="unavailable", reason=_safe_error(exc),
                    ))

            evidence = collector.deduplicate_evidence(evidence)
            recorded_at = collector.utc_now()
            for record in evidence:
                record["recorded_at"] = recorded_at
            bundle = {
                "schema_version": "1.0",
                "project_id": project_id,
                "created_at": recorded_at,
                "collector": {
                    "name": "openstrategist-github-collector",
                    "version": "0.1.0",
                    "capture_method": "github_actions",
                },
                "coverage": coverage,
                "evidence": evidence,
            }
            bundle_id = "github-bundle:sha256:" + collector.sha256_text(collector.canonical_json(bundle))
            bundle = {"bundle_id": bundle_id, **bundle}
            schema_path = collector_root / "schemas" / "evidence-bundle.schema.json"
            from jsonschema import Draft202012Validator
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            errors = list(Draft202012Validator(schema).iter_errors(bundle))
            if errors:
                raise CollectionError(f"exact Evidence Bundle schema validation failed ({len(errors)} errors)")
            repo_output = output_dir / "bundles" / str(repository_id)
            repo_output.mkdir(parents=True, exist_ok=True)
            bundle_path = repo_output / f"exact-{bundle_id.split(':')[-1]}.json"
            bundle_path.write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            checkpoint_path = output_dir / "checkpoints" / f"{repository_id}.json"
            existing_checkpoint_path = (
                existing_checkpoints_dir / f"{repository_id}.json"
                if existing_checkpoints_dir is not None else None
            )
            existing_checkpoint = None
            if existing_checkpoint_path is not None and existing_checkpoint_path.is_file():
                existing_checkpoint = json.loads(existing_checkpoint_path.read_text(encoding="utf-8"))
            checkpoint = existing_checkpoint if (
                isinstance(existing_checkpoint, dict)
                and existing_checkpoint.get("bundle_id") == bundle_id
            ) else {
                "schema_version": 1,
                "repository_id": str(repository_id),
                "project_id": project_id,
                "bundle_id": bundle_id,
                "evidence_count": len(evidence),
                "last_changed_run_id": str(run_id),
            }
            checkpoint_path.write_text(
                json.dumps(checkpoint, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            results_item = {
                "status": (
                    "collected" if primary_collected == len(object_numbers) + len(workflow_run_ids)
                    else "partial" if primary_collected else "unavailable"
                ),
                "evidence_count": len(evidence),
                "exact_objects_collected": primary_collected,
                "coverage_gaps": sum(item["status"] in ("partial", "unavailable", "unknown") for item in coverage),
                "bundle_id": bundle_id,
                "bundle_sha256": hashlib.sha256(bundle_path.read_bytes()).hexdigest(),
                "exact_object_numbers": object_numbers,
                "workflow_run_ids": workflow_run_ids,
            }
            result.update(results_item)
            result.update(_exact_failure_details(
                coverage, primary_collected, len(object_numbers) + len(workflow_run_ids)
            ))
            total_evidence += len(evidence)
        except (CollectionError, OSError, ValueError, json.JSONDecodeError) as exc:
            result["failure_code"] = "exact_collection_failed"
            result["status"] = "failed"
            result["failure_reason"] = _safe_error(exc)
        results.append(result)

    summary = {
        "schema_version": 1,
        "run_id": str(run_id),
        "run_attempt": str(run_attempt),
        "discovered": len(eligible),
        "selected": len(repository_ids),
        "succeeded": sum(item["status"] == "collected" for item in results),
        "failed": sum(item["status"] != "collected" for item in results),
        "evidence_count": total_evidence,
        "results": results,
        "destination_repository": "mojtaba-arvin/openstrategist",
        "evidence_root": "data/ingestion/github",
        "candidate_root": "data/source-candidates/github",
        "collection_mode": "exact_object",
    }
    return summary
