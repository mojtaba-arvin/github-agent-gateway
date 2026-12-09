"""Fail-closed Gateway instance qualification and Bootstrap child handshake.

The caller supplies snapshots fetched from authenticated GitHub APIs. This module
validates those snapshots; it never guesses a repository, performs network I/O,
or treats operator assertions as live evidence.
"""
from __future__ import annotations

import hashlib
import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
VISIBILITIES = {"public", "private", "internal"}

GATEWAY_INSTANCE_UNCONFIGURED = "GATEWAY_INSTANCE_UNCONFIGURED"
GATEWAY_INSTANCE_NOT_FOUND = "GATEWAY_INSTANCE_NOT_FOUND"
GATEWAY_IDENTITY_MISMATCH = "GATEWAY_IDENTITY_MISMATCH"
GATEWAY_VISIBILITY_NOT_ALLOWED = "GATEWAY_VISIBILITY_NOT_ALLOWED"
GATEWAY_REF_NOT_VERIFIED = "GATEWAY_REF_NOT_VERIFIED"
GATEWAY_SKILL_VERSION_MISMATCH = "GATEWAY_SKILL_VERSION_MISMATCH"
GATEWAY_INSTALLATION_NOT_VERIFIED = "GATEWAY_INSTALLATION_NOT_VERIFIED"
GATEWAY_PERMISSION_INSUFFICIENT = "GATEWAY_PERMISSION_INSUFFICIENT"


def _failure(code: str, message: str, *, stage: str) -> dict[str, Any]:
    return {"qualified": False, "status": code, "stage": stage, "message": message}


