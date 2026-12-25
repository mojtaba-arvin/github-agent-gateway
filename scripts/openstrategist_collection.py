#!/usr/bin/env python3
"""Discover public repositories installed on the read-only Gateway App.

This stage inventories installation scope only. It never writes to source repositories
and never emits installation tokens or private repository metadata.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gateway.api_cli import write_usage_artifact
from gateway.api_usage import ApiUsageCollector, capture_api_usage, record_api_request

try:
    import jwt
except ImportError:  # Tests can exercise contracts without installing the optional workflow dependency.
    jwt = None

API_ROOT = "https://api.github.com"
API_VERSION = "2022-11-28"
USER_AGENT = "OpenStrategist-Gateway"
SOURCE_PERMISSIONS = {
    "actions": "read",
    "checks": "read",
    "contents": "read",
    "issues": "read",
    "metadata": "read",
    "pull_requests": "read",
}
MAX_INSTALLATIONS = 200
MAX_REPOSITORIES = 1000
def configured_max_pages(raw: str | None) -> int:
    if raw is None or not raw.strip():
        return 20
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("OPENSTRATEGIST_MAX_PAGES must be an integer from 1 to 20") from exc
    if not 1 <= value <= 20:
        raise ValueError("OPENSTRATEGIST_MAX_PAGES must be an integer from 1 to 20")
    return value


MAX_PAGES = configured_max_pages(os.environ.get("OPENSTRATEGIST_MAX_PAGES"))
INSTALLATION_INVENTORY_PAGE_SIZE = 50
INSTALLATION_INVENTORY_MAX_PAGES = 20
SOURCE_ACTIVITY_WINDOW = timedelta(days=14)
REPOSITORY_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class CollectionError(RuntimeError):
    """Safe, non-sensitive collection failure."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def is_recently_active_public_repository(repository: dict[str, Any], *, now: datetime | None = None) -> bool:
    """Fail closed unless a public, non-fork, non-archived repo was pushed within 14 days."""
    if repository.get("private") is not False or repository.get("visibility") != "public":
        return False
    if repository.get("archived") is not False or repository.get("fork") is not False:
        return False
    pushed_at = repository.get("pushed_at")
    if not isinstance(pushed_at, str) or not pushed_at:
        return False
    try:
        pushed = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if pushed.tzinfo is None:
        return False
    current = now or datetime.now(timezone.utc)
    age = current - pushed.astimezone(timezone.utc)
    return timedelta(0) <= age <= SOURCE_ACTIVITY_WINDOW


def normalize_private_key(private_key: str) -> str:
    """Accept PEM secrets stored with either real or escaped newline characters."""
    value = private_key.strip().lstrip("\ufeff")
    if "\n" not in value and "\\n" in value and "-----BEGIN " in value:
        value = value.replace("\\n", "\n")
    return value


def create_app_jwt(app_id: str, private_key: str, *, now: int | None = None) -> str:
    if not app_id.isdigit() or not private_key.strip():
        raise CollectionError("Gateway App identity is not configured")
    normalized_key = normalize_private_key(private_key)
    if "-----BEGIN " not in normalized_key or "PRIVATE KEY-----" not in normalized_key:
        raise CollectionError(
            "Gateway App private key is not PEM-formatted; replace the secret with the App's complete PEM private key"
        )
    issued_at = int(time.time()) if now is None else now
    payload = {"iat": issued_at - 60, "exp": issued_at + 540, "iss": app_id}
    if jwt is None:
        raise CollectionError("PyJWT is required by the scheduled collection workflow")
    try:
        token = jwt.encode(payload, normalized_key, algorithm="RS256")
    except Exception as exc:
        # Never include the exception message: crypto libraries may include key material.
        raise CollectionError(
            "Gateway App private key could not be parsed or used for RS256 signing "
            f"(crypto_error={type(exc).__name__}); verify the complete PEM secret and matching App ID"
        ) from None
    if not isinstance(token, str) or not token:
        raise CollectionError("Gateway App authentication token was empty")
    return token

