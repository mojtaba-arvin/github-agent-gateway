#!/usr/bin/env python3
"""Read-only discovery of Bootstrap consumers enrolled in this Gateway App installation.

Only repositories returned by /installation/repositories are considered. All
visibility classes granted to the App are inspected; the manifest, not repository
name or visibility, is the enrollment signal. Archived and disabled repositories
are inventoried but not eligible for mutation.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API = "https://api.github.com"
MAX_PAGES = 10
MAX_REPOSITORIES = 1000
MAX_MANIFEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 8_000_000
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
GATEWAY_REPOSITORY = "mojtaba-arvin/github-agent-gateway"
DEFAULT_UPDATE_POLICY = {
    "contract_version": 1,
    "enabled": True,
    "auto_merge": "when_required_checks_pass",
    "update_channels": ["compatible", "registered_migration"],
    "require_required_checks": True,
    "require_exact_preview_apply_binding": True,
}
LEGACY_DEFAULT_UPDATE_POLICY = {
    **DEFAULT_UPDATE_POLICY,
    "auto_merge": "never",
}


def update_policy(
    manifest: dict[str, Any],
    *,
    default: dict[str, Any] = DEFAULT_UPDATE_POLICY,
) -> dict[str, Any] | None:
    """Return a validated destination policy; defaults are version-specific and fail closed."""
    value = manifest.get("update_policy", default)
    if not isinstance(value, dict) or set(value) != set(DEFAULT_UPDATE_POLICY):
        return None
    if (value.get("contract_version") != 1
            or type(value.get("enabled")) is not bool
            or value.get("auto_merge") not in {"when_required_checks_pass", "never"}
            or not isinstance(value.get("update_channels"), list)
            or not value["update_channels"]
            or any(item not in {"compatible", "registered_migration"} for item in value["update_channels"])
            or len(value["update_channels"]) != len(set(value["update_channels"]))
            or value.get("require_required_checks") is not True
            or value.get("require_exact_preview_apply_binding") is not True):
        return None
    return dict(value)


class DiscoveryError(RuntimeError):
    """Fail-closed inventory or manifest discovery error."""


class GitHub:
    def __init__(self, token: str, opener: Any = urllib.request.urlopen):
        if not token or "\n" in token or "\r" in token:
            raise DiscoveryError("installation read token is unavailable")
        self.token = token
        self.opener = opener

    def get(self, path: str) -> tuple[dict[str, Any], dict[str, str]]:
        if not path.startswith("/") or path.startswith("//"):
            raise DiscoveryError("GitHub API path is invalid")
        request = urllib.request.Request(
            API + path,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "gateway-bootstrap-consumer-discovery",
            },
            method="GET",
        )
        try:
            with self.opener(request, timeout=25) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise DiscoveryError("GitHub API response exceeds the bounded read limit")
                value = json.loads(raw.decode("utf-8"))
                if not isinstance(value, dict):
                    raise DiscoveryError("GitHub API returned an unexpected response shape")
                return value, {k.lower(): v for k, v in response.headers.items()}
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise
            raise DiscoveryError(f"GitHub API read failed with HTTP {error.code}") from error
        except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError) as error:
            raise DiscoveryError("GitHub API read failed") from error

    def installation_repositories(self) -> list[dict[str, Any]]:
        path = "/installation/repositories?per_page=100&page=1"
        records: list[dict[str, Any]] = []
        seen: set[int] = set()
        expected_total: int | None = None
        for page_number in range(1, MAX_PAGES + 1):
            payload, headers = self.get(path)
            items = payload.get("repositories")
            total = payload.get("total_count")
            if not isinstance(items, list) or type(total) is not int or not 0 <= total <= MAX_REPOSITORIES:
                raise DiscoveryError("installation inventory has an invalid shape or exceeds the safety limit")
            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                raise DiscoveryError("installation inventory changed during pagination")
            for item in items:
                if not isinstance(item, dict):
                    raise DiscoveryError("installation inventory contains a malformed repository")
                repository_id = item.get("id")
                if type(repository_id) is not int or repository_id <= 0 or repository_id in seen:
                    raise DiscoveryError("installation inventory contains a duplicate or invalid repository ID")
                seen.add(repository_id)
                records.append(item)
            link = headers.get("link", "")
            next_match = re.search(r'<([^>]+)>;\s*rel="next"', link)
            if not next_match:
                if len(records) != expected_total:
                    raise DiscoveryError("installation inventory pagination ended before total_count")
                return records
            next_url = urllib.parse.urlparse(next_match.group(1))
            if next_url.scheme != "https" or next_url.netloc != "api.github.com" or next_url.path != "/installation/repositories":
                raise DiscoveryError("installation inventory returned an unexpected pagination URL")
            query = urllib.parse.parse_qs(next_url.query, strict_parsing=True)
            if query != {"per_page": ["100"], "page": [str(page_number + 1)]}:
                raise DiscoveryError("installation inventory returned an unexpected pagination cursor")
            path = next_url.path + "?" + next_url.query
        raise DiscoveryError("installation inventory pagination exceeded the safety limit")

    def manifest(self, repository: str, default_branch: str) -> dict[str, Any] | None:
        owner, name = repository.split("/", 1)
        ref = urllib.parse.quote(default_branch, safe="")
        path = f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}/contents/bootstrap-manifest.json?ref={ref}"
        try:
            payload, _ = self.get(path)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise
        if payload.get("encoding") != "base64" or not isinstance(payload.get("content"), str):
            raise DiscoveryError("Bootstrap manifest content response is malformed")
        try:
            raw = base64.b64decode("".join(payload["content"].split()), validate=True)
            if len(raw) > MAX_MANIFEST_BYTES:
                raise DiscoveryError("Bootstrap manifest exceeds the size limit")
            manifest = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError, json.JSONDecodeError) as error:
            raise DiscoveryError("Bootstrap manifest is not valid UTF-8 JSON") from error
        if not isinstance(manifest, dict):
            raise DiscoveryError("Bootstrap manifest must be a JSON object")
        return manifest


def _valid_repository_record(item: dict[str, Any]) -> tuple[str, str, str] | None:
    visibility = item.get("visibility")
    private = item.get("private")
    if visibility not in {"public", "private", "internal"} or type(private) is not bool:
        raise DiscoveryError("installation repository visibility metadata is malformed")
    if (visibility == "public") == private:
        raise DiscoveryError("installation repository visibility/private flags conflict")
    full_name = item.get("full_name")
    default_branch = item.get("default_branch")
    if (not isinstance(full_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", full_name)
            or not isinstance(default_branch, str) or not default_branch or len(default_branch) > 255):
        raise DiscoveryError("installation repository metadata is malformed")
    return full_name, default_branch, visibility


def classify_manifest(
    manifest: dict[str, Any],
    *,
    repository: str,
    default_branch: str,
    gateway_repository: str,
    gateway_repository_id: int,
    app_id: int,
    repository_id: int,
) -> dict[str, Any] | None:
    """Return a sanitized enrollment record, or None for a non-enrolled repository."""
    schema_version = manifest.get("schema_version")
    if type(schema_version) is not int or schema_version not in {1, 2} or manifest.get("repository") != repository:
        return None
    owner, repository_name = repository.split("/", 1)
    declared_branch = manifest.get("default_branch")
    if declared_branch is not None and declared_branch != default_branch:
        return None
    if schema_version == 1:
        policy = update_policy(manifest, default=LEGACY_DEFAULT_UPDATE_POLICY)
        if policy is None:
            return None
        return {
            "repository": repository,
            "owner": owner,
            "repository_name": repository_name,
            "default_branch": default_branch,
            "manifest_schema_version": 1,
            "repository_id": repository_id,
            "bootstrap_version": None,
            "bootstrap_commit": None,
            "update_policy": policy,
            "migration_required": True,
        }
    gateway = manifest.get("gateway")
    if schema_version == 2:
        required = {
            "profile", "creation", "bootstrap", "gateway", "identity",
            "desired_state", "observed_state", "applied_state", "migration_state",
            "verification", "template_provenance", "template_distribution",
        }
        if not required.issubset(manifest):
            return None
        if (not isinstance(manifest.get("profile"), str) or not manifest["profile"]
                or any(not isinstance(manifest.get(key), dict) for key in required - {"profile"})):
            return None
        if not isinstance(gateway, dict):
            return None
        if (gateway.get("repository") != gateway_repository
                or type(gateway.get("repository_id")) is not int
                or gateway.get("repository_id") != gateway_repository_id
                or type(gateway.get("app_id")) is not int
                or gateway.get("app_id") != app_id
                or gateway.get("visibility") != "public"):
            return None
    desired = manifest.get("desired_state")
    components = desired.get("components") if isinstance(desired, dict) else None
    bootstrap = components.get("github-repository-bootstrap") if isinstance(components, dict) else None
    gateway_component = components.get("github-agent-gateway") if isinstance(components, dict) else None
    if not isinstance(bootstrap, dict):
        return None
    version = bootstrap.get("version")
    commit = bootstrap.get("commit")
    if (not isinstance(version, str) or not VERSION_RE.fullmatch(version)
            or bootstrap.get("channel") != "stable"
            or bootstrap.get("repository") != "mojtaba-arvin/github-repository-bootstrap"
            or not isinstance(bootstrap.get("contracts"), dict)):
        return None
    if not isinstance(commit, str) or not SHA_RE.fullmatch(commit):
        return None
    if schema_version == 2:
        gateway_commit = gateway.get("commit")
        gateway_version = gateway.get("skill_version")
        if (not isinstance(gateway_component, dict)
                or gateway_component.get("repository") != gateway_repository
                or gateway_component.get("channel") != "stable"
                or not isinstance(gateway_component.get("commit"), str)
                or not SHA_RE.fullmatch(gateway_component["commit"])
                or not isinstance(gateway_component.get("version"), str)
                or not VERSION_RE.fullmatch(gateway_component["version"])
                or not isinstance(gateway_component.get("contracts"), dict)
                or gateway_commit != gateway_component["commit"]
                or gateway_version != gateway_component["version"]):
            return None
    policy = update_policy(manifest)
    if policy is None:
        return None
    return {
        "repository": repository,
        "owner": owner,
        "repository_name": repository_name,
        "repository_id": repository_id,
        "default_branch": default_branch,
        "manifest_schema_version": schema_version,
        "bootstrap_version": version,
        "bootstrap_commit": commit,
        "update_policy": policy,
        "migration_required": schema_version == 1,
    }


def discover(gh: GitHub, *, gateway_repository: str, gateway_repository_id: int, app_id: int) -> dict[str, Any]:
    inventory = gh.installation_repositories()
    enrolled: list[dict[str, Any]] = []
    legacy: list[dict[str, Any]] = []
    inspected_public = 0
    for item in inventory:
        candidate = _valid_repository_record(item)
        if candidate is None:
            continue
        repository, default_branch, visibility = candidate
        if item.get("archived") is True or item.get("disabled") is True:
            continue
        inspected_public += 1
        manifest = gh.manifest(repository, default_branch)
        if manifest is None:
            continue
        record = classify_manifest(
            manifest,
            repository=repository,
            default_branch=default_branch,
            gateway_repository=gateway_repository,
            gateway_repository_id=gateway_repository_id,
            app_id=app_id,
            repository_id=item["id"],
        )
        if record is None:
            continue
        record["visibility"] = visibility
        (legacy if record["migration_required"] else enrolled).append(record)
    enrolled.sort(key=lambda item: item["repository"].casefold())
    legacy.sort(key=lambda item: item["repository"].casefold())
    return {
        "schema_version": 1,
        "gateway_repository": gateway_repository,
        "gateway_repository_id": gateway_repository_id,
        "app_id": app_id,
        "inventory_complete": True,
        "pagination_exhausted": True,
        "inspected_active_repository_count": inspected_public,
        "enrolled": enrolled,
        "legacy_migration_candidates": legacy,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gateway-repository", default=os.environ.get("GITHUB_REPOSITORY", GATEWAY_REPOSITORY))
    parser.add_argument("--gateway-app-id", default=os.environ.get("GATEWAY_APP_ID", ""))
    parser.add_argument("--gateway-token", default=os.environ.get("GATEWAY_INSTALLATION_TOKEN", ""))
    args = parser.parse_args()
    try:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.gateway_repository):
            raise DiscoveryError("Gateway repository identity is invalid")
        if not str(args.gateway_app_id).isdigit() or int(args.gateway_app_id) <= 0:
            raise DiscoveryError("Gateway App ID is unavailable")
        gh = GitHub(args.gateway_token)
        gateway, _ = gh.get(f"/repos/{urllib.parse.quote(args.gateway_repository, safe='/')}")
        gateway_id = gateway.get("id")
        if type(gateway_id) is not int or gateway_id <= 0 or gateway.get("visibility") != "public":
            raise DiscoveryError("configured Gateway repository identity or visibility is invalid")
        result = discover(
            gh,
            gateway_repository=args.gateway_repository,
            gateway_repository_id=gateway_id,
            app_id=int(args.gateway_app_id),
        )
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            # Repository IDs are the only inventory data passed between public
            # workflow jobs. Names and manifests for private/internal consumers
            # remain in-process and are never emitted into Actions matrices.
            matrix = [{"repository_id": item["repository_id"]} for item in result["enrolled"]] or [{"skip": True}]
            legacy_matrix = [{"repository_id": item["repository_id"]} for item in result["legacy_migration_candidates"]]
            matrix_json = json.dumps(matrix, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            legacy_json = json.dumps(legacy_matrix, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            if len(matrix_json.encode("utf-8")) > 800_000:
                raise DiscoveryError("consumer ID matrix exceeds the bounded workflow-output limit")
            with open(output, "a", encoding="utf-8") as handle:
                handle.write("consumer_matrix=" + matrix_json + "\n")
                handle.write("legacy_matrix=" + legacy_json + "\n")
                handle.write("eligible_count=" + str(len(result["enrolled"])) + "\n")
                handle.write("legacy_count=" + str(len(result["legacy_migration_candidates"])) + "\n")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write("## Bootstrap consumer inventory\n\n")
                handle.write("- Complete App installation inventory pagination verified.\n")
                handle.write(f"- Active installation repositories inspected across all granted visibility classes: {result['inspected_active_repository_count']}\n")
                handle.write(f"- Valid enrolled consumers: {len(result['enrolled'])}\n")
                handle.write(f"- Legacy migration candidates: {len(result['legacy_migration_candidates'])}\n")
                handle.write("- Enrollment is based only on a valid Bootstrap manifest within the App installation scope.\n")
        print(json.dumps({
            "inventory_complete": result["inventory_complete"],
            "eligible_count": len(result["enrolled"]),
            "legacy_migration_candidate_count": len(result["legacy_migration_candidates"]),
        }, sort_keys=True))
        return 0
    except (DiscoveryError, OSError, ValueError, TypeError) as error:
        print(f"Bootstrap consumer discovery failed closed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
