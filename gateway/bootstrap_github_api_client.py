"""Target-scoped Gateway App GitHub API client for Bootstrap.

The Gateway owns token minting and custody. This adapter receives the already
minted target installation token and is passed as the injected client object to
Bootstrap's transport protocol without exposing credentials to files or manifests.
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
    _POST_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(?:git/(?:blobs|trees|commits|refs)|pulls)$"
    )
    _GET_ROUTE = re.compile(
        r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(?:releases|tags)(?:\?per_page=100)?$"
    )

    def __init__(self, installation_token: str, target_repository: str, *, source_token: str | None = None, source_repository: str | None = None, timeout: int = 30) -> None:
        if not isinstance(installation_token, str) or not installation_token.strip():
            raise ValueError("target installation token is required")
        if not isinstance(target_repository, str) or not self._REPOSITORY.fullmatch(target_repository):
            raise ValueError("target repository must use owner/name form")
        if type(timeout) is not int or timeout < 1 or timeout > 120:
            raise ValueError("timeout must be between 1 and 120 seconds")
        if (source_token is None) != (source_repository is None):
            raise ValueError("source token and source repository must be configured together")
        if source_repository is not None and (not isinstance(source_repository, str) or not self._REPOSITORY.fullmatch(source_repository)):
            raise ValueError("source repository must use owner/name form")
        if source_repository is not None and source_repository.lower() == target_repository.lower():
            raise ValueError("source repository must differ from the target repository")
        if source_token is not None and (not isinstance(source_token, str) or not source_token.strip()):
            raise ValueError("source read token must be non-empty")
        self._installation_token = installation_token
        self.target_repository = target_repository.lower()
        self._source_token = source_token
        self.source_repository = source_repository.lower() if source_repository else None
        self.timeout = timeout

    def __repr__(self) -> str:
        return f"GatewayAppGitHubApiClient(target_repository={self.target_repository!r}, source_repository={self.source_repository!r})"

    def _assert_target(self, owner: str, name: str) -> None:
        if f"{owner}/{name}".lower() != self.target_repository:
            raise ValueError("GitHub API request is outside the target-scoped installation")

    def _request(self, method: str, endpoint: str, payload: dict[str, Any] | None = None, *, token: str | None = None) -> Any:
        if not isinstance(endpoint, str) or endpoint.startswith("/") or "://" in endpoint or ".." in endpoint:
            raise ValueError("GitHub API endpoint must be a relative allowlisted path")
        body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            self.API_BASE + endpoint,
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {token or self._installation_token}",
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
        selected_token = self._installation_token
        if "owner" in variables or "name" in variables:
            requested_repository = f"{variables.get('owner', '')}/{variables.get('name', '')}".lower()
        elif isinstance(variables.get("query"), str):
            match = re.search(r"(?:^|\s)repo:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:\s|$)", variables["query"], re.IGNORECASE)
            requested_repository = match.group(1).lower() if match else ""
        else:
            raise ValueError("GraphQL request must identify an exact repository")
        if requested_repository == self.target_repository:
            selected_token = self._installation_token
        elif self.source_repository and requested_repository == self.source_repository and self._source_token:
            if re.search(r"\bmutation\b", query, re.IGNORECASE):
                raise ValueError("source repository GraphQL access is read-only")
            selected_token = self._source_token
        else:
            raise ValueError("GraphQL request is outside the target-scoped installation or source allowlist")
        response = self._request("POST", "graphql", {"query": query, "variables": variables}, token=selected_token)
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
