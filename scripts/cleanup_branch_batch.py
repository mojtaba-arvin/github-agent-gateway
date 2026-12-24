#!/usr/bin/env python3
"""Safely remove a reviewed batch of obsolete Gateway branches in one run."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from typing import Any

AUTH_PREFIX = "gateway-authorization:v1"
COMMENT_PREFIX = "gateway-branch-cleanup-batch:v1"
RESULT_PREFIX = "gateway-branch-cleanup-result:v1"
OWNER_ID = 6056661
OWNER_LOGIN = "mojtaba-arvin"
GATEWAY_APP_ACTOR_ID = 365439602
ACTIVE_RUN_STATUSES = ("queued", "in_progress", "waiting", "pending", "requested")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class CleanupError(RuntimeError):
    pass


def parse_authorization(body: str, repository: str) -> dict[str, Any]:
    lines = body.splitlines()
    if not lines or lines[0].strip() != AUTH_PREFIX:
        raise CleanupError("authorization issue body must start with gateway-authorization:v1")
    try:
        record = json.loads("\n".join(lines[1:]))
    except json.JSONDecodeError as exc:
        raise CleanupError("authorization issue body contains invalid JSON") from exc
    if record.get("schema_version") != 1:
        raise CleanupError("unsupported authorization schema version")
    batch_id = record.get("batch_id")
    if not isinstance(batch_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{6,126}[A-Za-z0-9]", batch_id):
        raise CleanupError("batch_id must be a unique 8-128 character safe identifier")
    if record.get("target_repository") != repository:
        raise CleanupError("authorization target repository does not match this workflow")
    default_branch = record.get("default_branch")
    if not isinstance(default_branch, str) or not default_branch:
        raise CleanupError("authorization default_branch is missing")
    if not SHA_RE.fullmatch(str(record.get("expected_default_branch_sha", ""))):
        raise CleanupError("authorization expected_default_branch_sha is invalid")
    if record.get("non_atomic_sha_preflight_acknowledged") is not True:
        raise CleanupError("authorization must acknowledge the non-atomic SHA preflight")
    refs = record.get("refs")
    if not isinstance(refs, list) or not refs or len(refs) > 100:
        raise CleanupError("authorization refs must contain between 1 and 100 entries")
    seen: set[str] = set()
    for entry in refs:
        if not isinstance(entry, dict):
            raise CleanupError("each authorization ref must be an object")
        ref = entry.get("ref")
        if not isinstance(ref, str) or not ref.startswith("heads/"):
            raise CleanupError("each ref must use heads/<branch> form")
        branch_name = ref[len("heads/"):]
        if (
            not re.fullmatch(
                r"(?!/)(?!.*//)(?!.*\.\.)(?!.*(?:^|/)\.)(?!.*(?:^|/)[^/]*\.lock(?:/|$))(?!.*@\{)(?!.*[/.]$)[A-Za-z0-9][A-Za-z0-9._/-]{0,239}",
                branch_name,
            )
            or branch_name == default_branch
        ):
            raise CleanupError("default branch or malformed Git ref cannot be deleted")
        if branch_name in seen:
            raise CleanupError("authorization contains a duplicate ref")
        seen.add(branch_name)
        if not SHA_RE.fullmatch(str(entry.get("expected_sha", ""))):
            raise CleanupError(f"expected_sha is invalid for {ref}")
        if entry.get("disposition") not in {"DELETE", "DISCARD"}:
            raise CleanupError(f"unsupported lifecycle disposition for {ref}")
        evidence = entry.get("lifecycle_evidence")
        if (
            not isinstance(evidence, str)
            or len(evidence.strip()) < 30
            or branch_name not in evidence
            or entry["expected_sha"] not in evidence
        ):
            raise CleanupError(f"lifecycle evidence must identify the exact branch name and expected SHA for {ref}")
        if entry.get("confirm_no_linked_issue_work") is not True:
            raise CleanupError(f"confirm_no_linked_issue_work is required for {ref}")
        if entry["disposition"] == "DISCARD" and entry.get("confirm_unique_content_discard") is not True:
            raise CleanupError(f"DISCARD requires confirm_unique_content_discard for {ref}")
        linked_issue = entry.get("linked_issue_number")
        if linked_issue is not None and (not isinstance(linked_issue, int) or linked_issue <= 0):
            raise CleanupError(f"linked_issue_number is invalid for {ref}")
    return record


def parse_comment_digest(comment_body: str) -> str:
    lines = comment_body.splitlines()
    if len(lines) != 2 or lines[0].strip() != COMMENT_PREFIX:
        raise CleanupError("comment must contain the batch cleanup command and SHA-256 digest")
    digest = lines[1].strip()
    if not digest.startswith("sha256=") or not DIGEST_RE.fullmatch(digest[7:]):
        raise CleanupError("comment SHA-256 digest is malformed")
    return digest[7:]


def body_digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def is_machine_maintained_pending_work_index(issue: dict[str, Any]) -> bool:
    labels = {
        label.get("name")
        for label in issue.get("labels", [])
        if isinstance(label, dict) and isinstance(label.get("name"), str)
    }
    body = issue.get("body") or ""
    return (
        "bootstrap:state" in labels
        and body.startswith("<!-- bootstrap-pending-work-state:v2 -->")
    )


def _ruleset_applies(ruleset: dict[str, Any], branch_name: str, default_branch: str) -> bool:
    """Return true for a definite match; fail closed for active ambiguous rulesets."""
    if ruleset.get("enforcement") != "active" or ruleset.get("target") != "branch":
        return False
    conditions = ruleset.get("conditions")
    if not isinstance(conditions, dict):
        return True
    ref_condition = conditions.get("ref_name")
    if not isinstance(ref_condition, dict):
        return True
    includes = ref_condition.get("include")
    excludes = ref_condition.get("exclude", [])
    if not isinstance(includes, list) or not includes or not isinstance(excludes, list):
        return True
    full_ref = "refs/heads/" + branch_name

    def matches(pattern: Any) -> bool:
        if not isinstance(pattern, str):
            return True
        if pattern == "~ALL":
            return True
        if pattern == "~DEFAULT_BRANCH":
            return branch_name == default_branch
        return fnmatch.fnmatchcase(full_ref, pattern)

    return any(matches(pattern) for pattern in includes) and not any(matches(pattern) for pattern in excludes)


def validate_inventory(record: dict[str, Any], inventory: dict[str, Any]) -> list[dict[str, Any]]:
    default_branch = record["default_branch"]
    current_default = inventory["default_branch"]
    if current_default.get("name") != default_branch:
        raise CleanupError("default branch name changed after authorization")
    if current_default.get("sha") != record["expected_default_branch_sha"]:
        raise CleanupError("default branch SHA changed after authorization")
    plan: list[dict[str, Any]] = []
    refs = inventory["refs"]
    branches = inventory["branches"]
    open_prs = inventory["open_prs"]
    open_issues = inventory["open_issues"]
    active_runs = inventory["active_runs"]
    rulesets = inventory.get("rulesets", [])
    merged_prs_by_sha = inventory.get("merged_prs_by_sha", {})
    for entry in record["refs"]:
        ref = entry["ref"]
        branch_name = ref[len("heads/"):]
        expected_sha = entry["expected_sha"]
        ref_info = refs.get(ref)
        branch_info = branches.get(branch_name)
        if ref_info is None or branch_info is None:
            sample = ", ".join(sorted(refs)[:8]) or "<empty>"
            raise CleanupError(
                f"branch ref is missing from the live inventory: {ref}; "
                f"GraphQL returned {len(refs)} refs, sample: {sample}"
            )
        if ref_info.get("sha") != expected_sha or branch_info.get("sha") != expected_sha:
            raise CleanupError(f"branch SHA changed after authorization: {ref}")
        if branch_info.get("protected") is not False:
            raise CleanupError(f"ref is protected or protection status is unknown: {ref}")
        matching_rulesets = [
            ruleset for ruleset in rulesets
            if _ruleset_applies(ruleset, branch_name, default_branch)
        ]
        if matching_rulesets:
            ids = ", ".join(str(item.get("id", "unknown")) for item in matching_rulesets[:5])
            raise CleanupError(f"an active branch ruleset applies to {ref} (ruleset IDs: {ids})")
        for pr in open_prs:
            head_ref = (pr.get("head") or {}).get("ref")
            base_ref = (pr.get("base") or {}).get("ref")
            if head_ref == branch_name or base_ref == branch_name:
                raise CleanupError(f"an open pull request still references {ref} (PR #{pr.get('number')})")
        linked_issue_number = entry.get("linked_issue_number")
        for issue in open_issues:
            if is_machine_maintained_pending_work_index(issue):
                continue
            title = issue.get("title") or ""
            body = issue.get("body") or ""
            if branch_name not in title + "\n" + body and expected_sha not in title + "\n" + body:
                continue
            if (
                linked_issue_number == issue.get("number")
                and entry["disposition"] == "DISCARD"
                and entry.get("confirm_no_linked_issue_work") is True
                and entry.get("confirm_unique_content_discard") is True
            ):
                continue
            raise CleanupError(f"an open issue still references {ref} (Issue #{issue.get('number')})")
        for run in active_runs:
            if run.get("head_branch") == branch_name:
                raise CleanupError(f"an active Actions run still references {ref} (run {run.get('id')})")
        if entry["disposition"] == "DELETE":
            proofs = merged_prs_by_sha.get(expected_sha, [])
            proof = any(
                (pr.get("merged_at") or pr.get("mergedAt"))
                and ((pr.get("base") or {}).get("ref") or pr.get("baseRefName")) == default_branch
                and ((pr.get("head") or {}).get("sha") or pr.get("headRefOid")) == expected_sha
                for pr in proofs
            )
            if not proof:
                replacement = inventory.get("replacement_tree_proofs", {}).get(expected_sha)
                if not isinstance(replacement, dict) or replacement.get("equivalent") is not True:
                    reason = replacement.get("reason") if isinstance(replacement, dict) else "replacement-tree proof is unavailable"
                    raise CleanupError(f"DELETE requires exact merged-PR proof or replacement-tree equivalence for {ref}: {reason}")
        elif entry.get("confirm_unique_content_discard") is not True:
            raise CleanupError(f"DISCARD was not explicitly confirmed for {ref}")
        plan.append({
            "ref": ref,
            "branch_name": branch_name,
            "expected_sha": expected_sha,
            "ref_id": ref_info["id"],
            "disposition": entry["disposition"],
        })
    return plan


def validate_inventory_partial(
    record: dict[str, Any], inventory: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Validate every ref independently while keeping shared inventory failures fatal."""
    if inventory.get("default_branch") != {
        "name": record["default_branch"],
        "sha": record["expected_default_branch_sha"],
    }:
        raise CleanupError("default branch name or SHA changed after batch authorization")
    plan: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []
    for entry in record["refs"]:
        candidate = dict(record)
        candidate["refs"] = [entry]
        try:
            plan.extend(validate_inventory(candidate, inventory))
        except CleanupError as exc:
            rejected.append({"ref": entry["ref"], "status": "rejected_preflight", "reason": str(exc)})
    return plan, rejected