class GitHubAppClient:
    def __init__(self, token: str, *, credential_kind: str = "unknown", timeout: int = 20):
        if not token or "\n" in token or "\r" in token:
            raise CollectionError("GitHub authentication token is missing or invalid")
        if credential_kind not in {"app_jwt", "installation", "job_token", "user", "anonymous", "unknown"}:
            raise CollectionError("GitHub credential classification is invalid")
        self.token = token
        self.credential_kind = credential_kind
        self.timeout = timeout

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[Any, dict[str, str]]:
        if not path.startswith("/") or path.startswith("//") or ".." in path.split("/"):
            raise CollectionError("unsafe GitHub API path")
        body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            API_ROOT + path,
            data=body,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + self.token,
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": USER_AGENT,
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
        )
        for attempt in range(2):
            started = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    response_headers = response.headers
                    raw = response.read(2_000_001)
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    record_api_request(
                        credential_kind=self.credential_kind, api_family="rest", method=method,
                        endpoint=path, status_code=response.status, elapsed_ms=elapsed_ms,
                        headers=response_headers,
                    )
                    if len(raw) > 2_000_000:
                        raise CollectionError("GitHub API response exceeded the configured size limit")
                    value = json.loads(raw.decode("utf-8")) if raw else None
                    return value, {key.lower(): value for key, value in response_headers.items()}
            except urllib.error.HTTPError as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                record_api_request(
                    credential_kind=self.credential_kind, api_family="rest", method=method,
                    endpoint=path, status_code=exc.code, elapsed_ms=elapsed_ms, headers=exc.headers,
                )
                rate_limited = exc.code == 429 or (
                    exc.code == 403 and (
                        exc.headers.get("X-RateLimit-Remaining") == "0"
                        or exc.headers.get("Retry-After") is not None
                    )
                )
                retryable = rate_limited or exc.code >= 500
                if retryable and attempt == 0:
                    try:
                        delay = int(exc.headers.get("Retry-After", "2"))
                    except (TypeError, ValueError):
                        delay = 2
                    time.sleep(min(max(delay, 1), 30))
                    continue
                if rate_limited:
                    raise CollectionError(f"GitHub API rate limit exhausted (HTTP {exc.code})") from None
                if exc.code >= 500:
                    raise CollectionError(f"GitHub API is temporarily unavailable (HTTP {exc.code})") from None
                if exc.code in (401, 403, 404):
                    raise CollectionError(f"GitHub API rejected the request (HTTP {exc.code})") from None
                raise CollectionError(f"GitHub API request failed (HTTP {exc.code})") from None
            except (urllib.error.URLError, TimeoutError, OSError):
                elapsed_ms = int((time.monotonic() - started) * 1000)
                record_api_request(
                    credential_kind=self.credential_kind, api_family="rest", method=method,
                    endpoint=path, status_code=None, elapsed_ms=elapsed_ms, headers={},
                )
                if attempt == 0:
                    time.sleep(2)
                    continue
                raise CollectionError("GitHub API transport failed after one retry") from None
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise CollectionError("GitHub API response validation failed") from None

    def paginate(
        self,
        path: str,
        *,
        collection_key: str | None = None,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        page_limit = MAX_PAGES if max_pages is None else max_pages
        if type(page_limit) is not int or not 1 <= page_limit <= 20:
            raise CollectionError("GitHub pagination page limit is invalid")
        next_url = API_ROOT + path
        expected_path = urllib.parse.urlparse(next_url).path
        results: list[dict[str, Any]] = []
        for _ in range(page_limit):
            parsed = urllib.parse.urlparse(next_url)
            if parsed.scheme != "https" or parsed.netloc != "api.github.com" or parsed.path != expected_path:
                raise CollectionError("GitHub pagination escaped the expected API collection")
            payload, headers = self.request_url(next_url)
            items = payload.get(collection_key, []) if collection_key and isinstance(payload, dict) else payload
            if not isinstance(items, list):
                raise CollectionError("GitHub API returned an unexpected collection shape")
            results.extend(item for item in items if isinstance(item, dict))
            if len(results) > MAX_REPOSITORIES:
                raise CollectionError("collection exceeded the configured repository/installations limit")
            link = headers.get("link", "")
            match = re.search(r'<([^>]+)>;\s*rel="next"', link)
            if not match:
                return results
            next_url = match.group(1)
        raise CollectionError(f"GitHub API pagination exceeded the configured page limit ({page_limit})")

    def request_url(self, url: str) -> tuple[Any, dict[str, str]]:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "api.github.com":
            raise CollectionError("refusing a GitHub API URL outside api.github.com")
        return self.request("GET", parsed.path + (("?" + parsed.query) if parsed.query else ""))

    def list_installations(self) -> list[dict[str, Any]]:
        return self.paginate(
            f"/app/installations?per_page={INSTALLATION_INVENTORY_PAGE_SIZE}",
            max_pages=INSTALLATION_INVENTORY_MAX_PAGES,
        )

    def create_installation_token(
        self, installation_id: int, *, repository_ids: list[int] | None = None
    ) -> str:
        if type(installation_id) is not int or installation_id <= 0:
            raise CollectionError("invalid GitHub App installation identifier")
        payload: dict[str, Any] = {"permissions": SOURCE_PERMISSIONS}
        if repository_ids is not None:
            if not repository_ids or any(type(value) is not int or value <= 0 for value in repository_ids):
                raise CollectionError("exact repository token requires positive repository IDs")
            if len(set(repository_ids)) != len(repository_ids):
                raise CollectionError("exact repository token contains duplicate repository IDs")
            payload["repository_ids"] = repository_ids
        result, _ = self.request(
            "POST",
            f"/app/installations/{installation_id}/access_tokens",
            payload,
        )
        token = result.get("token") if isinstance(result, dict) else None
        if not isinstance(token, str) or not token:
            raise CollectionError("GitHub did not return an installation token")
        return token

    def list_installation_repositories(self, installation_id: int) -> list[dict[str, Any]]:
        token = self.create_installation_token(installation_id)
        return GitHubAppClient(token, credential_kind="installation", timeout=self.timeout).paginate(
            f"/installation/repositories?per_page={INSTALLATION_INVENTORY_PAGE_SIZE}",
            collection_key="repositories",
            max_pages=INSTALLATION_INVENTORY_MAX_PAGES,
        )


def safe_inventory_failure_code(exc: Exception) -> str:
    """Return a non-sensitive diagnostic for installation inventory failures."""
    message = str(exc).lower()
    if "pagination exceeded" in message or "page limit" in message:
        return "installation_inventory_pagination_limit_reached"
    if "response exceeded" in message or "size limit" in message:
        return "installation_inventory_response_too_large"
    if "rate limit" in message or "http 429" in message:
        return "installation_inventory_rate_limited"
    if "http 401" in message:
        return "installation_inventory_credential_rejected"
    if "http 403" in message:
        return "installation_inventory_permission_denied"
    if "transport" in message:
        return "installation_inventory_transport_error"
    return "installation_inventory_unavailable"


def discover_public_repositories(client: Any) -> dict[str, Any]:
    installations = client.list_installations()
    if len(installations) > MAX_INSTALLATIONS:
        raise CollectionError("installation count exceeded the configured limit")
    output: list[dict[str, Any]] = []
    active_installation_ids: list[int] = []
    suspended_installation_ids: list[int] = []
    unavailable_installation_ids: list[int] = []
    unavailable_installation_errors: list[dict[str, Any]] = []
    total_repositories = 0
    for installation in installations:
        installation_id = installation.get("id")
        if type(installation_id) is not int or installation_id <= 0:
            raise CollectionError("GitHub returned an installation without a valid ID")
        if installation.get("suspended_at") or installation.get("suspended_by"):
            suspended_installation_ids.append(installation_id)
            continue
        active_installation_ids.append(installation_id)
        try:
            repositories = client.list_installation_repositories(installation_id)
        except CollectionError as exc:
            unavailable_installation_ids.append(installation_id)
            unavailable_installation_errors.append({
                "installation_id": installation_id,
                "failure_code": safe_inventory_failure_code(exc),
            })
            continue
        total_repositories += len(repositories)
        if total_repositories > MAX_REPOSITORIES:
            raise CollectionError("installed repository count exceeded the configured limit")
        public_repositories = []
        for repository in repositories:
            full_name = repository.get("full_name")
            repository_id = repository.get("id")
            if (
                not is_recently_active_public_repository(repository)
                or type(repository_id) is not int
                or repository_id <= 0
                or not isinstance(full_name, str)
                or not REPOSITORY_NAME_RE.fullmatch(full_name)
            ):
                continue
            public_repositories.append({
                "repository_id": repository_id,
                "full_name": full_name,
                "default_branch": repository.get("default_branch"),
                "pushed_at": repository.get("pushed_at"),
                "installation_id": installation_id,
            })
        if public_repositories:
            public_repositories.sort(key=lambda item: (item["repository_id"], item["full_name"].lower()))
            account = installation.get("account") or {}
            output.append({
                "installation_id": installation_id,
                "account_login": account.get("login") if isinstance(account, dict) else None,
                "repository_selection": installation.get("repository_selection"),
                "repositories": public_repositories,
            })
    output.sort(key=lambda item: item["installation_id"])
    return {
        "schema_version": 1,
        "generated_at": utc_now(),
        "visibility_policy": "public-and-recently-active-14-days-nonfork-nonarchived",
        "installation_count": len(active_installation_ids) - len(unavailable_installation_ids),
        "eligible_installation_count": len(output),
        "active_installation_count": len(active_installation_ids),
        "unavailable_installation_count": len(unavailable_installation_ids),
        "repository_count": sum(len(item["repositories"]) for item in output),
        "active_installation_ids": sorted(active_installation_ids),
        "suspended_installation_ids": sorted(suspended_installation_ids),
        "unavailable_installation_ids": sorted(unavailable_installation_ids),
        "unavailable_installation_errors": sorted(unavailable_installation_errors, key=lambda item: item["installation_id"]),
        "installations": output,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    app_id = os.environ.get("GATEWAY_APP_ID", "")
    private_key = os.environ.get("GATEWAY_APP_PRIVATE_KEY", "")
    usage = ApiUsageCollector("openstrategist.source_discovery", "OPENSTRATEGIST-SOURCE")
    try:
        with capture_api_usage(usage):
            try:
                app_jwt = create_app_jwt(app_id, private_key)
                inventory = discover_public_repositories(
                    GitHubAppClient(app_jwt, credential_kind="app_jwt")
                )
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            except (OSError, CollectionError) as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
    finally:
        write_usage_artifact(usage)
    print(
        "Discovered eligible public repositories (pushed within 14 days, non-fork, non-archived): "
        f"installations={inventory['installation_count']} repositories={inventory['repository_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
