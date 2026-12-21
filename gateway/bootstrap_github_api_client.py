"""Target-scoped Gateway App GitHub API client for Bootstrap.

The Gateway owns token minting and custody. This adapter receives the already
minted target installation token and is passed as the injected client object to
Bootstrap's transport protocol without exposing credentials to files or manifests.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any
import urllib.error
import urllib.request

from .api_usage import record_api_request
from .mutation_lifecycle import annotate_graphql_errors, begin_mutation, finish_mutation


class GatewayGitHubApiClientError(RuntimeError):
    """Safe, credential-free GitHub transport failure."""


class GatewayAppGitHubApiClient:
    API_BASE = "https://api.github.com/"
    _REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    _POST_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(?:git/(?:blobs|trees|commits|refs)|pulls)$"
    )
    _PATCH_REF_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/git/refs/heads/([A-Za-z0-9._/-]{1,200})$"
    )
    _GET_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(?:releases|tags)(?:\?per_page=100)?$"
    )
    _RULESETS_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/rulesets\?per_page=100$"
    )
    _RULESET_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/rulesets/([1-9][0-9]*)$"
    )
    _COMPARE_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/compare/([0-9a-f]{40})[.][.][.]([0-9a-f]{40})$"
    )
    _COMMIT_HISTORY_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/commits\?per_page=100$"
    )
    _TARGET_COMMIT_HISTORY_QUERY = (
        "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
        "defaultBranchRef{target{... on Commit{history(first:100){"
        "nodes{oid author{name email user{login}} committer{name email user{login}}}}}}}}}"
    )

    def __init__(self, installation_token: str, target_repository: str, *, source_token: str | None = None, timeout: int = 30) -> None:
        if not isinstance(installation_token, str) or not installation_token.strip():
            raise ValueError("target installation token is required")
        if not isinstance(target_repository, str) or not self._REPOSITORY.fullmatch(target_repository):
            raise ValueError("target repository must use owner/name form")
        if type(timeout) is not int or timeout < 1 or timeout > 120:
            raise ValueError("timeout must be between 1 and 120 seconds")
        if source_token is not None and (not isinstance(source_token, str) or not source_token.strip()):
            raise ValueError("Gateway source read token must be non-empty")
        self._installation_token = installation_token
        self._source_token = source_token
        self.target_repository = target_repository.lower()
        self._target_repository_node_id: str | None = None
        self._target_default_branch: str | None = None
        self.timeout = timeout

    def __repr__(self) -> str:
        return f"GatewayAppGitHubApiClient(target_repository={self.target_repository!r})"

    def _assert_target(self, owner: str, name: str) -> None:
        if f"{owner}/{name}".lower() != self.target_repository:
            raise ValueError("GitHub API request is outside the target-scoped installation")

    def _request(self, method: str, endpoint: str, payload: dict[str, Any] | None = None) -> Any:
        if not isinstance(endpoint, str) or endpoint.startswith("/") or "://" in endpoint or any(part == ".." for part in endpoint.split("/")):
            raise ValueError("GitHub API endpoint must be a relative allowlisted path")
        body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            self.API_BASE + endpoint,
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {self._installation_token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "github-agent-gateway-bootstrap-adapter",
            },
        )
        started = time.monotonic()
        api_family = "graphql" if endpoint == "graphql" else "rest"
        mutation = begin_mutation(method, endpoint, payload, client_family="bootstrap_app")
        status = None
        raw = b""
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                status = getattr(response, "status", 200)
                elapsed_ms = int((time.monotonic() - started) * 1000)
                record_api_request(
                    credential_kind="installation", api_family=api_family, method=method,
                    endpoint=endpoint, status_code=status,
                    elapsed_ms=elapsed_ms, headers=getattr(response, "headers", {}),
                )
        except urllib.error.HTTPError as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            record_api_request(
                credential_kind="installation", api_family=api_family, method=method,
                endpoint=endpoint, status_code=exc.code,
                elapsed_ms=elapsed_ms, headers=exc.headers,
            )
            finish_mutation(mutation, status=exc.code, response=None, elapsed_ms=elapsed_ms, error=exc)
            raise GatewayGitHubApiClientError(f"GitHub API returned HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            record_api_request(
                credential_kind="installation", api_family=api_family, method=method,
                endpoint=endpoint, status_code=None,
                elapsed_ms=elapsed_ms, headers={},
            )
            finish_mutation(mutation, status=None, response=None, elapsed_ms=elapsed_ms, error=exc)
            raise GatewayGitHubApiClientError("GitHub API transport failed") from None
        if not raw:
            finish_mutation(mutation, status=status, response=raw, elapsed_ms=elapsed_ms)
            return {}
        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            finish_mutation(
                mutation, status=status, response=raw, elapsed_ms=elapsed_ms,
                error=exc, response_unreadable=True,
            )
            raise GatewayGitHubApiClientError("GitHub API returned invalid JSON") from None
        finish_mutation(mutation, status=status, response=raw, elapsed_ms=elapsed_ms)
        return result

    def _public_source_rest(self, endpoint: str) -> Any:
        """Read only allowlisted Bootstrap source endpoints with the Gateway discovery token."""
        if not self._source_token:
            raise ValueError("Gateway source read token is required for Bootstrap source access")
        if endpoint != "repos/mojtaba-arvin/github-repository-bootstrap" and not re.fullmatch(
            r"repos/mojtaba-arvin/github-repository-bootstrap/commits/[A-Za-z0-9._/-]{1,200}", endpoint
        ):
            raise ValueError("public Bootstrap REST route is not allowlisted")
        if ".." in endpoint:
            raise ValueError("public Bootstrap REST route is not allowlisted")
        request = urllib.request.Request(
            self.API_BASE + endpoint,
            method="GET",
            headers={
                "Authorization": f"Bearer {self._source_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "github-agent-gateway-bootstrap-source-reader",
            },
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                record_api_request(
                    credential_kind="installation", api_family="rest", method="GET",
                    endpoint=endpoint, status_code=getattr(response, "status", 200),
                    elapsed_ms=int((time.monotonic() - started) * 1000), headers=getattr(response, "headers", {}),
                )
        except urllib.error.HTTPError as exc:
            record_api_request(
                credential_kind="installation", api_family="rest", method="GET",
                endpoint=endpoint, status_code=exc.code,
                elapsed_ms=int((time.monotonic() - started) * 1000), headers=exc.headers,
            )
            raise GatewayGitHubApiClientError(f"Public Bootstrap REST returned HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            record_api_request(
                credential_kind="installation", api_family="rest", method="GET",
                endpoint=endpoint, status_code=None,
                elapsed_ms=int((time.monotonic() - started) * 1000), headers={},
            )
            raise GatewayGitHubApiClientError("Public Bootstrap REST transport failed") from None
        try:
            result = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise GatewayGitHubApiClientError("Public Bootstrap REST returned invalid JSON") from None
        if not isinstance(result, (dict, list)):
            raise GatewayGitHubApiClientError("Public Bootstrap REST response is invalid")
        return result

    def _public_source_graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        """Translate the reviewed source GraphQL reads to authenticated, read-only REST GETs."""
        if not re.match(r"^\s*query\b", query, re.IGNORECASE):
            raise ValueError("public Bootstrap source access permits read-only GraphQL queries")
        if "defaultBranchRef" in query and "nameWithOwner" in query:
            repository = self._public_source_rest("repos/mojtaba-arvin/github-repository-bootstrap")
            branch = repository.get("default_branch") if isinstance(repository, dict) else None
            if not isinstance(branch, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", branch) or ".." in branch:
                raise GatewayGitHubApiClientError("Public Bootstrap repository default branch is invalid")
            commit = self._public_source_rest(
                f"repos/mojtaba-arvin/github-repository-bootstrap/commits/{branch}"
            )
            if not isinstance(commit, dict) or not isinstance(commit.get("sha"), str):
                raise GatewayGitHubApiClientError("Public Bootstrap default branch commit is unavailable")
            return {"repository": {
                "id": repository.get("id"),
                "nameWithOwner": repository.get("full_name"),
                "isArchived": repository.get("archived"),
                "isDisabled": repository.get("disabled", False),
                "defaultBranchRef": {
                    "name": branch,
                    "target": {"oid": commit["sha"]},
                },
            }}
        expression = variables.get("expression")
        if "object(expression:$expression)" in query and isinstance(expression, str) and re.fullmatch(r"[0-9a-f]{40}", expression):
            commit = self._public_source_rest(
                f"repos/mojtaba-arvin/github-repository-bootstrap/commits/{expression}"
            )
            if not isinstance(commit, dict) or not isinstance(commit.get("sha"), str) or not isinstance(commit.get("commit"), dict):
                raise GatewayGitHubApiClientError("Public Bootstrap commit object is unavailable")
            tree = commit["commit"].get("tree") or {}
            parents = commit.get("parents") or []
            return {"repository": {"object": {
                "oid": commit["sha"],
                "tree": {"oid": tree.get("sha")},
                "parents": {"nodes": [{"oid": item.get("sha")} for item in parents if isinstance(item, dict)]},
            }}}
        raise ValueError("public Bootstrap source GraphQL operation is not in the read-only allowlist")

    @staticmethod
    def _normalize_graphql(query: str) -> str:
        return re.sub(r"\s+", "", query)

    def _target_commit_history(self, owner: str, name: str) -> dict[str, Any]:
        """Translate only Bootstrap's bounded identity-history read to target-scoped REST."""
        self._assert_target(owner, name)
        commits = self.rest("GET", f"repos/{owner}/{name}/commits?per_page=100")
        if not isinstance(commits, list):
            raise GatewayGitHubApiClientError("GitHub commit history response is not a list")
        nodes: list[dict[str, Any]] = []
        for item in commits:
            if not isinstance(item, dict):
                raise GatewayGitHubApiClientError("GitHub commit history contains an invalid entry")
            sha = item.get("sha")
            commit_data = item.get("commit")
            author_user = item.get("author") or {}
            committer_user = item.get("committer") or {}
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
                raise GatewayGitHubApiClientError("GitHub commit history contains an invalid SHA")
            if not isinstance(commit_data, dict) or not isinstance(author_user, dict) or not isinstance(committer_user, dict):
                raise GatewayGitHubApiClientError("GitHub commit history contains an invalid identity record")
            author_data = commit_data.get("author") or {}
            committer_data = commit_data.get("committer") or {}
            if not isinstance(author_data, dict) or not isinstance(committer_data, dict):
                raise GatewayGitHubApiClientError("GitHub commit history contains an invalid identity record")
            nodes.append({
                "oid": sha,
                "author": {
                    "name": author_data.get("name"),
                    "email": author_data.get("email"),
                    "user": {"login": author_user.get("login")} if author_user.get("login") else None,
                },
                "committer": {
                    "name": committer_data.get("name"),
                    "email": committer_data.get("email"),
                    "user": {"login": committer_user.get("login")} if committer_user.get("login") else None,
                },
            })
        return {"repository": {"defaultBranchRef": {"target": {"history": {"nodes": nodes}}}}}

    def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(query, str) or not query.strip() or not isinstance(variables, dict):
            raise ValueError("GraphQL query and variables are required")
        if "owner" in variables or "name" in variables:
            request_repository = f"{variables.get('owner', '')}/{variables.get('name', '')}".lower()
            if request_repository == self.target_repository:
                if self._normalize_graphql(query) == self._normalize_graphql(self._TARGET_COMMIT_HISTORY_QUERY):
                    return self._target_commit_history(variables["owner"], variables["name"])
                response = self._request("POST", "graphql", {"query": query, "variables": variables})
            elif request_repository == "mojtaba-arvin/github-repository-bootstrap":
                return self._public_source_graphql(query, variables)
            else:
                raise ValueError("GraphQL request is outside the target-scoped installation and public source allowlist")
        elif isinstance(variables.get("query"), str):
            if f"repo:{self.target_repository}" not in variables["query"].lower():
                raise ValueError("GraphQL search is outside the target-scoped installation")
            response = self._request("POST", "graphql", {"query": query, "variables": variables})
        else:
            mutation_input = variables.get("input")
            repository_id = mutation_input.get("repositoryId") if isinstance(mutation_input, dict) else None
            allowed_mutation = re.search(
                r"\b(?:createIssue|createPullRequest)\s*\(\s*input\s*:\s*\$input\s*\)",
                query,
            )
            if (
                not query.lstrip().lower().startswith("mutation")
                or not isinstance(repository_id, str)
                or not self._target_repository_node_id
                or repository_id != self._target_repository_node_id
                or allowed_mutation is None
            ):
                raise ValueError("GraphQL mutation must identify the exact verified target repository")
            response = self._request("POST", "graphql", {"query": query, "variables": variables})
        if not isinstance(response, dict) or response.get("errors"):
            errors = response.get("errors") if isinstance(response, dict) else None
            annotate_graphql_errors(len(errors) if isinstance(errors, list) else 0, [item.get("type", "") for item in errors if isinstance(item, dict)] if isinstance(errors, list) else [])
            raise GatewayGitHubApiClientError("GitHub GraphQL request returned an error")
        data = response.get("data")
        if not isinstance(data, dict):
            raise GatewayGitHubApiClientError("GitHub GraphQL response has no data object")
        target_repository = data.get("repository")
        if isinstance(target_repository, dict):
            node_id = target_repository.get("id")
            name_with_owner = target_repository.get("nameWithOwner")
            if (
                isinstance(node_id, str) and node_id
                and isinstance(name_with_owner, str)
                and name_with_owner.lower() == self.target_repository
            ):
                if self._target_repository_node_id not in (None, node_id):
                    raise GatewayGitHubApiClientError("Target repository GraphQL identity changed during the operation")
                self._target_repository_node_id = node_id
                default_branch_ref = target_repository.get("defaultBranchRef")
                if isinstance(default_branch_ref, dict):
                    default_branch = default_branch_ref.get("name")
                    if isinstance(default_branch, str) and default_branch:
                        if self._target_default_branch not in (None, default_branch):
                            raise GatewayGitHubApiClientError("Target repository default branch changed during the operation")
                        self._target_default_branch = default_branch
        return data

    def rest(self, method: str, endpoint: str, payload: dict[str, Any] | None = None) -> Any:
        if method == "POST":
            match = self._POST_ROUTE.fullmatch(endpoint)
            if not match or payload is None:
                raise ValueError("REST POST route is not allowlisted")
            self._assert_target(*match.groups())
        elif method == "GET":
            match = self._GET_ROUTE.fullmatch(endpoint) or self._COMMIT_HISTORY_ROUTE.fullmatch(endpoint)
            compare_match = self._COMPARE_ROUTE.fullmatch(endpoint)
            rulesets_match = self._RULESETS_ROUTE.fullmatch(endpoint)
            ruleset_match = self._RULESET_ROUTE.fullmatch(endpoint)
            if payload is not None or (
                match is None and compare_match is None
                and rulesets_match is None and ruleset_match is None
            ):
                raise ValueError("REST GET route is not allowlisted")
            if compare_match is not None:
                self._assert_target(*compare_match.groups()[:2])
            elif rulesets_match is not None or ruleset_match is not None:
                ruleset_route = rulesets_match or ruleset_match
                self._assert_target(*ruleset_route.groups()[:2])
            else:
                self._assert_target(*match.groups())
        elif method == "PATCH":
            match = self._PATCH_REF_ROUTE.fullmatch(endpoint)
            if match is None or not isinstance(payload, dict) or set(payload) != {"sha", "force"}:
                raise ValueError("REST PATCH route is not allowlisted")
            owner, name, branch_ref = match.groups()
            self._assert_target(owner, name)
            segments = branch_ref.split("/")
            if self._target_repository_node_id is None or self._target_default_branch is None:
                raise ValueError("Target repository identity and default branch must be verified before ref updates")
            if branch_ref == self._target_default_branch:
                raise ValueError("Direct updates to the target default branch are not allowed")
            if (
                branch_ref.startswith("/")
                or branch_ref.endswith("/")
                or "//" in branch_ref
                or ".." in branch_ref
                or "@{" in branch_ref
                or any(segment.startswith(".") or segment.endswith(".") or segment.endswith(".lock") for segment in segments)
                or payload.get("force") is not False
                or not isinstance(payload.get("sha"), str)
                or not re.fullmatch(r"[0-9a-f]{40}", payload["sha"])
            ):
                raise ValueError("Git ref update must be a guarded non-force fast-forward")
        else:
            raise ValueError("REST method is not allowlisted")
        response = self._request(method, endpoint, payload)
        if not isinstance(response, (dict, list)):
            raise GatewayGitHubApiClientError("GitHub REST response is not a JSON object or list")
        return response