def build_delete_mutation(plan: list[dict[str, Any]]) -> str:
    if not plan:
        raise CleanupError("delete plan is empty")
    fields = []
    for index, item in enumerate(plan):
        ref_id = json.dumps(item["ref_id"])
        client_id = json.dumps(f"branch-cleanup-{index}")
        fields.append(
            f"  delete_{index}: deleteRef(input: {{refId: {ref_id}, clientMutationId: {client_id}}}) "
            "{ clientMutationId }"
        )
    return "mutation {\n" + "\n".join(fields) + "\n}"


def build_delete_mutation_batches(
    plan: list[dict[str, Any]], chunk_size: int = 10
) -> list[str]:
    if not plan:
        raise CleanupError("delete plan is empty")
    if type(chunk_size) is not int or chunk_size < 1 or chunk_size > 20:
        raise CleanupError("delete mutation chunk_size must be between 1 and 20")
    return [
        build_delete_mutation(plan[offset:offset + chunk_size])
        for offset in range(0, len(plan), chunk_size)
    ]


def summarize_postflight(
    plan: list[dict[str, Any]], postflight_refs: dict[str, Any], mutation_errors: bool
) -> dict[str, Any]:
    deleted_refs = [item["ref"] for item in plan if item["ref"] not in postflight_refs]
    remaining_refs = [item["ref"] for item in plan if item["ref"] in postflight_refs]
    return {
        "deleted_refs": deleted_refs,
        "remaining_refs": remaining_refs,
        "graphql_mutation_errors": mutation_errors,
    }