def _valid_config(config: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(config, dict) or type(config.get("schema_version")) is not int or config.get("schema_version") != 1:
        return None, _failure(GATEWAY_INSTANCE_UNCONFIGURED,
            "Provide an explicit operator-selected Gateway repository, repository ID, immutable ref, visibility, and Skill version.",
            stage="operator_configuration")
    repository = config.get("gateway_repository")
    repository_id = config.get("gateway_repository_id")
    ref = config.get("gateway_ref")
    visibility = config.get("gateway_visibility")
    skill_version = config.get("gateway_skill_version")
    app_id = config.get("gateway_app_id")
    if repository is None or repository_id is None or ref is None or visibility is None or skill_version is None or app_id is None:
        return None, _failure(GATEWAY_INSTANCE_UNCONFIGURED,
            "Gateway instance configuration is incomplete; select and qualify an instance explicitly. No upstream or owner-based default is used.",
            stage="operator_configuration")
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        return None, _failure(GATEWAY_INSTANCE_UNCONFIGURED,
            "gateway_repository must be an explicit owner/repository locator.", stage="operator_configuration")
    if type(repository_id) is not int or repository_id <= 0:
        return None, _failure(GATEWAY_INSTANCE_UNCONFIGURED,
            "gateway_repository_id must be a positive numeric GitHub repository ID.", stage="operator_configuration")
    if type(app_id) is not int or app_id <= 0:
        return None, _failure(GATEWAY_INSTALLATION_NOT_VERIFIED,
            "gateway_app_id must be the positive numeric ID of the operator-owned GitHub App.", stage="operator_configuration")
    if not isinstance(ref, str) or not SHA_RE.fullmatch(ref):
        return None, _failure(GATEWAY_REF_NOT_VERIFIED,
            "gateway_ref must be a full lowercase 40-character commit SHA.", stage="operator_configuration")
    if visibility not in VISIBILITIES:
        return None, _failure(GATEWAY_VISIBILITY_NOT_ALLOWED,
            "gateway_visibility must be public, private, or internal.", stage="operator_configuration")
    if not isinstance(skill_version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?", skill_version):
        return None, _failure(GATEWAY_SKILL_VERSION_MISMATCH,
            "gateway_skill_version must be an explicit semantic version.", stage="operator_configuration")
    return config, None


def qualify_gateway_instance(config: Any, evidence: Any, *, required_permissions: dict[str, str] | None = None) -> dict[str, Any]:
    """Qualify the selected Gateway and target from live, authenticated API snapshots.

    Evidence keys: gateway_repository, gateway_commit, gateway_skill_version,
    target_repository, target_installation. Missing evidence is never interpreted
    as success. The caller must fetch the repository by immutable ID and verify
    that the installation snapshot belongs to the exact target repository.
    """
    normalized, failure = _valid_config(config)
    if failure:
        return failure
    if not isinstance(evidence, dict):
        return _failure(GATEWAY_INSTANCE_NOT_FOUND, "Live GitHub qualification evidence is unavailable.", stage="discovery")

    gateway = evidence.get("gateway_repository")
    if not isinstance(gateway, dict):
        return _failure(GATEWAY_INSTANCE_NOT_FOUND, "The configured Gateway repository could not be resolved.", stage="discovery")
    if type(gateway.get("id")) is not int or gateway.get("id") != normalized["gateway_repository_id"]:
        return _failure(GATEWAY_IDENTITY_MISMATCH, "Resolved Gateway repository ID does not match the operator-selected instance.", stage="identity")
    locator_resolution = evidence.get("gateway_locator_resolution")
    if not isinstance(locator_resolution, dict) or type(locator_resolution.get("id")) is not int or locator_resolution.get("id") != normalized["gateway_repository_id"]:
        return _failure(GATEWAY_IDENTITY_MISMATCH, "The explicit owner/name locator did not resolve or redirect to the selected repository ID.", stage="identity")
    canonical_name = gateway.get("full_name")
    if not isinstance(canonical_name, str) or not REPOSITORY_RE.fullmatch(canonical_name):
        return _failure(GATEWAY_IDENTITY_MISMATCH, "GitHub did not return a valid canonical Gateway repository name.", stage="identity")
    live_visibility = gateway.get("visibility")
    if live_visibility not in VISIBILITIES or live_visibility != normalized["gateway_visibility"]:
        return _failure(GATEWAY_VISIBILITY_NOT_ALLOWED, "Live Gateway visibility does not match the operator's expected visibility.", stage="visibility")

    commit = evidence.get("gateway_commit")
    if not isinstance(commit, dict) or commit.get("sha") != normalized["gateway_ref"]:
        return _failure(GATEWAY_REF_NOT_VERIFIED, "The configured immutable Gateway ref could not be verified against the resolved repository.", stage="source_revision")
    skill_version = evidence.get("gateway_skill_version")
    if skill_version != normalized["gateway_skill_version"]:
        return _failure(GATEWAY_SKILL_VERSION_MISMATCH, "The Skill version at the pinned Gateway ref does not match the operator's Skill lock.", stage="skill_version")

    target = evidence.get("target_repository")
    if (not isinstance(target, dict) or type(target.get("id")) is not int or target["id"] <= 0
            or not isinstance(target.get("full_name"), str) or not REPOSITORY_RE.fullmatch(target["full_name"])):
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The exact target repository identity and visibility could not be verified.", stage="target_qualification")
    target_visibility = target.get("visibility")
    if target_visibility not in VISIBILITIES:
        return _failure(GATEWAY_VISIBILITY_NOT_ALLOWED, "Target visibility is unknown; no request metadata may be submitted.", stage="target_visibility")
    if live_visibility == "public" and target_visibility != "public":
        return _failure(GATEWAY_VISIBILITY_NOT_ALLOWED, "A public Gateway may only serve positively verified public targets.", stage="target_visibility")

    installation = evidence.get("target_installation")
    if not isinstance(installation, dict) or installation.get("installed") is not True:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The Gateway App installation on the exact target repository is not verified.", stage="app_installation")
    if type(installation.get("installation_id")) is not int or installation.get("installation_id") <= 0:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The workflow did not provide a verified numeric installation ID.", stage="app_installation")
    if type(installation.get("repository_id")) is not int or installation.get("repository_id") != target["id"]:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The App installation evidence belongs to a different target repository.", stage="app_installation")

    if type(installation.get("app_id")) is not int or installation.get("app_id") != normalized["gateway_app_id"]:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The target installation belongs to a different GitHub App than the operator-selected Gateway App.", stage="app_installation")

    required = required_permissions or {}
    if not required:
        return _failure(GATEWAY_PERMISSION_INSUFFICIENT, "Declare the minimum App permissions required by this adoption before qualification.", stage="app_permissions")
    granted = installation.get("permissions")
    if not isinstance(granted, dict):
        return _failure(GATEWAY_PERMISSION_INSUFFICIENT, "The target App permission grant could not be verified.", stage="app_permissions")
    levels = {"read": 1, "write": 2, "admin": 3}
    for permission, minimum in required.items():
        actual = granted.get(permission)
        if minimum not in levels or actual not in levels or levels[actual] < levels[minimum]:
            return _failure(GATEWAY_PERMISSION_INSUFFICIENT,
                f"The Gateway App lacks the required {permission}: {minimum} grant on the exact target repository.",
                stage="app_permissions")

    return {
        "qualified": True,
        "status": "GATEWAY_INSTANCE_QUALIFIED",
        "gateway": {
            "repository_id": normalized["gateway_repository_id"],
            "repository": canonical_name,
            "visibility": live_visibility,
            "ref": normalized["gateway_ref"],
            "skill_version": skill_version,
        },
        "target": {
            "repository_id": target["id"],
            "repository": target.get("full_name"),
            "visibility": target_visibility,
        },
        "installation": {"verified": True, "installation_id": installation["installation_id"], "permissions": dict(granted)},
    }


def build_bootstrap_child_result(qualification: dict[str, Any], files: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a plan-only child result; Bootstrap owns every Git write and PR action."""
    if not isinstance(qualification, dict) or qualification.get("qualified") is not True:
        status = qualification.get("status", GATEWAY_INSTANCE_UNCONFIGURED) if isinstance(qualification, dict) else GATEWAY_INSTANCE_UNCONFIGURED
        return {"mode": "BOOTSTRAP_CHILD", "status": status, "qualified": False, "files": []}
    if not isinstance(files, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("path"), str)
        or not item["path"].startswith(".github/")
        or not isinstance(item.get("content"), str)
        or not isinstance(item.get("sha256"), str)
        or not DIGEST_RE.fullmatch(item["sha256"])
        or hashlib.sha256(item["content"].encode("utf-8")).hexdigest() != item["sha256"]
        for item in files
    ):
        raise ValueError("Bootstrap child file plan must contain .github paths, exact contents, and SHA-256 digests")
    return {
        "mode": "BOOTSTRAP_CHILD",
        "status": "PREVIEW_PLAN_READY",
        "qualified": True,
        "gateway": qualification["gateway"],
        "target": qualification["target"],
        "files": files,
        "execution": {
            "creates_issue": False,
            "creates_branch": False,
            "creates_commit": False,
            "creates_pull_request": False,
            "starts_workflow": False,
            "merges": False,
        },
    }


class DiscoveryAPIError(RuntimeError):
    def __init__(self, status: int):
        super().__init__(f"GitHub discovery API returned HTTP {status}")
        self.status = status


class _APIRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or parsed.netloc != "api.github.com":
            raise ValueError("GitHub discovery attempted to redirect outside api.github.com")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _api_get(path: str, token: str | None) -> tuple[Any, dict[str, str]]:
    if not path.startswith("/") or path.startswith("//") or ".." in path.split("/"):
        raise ValueError("unsafe GitHub discovery API path")
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "github-agent-gateway-instance-discovery",
    }
    if token:
        if not isinstance(token, str) or "\\n" in token or "\\r" in token:
            raise ValueError("invalid GitHub discovery token")
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request("https://api.github.com" + path, headers=headers, method="GET")
    try:
        with urllib.request.build_opener(_APIRedirectHandler()).open(request, timeout=15) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise ValueError("GitHub discovery response exceeds 1 MB")
            payload = json.loads(raw.decode("utf-8"))
            return payload, {key.lower(): value for key, value in response.headers.items()}
    except urllib.error.HTTPError as exc:
        raise DiscoveryAPIError(exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("GitHub discovery transport failed") from exc


def _repo_path(repository: str) -> str:
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        raise ValueError("repository must use owner/repository form")
    owner, name = repository.split("/", 1)
    return "/repos/" + urllib.parse.quote(owner, safe="") + "/" + urllib.parse.quote(name, safe="")


def _read_text_file(repository_path: str, path: str, ref: str, token: str | None) -> str:
    encoded_path = "/".join(urllib.parse.quote(part, safe="") for part in path.split("/"))
    query = urllib.parse.urlencode({"ref": ref})
    payload, _ = _api_get(f"{repository_path}/contents/{encoded_path}?{query}", token)
    if not isinstance(payload, dict) or payload.get("encoding") != "base64" or not isinstance(payload.get("content"), str):
        raise ValueError("Gateway source file content is unavailable")
    try:
        return base64.b64decode(payload["content"], validate=False).decode("utf-8").strip()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Gateway source file content is invalid") from exc


def discover_gateway_instance(
    config: Any,
    target_repository: str,
    *,
    gateway_token: str | None,
    target_app_token: str | None,
    target_app_slug: str | None,
    target_installation_id: int | str | None,
    required_permissions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Fetch live GitHub evidence, then apply the pure qualification contract.

    gateway_token may be omitted only when the selected Gateway is publicly
    readable. target_app_token must be a short-lived installation token scoped
    to the exact target. The workflow supplies its app-slug and installation-id
    outputs; the App slug is resolved to numeric App ID via GET /apps/{slug}, and
    GET /installation/repositories verifies the exact target repository scope.
    Successful token creation proves only the explicitly requested permission subset.
    This function performs GETs only and never submits an Inbox Issue.
    """
    normalized, failure = _valid_config(config)
    if failure:
        return failure
    if not isinstance(target_app_token, str) or not target_app_token:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED,
            "A short-lived Gateway App installation token for the exact target is required for qualification.",
            stage="app_installation")
    if not isinstance(target_app_slug, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", target_app_slug):
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED,
            "The GitHub App slug output from token creation is missing or invalid.", stage="app_installation")
    if isinstance(target_installation_id, str) and re.fullmatch(r"[1-9][0-9]{0,18}", target_installation_id):
        target_installation_id = int(target_installation_id)
    if type(target_installation_id) is not int or target_installation_id <= 0:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED,
            "The GitHub App installation-id output from token creation is missing or invalid.", stage="app_installation")
    if not isinstance(required_permissions, dict) or not required_permissions:
        return _failure(GATEWAY_PERMISSION_INSUFFICIENT,
            "The exact permission subset used to create the installation token is unavailable.", stage="app_permissions")

    try:
        # Stable repository-ID lookup is authoritative; owner/name is not used
        # as a fallback if the selected ID cannot be resolved.
        gateway, _ = _api_get(f"/repositories/{normalized['gateway_repository_id']}", gateway_token)
    except DiscoveryAPIError as exc:
        code = GATEWAY_INSTANCE_NOT_FOUND if exc.status == 404 else GATEWAY_IDENTITY_MISMATCH
        return _failure(code, "The selected Gateway repository ID could not be resolved.", stage="discovery")
    except (RuntimeError, ValueError):
        return _failure(GATEWAY_INSTANCE_NOT_FOUND, "The selected Gateway repository could not be verified.", stage="discovery")

    if not isinstance(gateway, dict) or type(gateway.get("id")) is not int or gateway.get("id") != normalized["gateway_repository_id"]:
        return _failure(GATEWAY_IDENTITY_MISMATCH, "GitHub resolved a different repository identity.", stage="identity")
    canonical = gateway.get("full_name")
    if not isinstance(canonical, str) or not REPOSITORY_RE.fullmatch(canonical):
        return _failure(GATEWAY_IDENTITY_MISMATCH, "GitHub did not return a canonical Gateway repository name.", stage="identity")
    if gateway.get("visibility") != normalized["gateway_visibility"]:
        return _failure(GATEWAY_VISIBILITY_NOT_ALLOWED, "Live Gateway visibility differs from the operator's expected visibility.", stage="visibility")

    try:
        locator_resolution, _ = _api_get(_repo_path(normalized["gateway_repository"]), gateway_token)
    except (DiscoveryAPIError, RuntimeError, ValueError):
        return _failure(GATEWAY_IDENTITY_MISMATCH, "The explicit owner/name locator could not be resolved to the selected repository ID.", stage="identity")
    if not isinstance(locator_resolution, dict) or type(locator_resolution.get("id")) is not int or locator_resolution.get("id") != normalized["gateway_repository_id"]:
        return _failure(GATEWAY_IDENTITY_MISMATCH, "The explicit owner/name locator does not resolve to the selected repository ID.", stage="identity")

    try:
        repo_path = _repo_path(canonical)
        commit, _ = _api_get(repo_path + "/commits/" + normalized["gateway_ref"], gateway_token)
        version = _read_text_file(repo_path, "VERSION", normalized["gateway_ref"], gateway_token)
        # Ensure the canonical Skill file exists at the same immutable source ref.
        _read_text_file(repo_path, "skills/github-agent-gateway/SKILL.md", normalized["gateway_ref"], gateway_token)
    except DiscoveryAPIError:
        return _failure(GATEWAY_REF_NOT_VERIFIED, "The pinned Gateway commit or canonical Skill source could not be read.", stage="source_revision")
    except (RuntimeError, ValueError):
        return _failure(GATEWAY_REF_NOT_VERIFIED, "The pinned Gateway source revision could not be verified.", stage="source_revision")

    try:
        app, _ = _api_get("/apps/" + urllib.parse.quote(target_app_slug, safe=""), gateway_token)
    except (DiscoveryAPIError, RuntimeError, ValueError):
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The GitHub App identity returned by token creation could not be resolved.", stage="app_installation")
    if (not isinstance(app, dict) or type(app.get("id")) is not int
            or app.get("id") != normalized["gateway_app_id"]
            or not isinstance(app.get("slug"), str)
            or app.get("slug").casefold() != target_app_slug.casefold()):
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The App slug returned by token creation does not resolve to the configured numeric App ID and slug.", stage="app_installation")

    try:
        target_path = _repo_path(target_repository)
        target, _ = _api_get(target_path, target_app_token)
        repositories, _ = _api_get("/installation/repositories?per_page=100", target_app_token)
    except DiscoveryAPIError as exc:
        code = GATEWAY_PERMISSION_INSUFFICIENT if exc.status == 403 else GATEWAY_INSTALLATION_NOT_VERIFIED
        return _failure(code, "The exact target repository or its App installation scope could not be verified.", stage="app_installation")
    except (RuntimeError, ValueError):
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The target App installation evidence could not be read.", stage="app_installation")

    installed_repositories = repositories.get("repositories") if isinstance(repositories, dict) else None
    target_id = target.get("id") if isinstance(target, dict) else None
    included = isinstance(installed_repositories, list) and any(
        isinstance(item, dict) and type(item.get("id")) is int and item.get("id") == target_id
        for item in installed_repositories
    )
    if not included or not isinstance(installation, dict):
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The App installation token is not scoped to the exact target repository.", stage="app_installation")

    evidence = {
        "gateway_repository": gateway,
        "gateway_locator_resolution": locator_resolution,
        "gateway_commit": commit,
        "gateway_skill_version": version,
        "target_repository": target,
        "target_installation": {
            "installed": True,
            "installation_id": target_installation_id,
            "app_id": app.get("id"),
            "repository_id": target_id,
            # The token was successfully created with this exact requested subset.
            # Do not claim permissions that were not requested for this operation.
            "permissions": dict(required_permissions),
        },
    }
    return qualify_gateway_instance(config, evidence, required_permissions=required_permissions)
