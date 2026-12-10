"""Dual-scope Gateway App GitHub API client for Bootstrap.

Target operations use the exact target installation token. Immutable Bootstrap
source reads use a separate read-only token scoped only to the canonical source
repository. No token is written to files or manifests.
"""
from __future__ import annotations

import json
import re
from typing import Any
import urllib.error
import urllib.request


class GatewayGitHubApiClientError(RuntimeError):
    """Safe, credential-free GitHub transport failure."""


class GatewayAppGitHubApiClient:
    API_BASE = "https://api.github.com/"
    _REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    SOURCE_REPOSITORY = "mojtaba-arvin/github-repository-bootstrap"
    _POST_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(?:git/(?:blobs|trees|commits|refs)|pulls)$"
    )
    _GET_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(?:releases|tags)(?:\?per_page=100)?$"
    )

    def __init__(
        self,
        installation_token: str,
        target_repository: str,
        *,
        source_installation_token: str | None = None,
        source_repository: str | None = None,
        timeout: int = 30,
    ) -> None:
        if not isinstance(installation_token, str) or not installation_token.strip():
            raise ValueError("target installation token is required")
        if not isinstance(target_repository, str) or not self._REPOSITORY.fullmatch(target_repository):
            raise ValueError("target repository must use owner/name form")
        if (source_installation_token is None) != (source_repository is None):
            raise ValueError("source installation token and repository must be supplied together")
        if source_repository is not None:
            if not isinstance(source_repository, str) or not self._REPOSITORY.fullmatch(source_repository):
                raise ValueError("source repository must use owner/name form")
            if source_repository.lower() != self.SOURCE_REPOSITORY:
                raise ValueError("source repository must be the canonical Bootstrap repository")
            if source_repository.lower() == target_repository.lower():
                raise ValueError("source and target repositories must be distinct")
            if not isinstance(source_installation_token, str) or not source_installation_token.strip():
                raise ValueError("source installation token is required")
        if type(timeout) is not int or timeout < 1 or timeout > 120:
            raise ValueError("timeout must be between 1 and 120 seconds")
        self._installation_token = installation_token
        self.target_repository = target_repository.lower()
        self._source_installation_token = source_installation_token
        self.source_repository = source_repository.lower() if source_repository else None
        self.timeout = timeout

    def __repr__(self) -> str:
        return (
            f"GatewayAppGitHubApiClient(target_repository={self.target_repository!r}, "
            f"source_repository={self.source_repository!r})"
        )

    def _assert_target(self, owner: str, name: str) -> None:
        if f"{owner}/{name}".lower() != self.target_repository:
            raise ValueError("REST operations are restricted to the exact target repository")

    def _request(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        *,
        installation_token: str | None = None,
    ) -> Any:
        if not isinstance(endpoint, str) or endpoint.startswith("/") or "://" in endpoint or ".." in endpoint:
            raise ValueError("GitHub API endpoint must be a relative allowlisted path")
        body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            self.API_BASE + endpoint,
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {installation_token or self._installation_token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "github-agent-gateway-bootstrap-adapter",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise GatewayGitHubApiClientError(f"GitHub API returned HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise GatewayGitHubApiClientError("GitHub API transport failed") from None
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise GatewayGitHubApiClientError("GitHub API returned invalid JSON") from None

    def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(query, str) or not query.strip() or not isinstance(variables, dict):
            raise ValueError("GraphQL query and variables are required")
        if "owner" in variables or "name" in variables:
            owner, name = variables.get("owner"), variables.get("name")
            if not isinstance(owner, str) or not isinstance(name, str):
                raise ValueError("GraphQL repository variables must be exact owner/name strings")
            repository = f"{owner}/{name}".lower()
            if repository == self.target_repository:
                token = self._installation_token
            elif self.source_repository is not None and repository == self.source_repository:
                token = self._source_installation_token
                if not token:
                    raise ValueError("read-only Bootstrap source installation token is unavailable")
                if not re.match(r"^\s*query\b", query, re.IGNORECASE):
                    raise ValueError("Bootstrap source token permits read-only GraphQL queries")
                repository_fields = re.findall(r"\brepository\s*\(", query, re.IGNORECASE)
                exact_source_field = re.search(
                    r"\brepository\s*\(\s*owner\s*:\s*\$owner\s*,\s*name\s*:\s*\$name\s*\)",
                    query,
                    re.IGNORECASE,
                )
                if len(repository_fields) != 1 or exact_source_field is None:
                    raise ValueError("Bootstrap source GraphQL query must address only the exact source repository variables")
            else:
                raise ValueError("GraphQL request is outside the exact target/source repository allowlist")
        elif isinstance(variables.get("query"), str):
            match = re.search(r"\brepo:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", variables["query"], re.IGNORECASE)
            if match is None or f"{match.group(1)}".lower() != self.target_repository:
                raise ValueError("GraphQL search is outside the exact target repository")
            token = self._installation_token
        else:
            raise ValueError("GraphQL request must identify an exact allowed repository")
        response = self._request(
            "POST", "graphql", {"query": query, "variables": variables},
            installation_token=token,
        )
        if not isinstance(response, dict) or response.get("errors"):
            raise GatewayGitHubApiClientError("GitHub GraphQL request returned an error")
        data = response.get("data")
        if not isinstance(data, dict):
            raise GatewayGitHubApiClientError("GitHub GraphQL response has no data object")
        return data

    def rest(self, method: str, endpoint: str, payload: dict[str, Any] | None = None) -> Any:
        if method == "POST":
            match = self._POST_ROUTE.fullmatch(endpoint)
            if not match or payload is None:
                raise ValueError("REST POST route is not allowlisted")
            self._assert_target(*match.groups())
        elif method == "GET":
            match = self._GET_ROUTE.fullmatch(endpoint)
            if not match or payload is not None:
                raise ValueError("REST GET route is not allowlisted")
            self._assert_target(*match.groups())
        else:
            raise ValueError("REST method is not allowlisted")
        response = self._request(method, endpoint, payload)
        if not isinstance(response, (dict, list)):
            raise GatewayGitHubApiClientError("GitHub REST response is not a JSON object or list")
        return response