def _run_gh(token: str, *args: str) -> Any:
    env = os.environ.copy()
    env["GH_TOKEN"] = token
    result = subprocess.run(
        ["gh", "api", *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=45,
    )
    if result.returncode:
        if args and args[0] == "graphql" and result.stdout:
            try:
                response = json.loads(result.stdout)
                if isinstance(response, dict) and response.get("errors"):
                    return response
            except json.JSONDecodeError:
                pass
        endpoint = "GitHub GraphQL request" if args and args[0] == "graphql" else "GitHub API request"
        raise CleanupError(f"{endpoint} failed before a structured response was available")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise CleanupError("GitHub API returned invalid JSON") from exc


def _paginated(token: str, endpoint: str, collection_key: str | None = None) -> list[dict[str, Any]]:
    pages = _run_gh(token, "--paginate", "--slurp", endpoint)
    if not isinstance(pages, list):
        raise CleanupError(f"paginated response was malformed for {endpoint}")
    items: list[dict[str, Any]] = []
    for page in pages:
        if isinstance(page, list):
            items.extend(x for x in page if isinstance(x, dict))
        elif isinstance(page, dict) and collection_key:
            items.extend(x for x in page.get(collection_key, []) if isinstance(x, dict))
        elif isinstance(page, dict):
            items.append(page)
    return items



def _graphql_error_category(error: dict[str, Any]) -> str:
    """Classify a GraphQL preflight failure without exposing response payloads."""
    extensions = error.get("extensions")
    code = extensions.get("code", "") if isinstance(extensions, dict) else ""
    kind = error.get("type", "")
    message = error.get("message", "")
    signal = " ".join(
        value.lower() for value in (code, kind, message) if isinstance(value, str)
    )
    if any(term in signal for term in ("forbidden", "unauthorized", "permission", "resource not accessible")):
        return "permission"
    if any(term in signal for term in ("timeout", "timed out", "connection", "network", "unavailable", "rate limit")):
        return "network"
    if any(term in signal for term in ("invalid json", "malformed", "unexpected response", "parse error")):
        return "invalid_response"
    return "graphql"


def _redact_graphql_diagnostic_message(message: str) -> str:
    """Keep useful diagnostics while removing common identity and secret values."""
    message = " ".join(message.split())
    patterns = (
        (r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)\b", "[redacted]"),
        (r"(?i)\bBearer\s+[^\s,;]+", "Bearer [redacted]"),
        (r"(?i)\b(?:token|secret|password|authorization|cookie|client_secret)\s*[:=]\s*[^\s,;]+", "[redacted]"),
        (r"(?i)https?://[^\s\])}>,;]+", "[url]"),
        (r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", "[email]"),
        (r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", "[id]"),
        (r"\b[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\b", "[repository]"),
    )
    for pattern, replacement in patterns:
        message = re.sub(pattern, replacement, message)
    return message[:240]


def _safe_graphql_error_details(errors: Any) -> str:
    """Return bounded, categorized GraphQL diagnostics with identifiers and secrets redacted."""
    if not isinstance(errors, list):
        return "category=invalid_response unspecified GraphQL error"
    summaries: list[str] = []
    for error in errors[:5]:
        if not isinstance(error, dict):
            continue
        parts: list[str] = ["category=" + _graphql_error_category(error)]
        extensions = error.get("extensions")
        error_code = extensions.get("code") if isinstance(extensions, dict) else None
        if isinstance(error_code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", error_code):
            parts.append("code=" + error_code)
        error_type = error.get("type")
        if isinstance(error_type, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,79}", error_type):
            parts.append("type=" + error_type)
        path = error.get("path")
        if isinstance(path, list) and path:
            safe_segments = [
                str(item) if type(item) is int and 0 <= item <= 999 else item
                for item in path[:8]
                if (type(item) is int and 0 <= item <= 999)
                or (isinstance(item, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", item))
            ]
            if safe_segments:
                parts.append("path=" + ".".join(map(str, safe_segments)))
        message = error.get("message")
        if isinstance(message, str) and message:
            parts.append("message=" + _redact_graphql_diagnostic_message(message))
        if len(parts) > 1:
            summaries.append(" ".join(parts))
    return "; ".join(summaries)[:1200] or "category=invalid_response unspecified GraphQL error"
def _graphql(
    token: str,
    query: str,
    owner: str | None = None,
    name: str | None = None,
    allow_errors: bool = False,
) -> dict[str, Any]:
    args = ["graphql", "-f", f"query={query}"]
    if owner is not None:
        args.extend(["-F", f"owner={owner}"])
    if name is not None:
        args.extend(["-F", f"name={name}"])
    response = _run_gh(token, *args)
    if response.get("errors") and not allow_errors:
        details = _safe_graphql_error_details(response.get("errors"))
        raise CleanupError("GitHub GraphQL request returned errors: " + details)
    data = response.get("data") or {}
    if response.get("errors"):
        data["_errors"] = response["errors"]
    return data


def _normalize_ref_name(name_value: str) -> str | None:
    if not isinstance(name_value, str) or not name_value:
        return None
    if name_value.startswith("refs/heads/"):
        return name_value[len("refs/"):]
    if name_value.startswith("refs/"):
        return None
    if name_value.startswith("heads/"):
        return name_value
    return "heads/" + name_value


def _graphql_state(
    token: str, owner: str, name: str, requested_refs: list[str] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    aliases = []
    for index, ref in enumerate(requested_refs or []):
        if not ref.startswith("heads/"):
            raise CleanupError("requested GraphQL inventory ref is not a branch ref")
        branch_name = ref[len("heads/"):]
        aliases.append(
            f"ref_{index}: ref(qualifiedName: {json.dumps('refs/heads/' + branch_name)}) "
            "{ id name target { oid } }"
        )
    query = (
        "query($owner: String!, $name: String!) { "
        "repository(owner: $owner, name: $name) { "
        "defaultBranchRef { name target { oid } } "
        + " ".join(aliases)
        + " } rateLimit { remaining resetAt cost } }"
    )
    data = _graphql(token, query, owner, name)
    repository = data.get("repository")
    if not repository or not repository.get("defaultBranchRef"):
        raise CleanupError("GraphQL inventory could not resolve the repository default branch")
    ref_map: dict[str, dict[str, Any]] = {}
    for key, node in repository.items():
        if not key.startswith("ref_") or not isinstance(node, dict):
            continue
        ref_key = _normalize_ref_name(node.get("name"))
        if ref_key:
            ref_map[ref_key] = {
                "id": node.get("id"),
                "sha": ((node.get("target") or {}).get("oid")),
            }
    default = repository["defaultBranchRef"]
    return {
        "default_branch": {
            "name": default.get("name"),
            "sha": ((default.get("target") or {}).get("oid")),
        },
        "refs": ref_map,
    }, data.get("rateLimit") or {}


def _merged_pr_proofs(
    token: str,
    owner: str,
    name: str,
    refs: list[dict[str, Any]],
    chunk_size: int = 3,
    page_size: int = 17,
    max_pages: int = 10,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any], int]:
    """Fetch complete exact-commit merged-PR proofs through bounded repository-root queries."""
    if type(chunk_size) is not int or not 1 <= chunk_size <= 3:
        raise CleanupError("merged-PR proof query chunks must contain one to three connections")
    if type(page_size) is not int or not 1 <= page_size <= 17:
        raise CleanupError("merged-PR proof page size must be between 1 and 17 (GH-004 5,000-node budget)")
    if type(max_pages) is not int or not 1 <= max_pages <= 10:
        raise CleanupError("merged-PR proof page bound must be between 1 and 10 (GH-004 pagination policy)")

    deletes = [entry for entry in refs if entry["disposition"] == "DELETE"]
    proofs: dict[str, list[dict[str, Any]]] = {}
    last_rate: dict[str, Any] = {}
    query_count = 0

    def query_for(entries: list[dict[str, Any]], after: str | None = None) -> str:
        if not entries or len(entries) > 3:
            raise CleanupError("merged-PR proof query must contain one to three commit connections")
        aliases = []
        after_arg = f", after: {json.dumps(after)}" if after is not None else ""
        for index, entry in enumerate(entries):
            sha = entry["expected_sha"]
            aliases.append(
                f"proof_{index}: object(expression: {json.dumps(sha)}) {{ ... on Commit {{ "
                f"associatedPullRequests(first: {page_size}{after_arg}) {{ "
                "nodes { mergedAt baseRefName headRefOid } pageInfo { hasNextPage endCursor } } } }"
            )
        return (
            "query($owner: String!, $name: String!) { "
            "repository(owner: $owner, name: $name) { "
            + " ".join(aliases)
            + " } rateLimit { remaining resetAt cost } }"
        )

    def read_page(data: dict[str, Any], index: int) -> tuple[list[dict[str, Any]], bool, str | None]:
        repository = data.get("repository")
        if not isinstance(repository, dict):
            raise CleanupError("merged-PR proof response omitted the repository object")
        commit = repository.get(f"proof_{index}")
        if not isinstance(commit, dict):
            raise CleanupError("merged-PR proof response omitted an exact commit object")
        connection = commit.get("associatedPullRequests")
        if not isinstance(connection, dict):
            raise CleanupError("merged-PR proof response omitted the associated pull-request connection")
        nodes = connection.get("nodes")
        page_info = connection.get("pageInfo")
        if not isinstance(nodes, list) or not isinstance(page_info, dict):
            raise CleanupError("merged-PR proof response omitted nodes or pagination metadata")
        has_next = page_info.get("hasNextPage")
        cursor = page_info.get("endCursor")
        if type(has_next) is not bool:
            raise CleanupError("merged-PR proof pagination state is malformed")
        if has_next and (not isinstance(cursor, str) or not cursor):
            raise CleanupError("merged-PR proof has another page but no usable cursor")
        normalized = []
        for pr in nodes:
            if not isinstance(pr, dict):
                raise CleanupError("merged-PR proof contains a malformed pull-request node")
            normalized.append({
                "mergedAt": pr.get("mergedAt"),
                "baseRefName": pr.get("baseRefName"),
                "headRefOid": pr.get("headRefOid"),
            })
        return normalized, has_next, cursor if isinstance(cursor, str) else None

    for offset in range(0, len(deletes), chunk_size):
        chunk = deletes[offset:offset + chunk_size]
        data = _graphql(token, query_for(chunk), owner, name)
        query_count += 1
        last_rate = data.get("rateLimit") or last_rate
        for index, entry in enumerate(chunk):
            sha = entry["expected_sha"]
            nodes, has_next, cursor = read_page(data, index)
            collected = list(nodes)
            seen_cursors: set[str] = set()
            page_count = 1
            while has_next:
                if page_count >= max_pages or cursor is None or cursor in seen_cursors:
                    raise CleanupError("merged-PR proof pagination is incomplete or exceeded its bound")
                seen_cursors.add(cursor)
                page_query = query_for([entry], after=cursor)
                page_data = _graphql(token, page_query, owner, name)
                query_count += 1
                last_rate = page_data.get("rateLimit") or last_rate
                next_nodes, has_next, cursor = read_page(page_data, 0)
                collected.extend(next_nodes)
                page_count += 1
            proofs[sha] = collected
    return proofs, last_rate, query_count


def _tree_snapshot(token: str, repo: str, commit_sha: str, cache: dict[str, dict[str, tuple[str, str, str]]]) -> dict[str, tuple[str, str, str]]:
    """Read a complete recursive Git tree, rejecting truncated or malformed snapshots."""
    if commit_sha in cache:
        return cache[commit_sha]
    response = _run_gh(token, f"repos/{repo}/git/trees/{commit_sha}?recursive=1")
    entries = response.get("tree")
    if response.get("truncated") is not False or not isinstance(entries, list):
        raise CleanupError("replacement-tree proof received a truncated or incomplete Git tree")
    snapshot: dict[str, tuple[str, str, str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise CleanupError("replacement-tree proof received a malformed Git tree entry")
        path, kind, mode, sha = (entry.get("path"), entry.get("type"), entry.get("mode"), entry.get("sha"))
        if (
            not isinstance(path, str) or not path or path in snapshot
            or kind not in {"blob", "tree", "commit"}
            or not isinstance(mode, str) or not re.fullmatch(r"[0-7]{6}", mode)
            or not isinstance(sha, str) or not SHA_RE.fullmatch(sha)
        ):
            raise CleanupError("replacement-tree proof received a malformed or duplicate Git tree entry")
        snapshot[path] = (kind, mode, sha)
    cache[commit_sha] = snapshot
    return snapshot


def _replacement_tree_proofs(
    token: str,
    repo: str,
    refs: list[dict[str, Any]],
    default_sha: str,
) -> dict[str, dict[str, Any]]:
    """Prove changed candidate paths already have identical entries on the exact default tree."""
    cache: dict[str, dict[str, tuple[str, str, str]]] = {}
    default_tree = _tree_snapshot(token, repo, default_sha, cache)
    proofs: dict[str, dict[str, Any]] = {}
    for entry in refs:
        if entry.get("disposition") != "DELETE":
            continue
        candidate_sha = entry["expected_sha"]
        try:
            comparison = _run_gh(token, f"repos/{repo}/compare/{default_sha}...{candidate_sha}")
            merge_base = (comparison.get("merge_base_commit") or {}).get("sha")
            changed_files = comparison.get("files")
            if (
                comparison.get("too_large") is True
                or not isinstance(merge_base, str) or not SHA_RE.fullmatch(merge_base)
                or not isinstance(changed_files, list)
                or len(changed_files) >= 300
            ):
                proofs[candidate_sha] = {"equivalent": False, "reason": "GitHub Compare evidence is missing, oversized, or potentially truncated"}
                continue
            changed_paths: set[str] = set()
            complete = True
            for item in changed_files:
                if not isinstance(item, dict):
                    complete = False
                    break
                filename = item.get("filename")
                previous = item.get("previous_filename")
                if not isinstance(filename, str) or not filename:
                    complete = False
                    break
                changed_paths.add(filename)
                if previous is not None:
                    if not isinstance(previous, str) or not previous:
                        complete = False
                        break
                    changed_paths.add(previous)
            if not complete:
                proofs[candidate_sha] = {"equivalent": False, "reason": "GitHub Compare returned malformed changed-path evidence"}
                continue
            base_tree = _tree_snapshot(token, repo, merge_base, cache)
            candidate_tree = _tree_snapshot(token, repo, candidate_sha, cache)
            mismatches = [
                path for path in sorted(changed_paths)
                if candidate_tree.get(path) != default_tree.get(path)
            ]
            proofs[candidate_sha] = {
                "equivalent": not mismatches,
                "merge_base_sha": merge_base,
                "changed_paths": len(changed_paths),
                "mismatched_paths": mismatches[:20],
                "reason": "all candidate-changed paths match the exact default tree" if not mismatches else "candidate-changed paths differ from the exact default tree",
            }
        except CleanupError:
            raise
        except Exception as exc:
            raise CleanupError("replacement-tree proof could not obtain complete GitHub API evidence") from exc
    return proofs


def _get_inventory(repo: str, github_token: str, app_token: str, record: dict[str, Any]) -> dict[str, Any]:
    owner, name = repo.split("/", 1)
    requested_refs = [entry["ref"] for entry in record["refs"]]
    graph, rate = _graphql_state(app_token, owner, name, requested_refs)
    branches_raw = _paginated(app_token, f"repos/{repo}/branches?per_page=100")
    branches = {
        item["name"]: {
            "sha": ((item.get("commit") or {}).get("sha")),
            "protected": item.get("protected"),
        }
        for item in branches_raw if item.get("name")
    }
    open_prs = _paginated(app_token, f"repos/{repo}/pulls?state=open&per_page=100")
    open_issues = [
        item for item in _paginated(app_token, f"repos/{repo}/issues?state=open&per_page=100")
        if "pull_request" not in item
    ]
    active_runs: list[dict[str, Any]] = []
    for status in ACTIVE_RUN_STATUSES:
        active_runs.extend(
            _paginated(
                app_token,
                f"repos/{repo}/actions/runs?status={status}&per_page=100",
                "workflow_runs",
            )
        )
    merged_prs_by_sha, proof_rate, proof_query_count = _merged_pr_proofs(app_token, owner, name, record["refs"])
    if proof_rate:
        rate = proof_rate
    fallback_refs = []
    for entry in record["refs"]:
        if entry.get("disposition") != "DELETE":
            continue
        exact = any(
            (pr.get("merged_at") or pr.get("mergedAt"))
            and ((pr.get("base") or {}).get("ref") or pr.get("baseRefName")) == record["default_branch"]
            and ((pr.get("head") or {}).get("sha") or pr.get("headRefOid")) == entry["expected_sha"]
            for pr in merged_prs_by_sha.get(entry["expected_sha"], [])
        )
        if not exact:
            fallback_refs.append(entry)
    replacement_tree_proofs = _replacement_tree_proofs(
        app_token, repo, fallback_refs, graph["default_branch"]["sha"]
    )
    ruleset_summaries = _paginated(
        app_token, f"repos/{repo}/rulesets?includes_parents=true&per_page=100"
    )
    rulesets = []
    for summary in ruleset_summaries:
        if summary.get("enforcement") == "active" and summary.get("target") == "branch":
            rulesets.append(_run_gh(app_token, f"repos/{repo}/rulesets/{summary['id']}"))
    inventory = dict(graph)
    inventory.update({
        "branches": branches,
        "open_prs": open_prs,
        "open_issues": open_issues,
        "active_runs": active_runs,
        "rulesets": rulesets,
        "merged_prs_by_sha": merged_prs_by_sha,
        "replacement_tree_proofs": replacement_tree_proofs,
        "graphql_proof_query_count": proof_query_count,
        "graphql_rate_limit": rate,
    })
    return inventory


def _post_comment(token: str, repo: str, issue_number: int, body: str) -> None:
    _run_gh(
        token,
        "--method", "POST",
        f"repos/{repo}/issues/{issue_number}/comments",
        "-f", f"body={body}",
    )


def _summary(body: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(body + "\n")


def validate_dispatch_context(
    github_token: str,
    gateway_repo: str,
    auth_issue_number: str,
    auth_sha256: str,
    gateway_request_id: str,
    source_issue_number: str,
    actor_id: str,
    actor_login: str,
    dispatch_actor_id: str,
) -> dict[str, Any]:
    if dispatch_actor_id != str(GATEWAY_APP_ACTOR_ID):
        raise CleanupError("batch workflow must be dispatched by the trusted Gateway App")
    if actor_id != str(OWNER_ID) or actor_login.casefold() != OWNER_LOGIN:
        raise CleanupError("workflow.dispatch actor must be the trusted repository owner")
    if not DIGEST_RE.fullmatch(auth_sha256):
        raise CleanupError("authorization SHA-256 input is malformed")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{6,126}[A-Za-z0-9]", gateway_request_id):
        raise CleanupError("Gateway request ID is malformed")
    if not source_issue_number.isdigit() or int(source_issue_number) <= 0:
        raise CleanupError("Gateway source Issue number is malformed")

    source_issue = _run_gh(github_token, f"repos/{gateway_repo}/issues/{source_issue_number}")
    if source_issue.get("pull_request") is not None:
        raise CleanupError("Gateway dispatch source must be an Issue, not a pull request")
    if (source_issue.get("user") or {}).get("id") != OWNER_ID:
        raise CleanupError("Gateway dispatch source Issue must be authored by the repository owner")
    source_lines = (source_issue.get("body") or "").splitlines()
    if not source_lines or source_lines[0].strip() != "gateway-request:v1":
        raise CleanupError("Gateway dispatch source Issue marker is invalid")
    try:
        source_record = json.loads("\n".join(source_lines[1:]))
    except json.JSONDecodeError as exc:
        raise CleanupError("Gateway dispatch source Issue body is invalid JSON") from exc
    if not isinstance(source_record, dict):
        raise CleanupError("Gateway dispatch source Issue must contain a JSON object")
    if source_record.get("request_id") != gateway_request_id or source_record.get("operation") != "workflow.dispatch":
        raise CleanupError("Gateway dispatch source Issue does not match the injected request ID and operation")
    source_target = source_record.get("target") or {}
    if not isinstance(source_target, dict) or source_target.get("repository") != gateway_repo:
        raise CleanupError("Gateway dispatch source Issue targets a different repository")
    params = source_record.get("params") or {}
    if not isinstance(params, dict):
        raise CleanupError("Gateway dispatch params must be an object")
    inputs = params.get("inputs") or {}
    if not isinstance(inputs, dict):
        raise CleanupError("Gateway dispatch inputs must be an object")
    if params.get("workflow") != ".github/workflows/gateway-branch-cleanup-batch.yml" or params.get("ref") != "main":
        raise CleanupError("Gateway dispatch source Issue does not target the protected batch workflow on main")
    if str(inputs.get("authorization_issue_number")) != auth_issue_number or inputs.get("authorization_sha256") != auth_sha256:
        raise CleanupError("Gateway dispatch inputs do not match the authorization Issue and digest")
    if (
        params.get("request_id_input") != "gateway_request_id"
        or params.get("source_issue_number_input") != "source_issue_number"
        or params.get("actor_id_input") != "actor_id"
        or params.get("actor_login_input") != "actor_login"
    ):
        raise CleanupError("Gateway dispatch source Issue does not request all protected identity bindings")

    issue = _run_gh(github_token, f"repos/{gateway_repo}/issues/{auth_issue_number}")
    if issue.get("pull_request") is not None:
        raise CleanupError("authorization source must be an Issue, not a pull request")
    if issue.get("state") != "closed" or (issue.get("user") or {}).get("id") != OWNER_ID:
        raise CleanupError("authorization Issue must be closed and authored by the repository owner")
    body = issue.get("body") or ""
    if body_digest(body) != auth_sha256:
        raise CleanupError("authorization Issue body SHA-256 does not match the Gateway dispatch input")
    lines = body.splitlines()
    if not lines or lines[0].strip() != AUTH_PREFIX:
        raise CleanupError("authorization Issue marker is invalid")
    try:
        envelope = json.loads("\n".join(lines[1:]))
        target_repo = envelope.get("target_repository")
    except (json.JSONDecodeError, AttributeError, IndexError) as exc:
        raise CleanupError("authorization target repository could not be resolved") from exc
    if not isinstance(target_repo, str) or "/" not in target_repo:
        raise CleanupError("authorization target repository is malformed")
    target_owner, _ = target_repo.split("/", 1)
    gateway_owner = gateway_repo.split("/", 1)[0]
    if target_owner.casefold() != gateway_owner.casefold():
        raise CleanupError("batch target must belong to the Gateway repository owner")
    record = parse_authorization(body, target_repo)
    target_metadata = _run_gh(github_token, f"repos/{target_repo}")
    if target_metadata.get("private") is not False:
        raise CleanupError("public Gateway batch inbox only supports public targets; use a private Gateway for private repositories")
    return {
        "authorization_issue": issue,
        "source_issue": source_issue,
        "target_repository": target_repo,
        "record": record,
    }


def main() -> int:
    gateway_repo = os.environ["GITHUB_REPOSITORY"]
    issue_number = int(os.environ["AUTH_ISSUE_NUMBER"])
    github_token = os.environ["GITHUB_TOKEN"]
    app_token = os.environ["GATEWAY_APP_TOKEN"]
    partial_result: dict[str, Any] | None = None
    try:
        dispatch = validate_dispatch_context(
            github_token=github_token,
            gateway_repo=gateway_repo,
            auth_issue_number=os.environ["AUTH_ISSUE_NUMBER"],
            auth_sha256=os.environ["AUTH_ISSUE_SHA256"],
            gateway_request_id=os.environ["GATEWAY_REQUEST_ID"],
            source_issue_number=os.environ["GATEWAY_SOURCE_ISSUE_NUMBER"],
            actor_id=os.environ["GATEWAY_ACTOR_ID"],
            actor_login=os.environ["GATEWAY_ACTOR_LOGIN"],
            dispatch_actor_id=os.environ["GATEWAY_DISPATCH_ACTOR_ID"],
        )
        issue = dispatch["authorization_issue"]
        target_repo = dispatch["target_repository"]
        record = dispatch["record"]
        inventory = _get_inventory(target_repo, app_token, app_token, record)
        plan, rejected = validate_inventory_partial(record, inventory)
        remaining = int(inventory.get("graphql_rate_limit", {}).get("remaining", 0))
        proof_query_count = int(inventory.get("graphql_proof_query_count", 0))
        mutation_chunks = (len(plan) + 9) // 10
        required = (proof_query_count + mutation_chunks) * 10 + 50
        if remaining < required:
            reset_at = inventory.get("graphql_rate_limit", {}).get("resetAt", "unknown")
            raise CleanupError(
                f"GraphQL quota is insufficient for this batch; remaining={remaining}, "
                f"required={required}, resetAt={reset_at}. No refs were deleted."
            )
        owner, name = target_repo.split("/", 1)
        fresh, _ = _graphql_state(app_token, owner, name, [item["ref"] for item in plan])
        if fresh["default_branch"] != inventory["default_branch"]:
            raise CleanupError("default branch changed between preflight and mutation")
        for item in plan:
            current = fresh["refs"].get(item["ref"])
            if not current or current.get("sha") != item["expected_sha"] or current.get("id") != item["ref_id"]:
                raise CleanupError(f"branch ref changed between preflight and mutation: {item['ref']}")
        mutation_errors = False
        for mutation in build_delete_mutation_batches(plan, chunk_size=10) if plan else []:
            try:
                mutation_result = _graphql(app_token, mutation, allow_errors=True)
                mutation_errors = mutation_errors or bool(mutation_result.get("_errors"))
            except CleanupError:
                mutation_errors = True
                continue

        postflight, _ = _graphql_state(
            app_token, owner, name, [item["ref"] for item in plan]
        ) if plan else ({"refs": {}}, {})
        outcome = summarize_postflight(plan, postflight["refs"], mutation_errors)
        per_ref = [
            {
                "ref": item["ref"],
                "expected_sha": item["expected_sha"],
                "status": "deleted_verified" if item["ref"] in outcome["deleted_refs"] else "still_present",
                "observed_sha": (postflight["refs"].get(item["ref"]) or {}).get("sha"),
            }
            for item in plan
        ] + rejected
        deleted = outcome["deleted_refs"]
        result = {
            "batch_id": record["batch_id"],
            "authorization_issue": issue_number,
            "gateway_request_id": os.environ["GATEWAY_REQUEST_ID"],
            "source_issue_number": int(os.environ["GATEWAY_SOURCE_ISSUE_NUMBER"]),
            "gateway_app_actor_id": int(os.environ["GATEWAY_DISPATCH_ACTOR_ID"]),
            "default_branch_sha": record["expected_default_branch_sha"],
            "status": "completed" if not rejected and not outcome["remaining_refs"] else "partial",
            "deleted_refs": deleted,
            "remaining_refs": outcome["remaining_refs"],
            "per_ref": per_ref,
            "verified": True,
            "graphql_mutation_errors": outcome["graphql_mutation_errors"],
            "graphql_proof_query_count": proof_query_count,
        }
        _post_comment(github_token, gateway_repo, issue_number, RESULT_PREFIX + "\n" + json.dumps(result, indent=2, sort_keys=True))
        _summary(
            "## Branch cleanup batch\n\n"
            + "\n".join(
                [f"- Deleted and verified {ref}." for ref in deleted]
                + [
                    f"- {item['status']}: {item['ref']} — {item.get('reason', item.get('observed_sha', 'requires review'))}."
                    for item in per_ref if item["status"] != "deleted_verified"
                ]
            )
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        message = str(exc) if isinstance(exc, CleanupError) else "unexpected cleanup failure; inspect the workflow log"
        failure = {
            "batch_issue": issue_number,
            "verified": False,
            "error": message,
            "mutation_attempted": "mutation" in locals(),
        }
        if partial_result is not None:
            failure.update(partial_result)
        try:
            _post_comment(
                github_token,
                gateway_repo,
                issue_number,
                "gateway-branch-cleanup-result:v1\n" + json.dumps(failure, indent=2, sort_keys=True),
            )
        except Exception:
            pass
        _summary("## Branch cleanup batch failed\n\n" + message)
        print(json.dumps(failure, indent=2, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
