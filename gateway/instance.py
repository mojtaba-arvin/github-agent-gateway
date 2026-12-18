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
import time
from typing import Any

from .api_usage import record_api_request

REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
VISIBILITIES = {"public", "private", "internal"}
CHILD_CONTRACT_VERSION = 1
CHILD_FILE_PATHS = frozenset({
    ".github/agent-gateway.json",
    ".github/agent-gateway-skill.json",
    ".github/agent-capabilities.md",
})
ATTESTATION_PREDICATE = "https://github.com/mojtaba-arvin/github-agent-gateway/attestations/gateway-instance-qualification/v1"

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


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_qualification_attestation(attestation: Any) -> bool:
    """Verify the canonical SHA-256 envelope; authenticity comes from the pinned GitHub run/source."""
    if not isinstance(attestation, dict) or set(attestation) != {
        "schema_version", "predicate_type", "gateway", "source", "target", "installation", "digest"
    }:
        return False
    if attestation.get("schema_version") != 1 or attestation.get("predicate_type") != ATTESTATION_PREDICATE:
        return False
    gateway = attestation.get("gateway")
    source = attestation.get("source")
    target = attestation.get("target")
    installation = attestation.get("installation")
    if not all(isinstance(item, dict) for item in (gateway, source, target, installation)):
        return False
    if source.get("commit") != gateway.get("ref"):
        return False
    for entry, expected_path in (
        (source.get("skill"), "skills/github-agent-gateway/SKILL.md"),
        (source.get("capability_catalog"), "docs/reference/gateway/github-app-capabilities.json"),
        (source.get("routing_document"), ".github/agent-capabilities.md"),
    ):
        if not isinstance(entry, dict) or entry.get("path") != expected_path or not isinstance(entry.get("sha256"), str) or not DIGEST_RE.fullmatch(entry["sha256"]):
            return False
    digest = attestation.get("digest")
    if not isinstance(digest, dict) or set(digest) != {"algorithm", "value"} or digest.get("algorithm") != "sha256":
        return False
    value = digest.get("value")
    if not isinstance(value, str) or not DIGEST_RE.fullmatch(value):
        return False
    payload = {key: item for key, item in attestation.items() if key != "digest"}
    return _canonical_sha256(payload) == value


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
    if type(installation.get("repository_id")) is not int or installation.get("repository_id") != target["id"]:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The App installation evidence belongs to a different target repository.", stage="app_installation")

    if type(installation.get("app_id")) is not int or installation.get("app_id") != normalized["gateway_app_id"]:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The target installation belongs to a different GitHub App than the operator-selected Gateway App.", stage="app_installation")
    installation_id = installation.get("installation_id")
    if type(installation_id) is not int or installation_id <= 0:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The exact App installation ID was not verified.", stage="app_installation")

    source_evidence = evidence.get("source_evidence")
    if not isinstance(source_evidence, dict):
        return _failure(GATEWAY_REF_NOT_VERIFIED, "The pinned Skill and Capability Catalog digests are unavailable.", stage="source_digest")
    skill_digest = source_evidence.get("skill_sha256")
    catalog_digest = source_evidence.get("capability_catalog_sha256")
    routing_digest = source_evidence.get("routing_document_sha256")
    if (not isinstance(skill_digest, str) or not DIGEST_RE.fullmatch(skill_digest)
            or not isinstance(catalog_digest, str) or not DIGEST_RE.fullmatch(catalog_digest)
            or not isinstance(routing_digest, str) or not DIGEST_RE.fullmatch(routing_digest)):
        return _failure(GATEWAY_REF_NOT_VERIFIED, "The pinned Skill or Capability Catalog digest is malformed.", stage="source_digest")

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

    gateway_result = {
        "repository_id": normalized["gateway_repository_id"],
        "repository": canonical_name,
        "visibility": live_visibility,
        "ref": normalized["gateway_ref"],
        "skill_version": skill_version,
    }
    source_result = {
        "commit": normalized["gateway_ref"],
        "skill": {
            "path": "skills/github-agent-gateway/SKILL.md",
            "sha256": skill_digest,
        },
        "capability_catalog": {
            "path": "docs/reference/gateway/github-app-capabilities.json",
            "sha256": catalog_digest,
        },
        "routing_document": {
            "path": ".github/agent-capabilities.md",
            "sha256": routing_digest,
        },
    }
    target_result = {
        "repository_id": target["id"],
        "repository": target.get("full_name"),
        "visibility": target_visibility,
    }
    installation_result = {
        "verified": True,
        "app_id": normalized["gateway_app_id"],
        "installation_id": installation_id,
        "permissions": dict(granted),
    }
    attestation_payload = {
        "schema_version": 1,
        "predicate_type": ATTESTATION_PREDICATE,
        "gateway": gateway_result,
        "source": source_result,
        "target": target_result,
        "installation": installation_result,
    }
    attestation = {
        **attestation_payload,
        "digest": {"algorithm": "sha256", "value": _canonical_sha256(attestation_payload)},
    }
    return {
        "qualified": True,
        "status": "GATEWAY_INSTANCE_QUALIFIED",
        "gateway": gateway_result,
        "source": source_result,
        "target": target_result,
        "installation": installation_result,
        "attestation": attestation,
    }


def _child_failure(code: str, stage: str, message: str) -> dict[str, Any]:
    return {
        "contract": {"name": "BOOTSTRAP_CHILD", "version": CHILD_CONTRACT_VERSION},
        "status": code,
        "qualified": False,
        "files": [],
        "error": {"code": code, "stage": stage, "message": message},
    }


def build_bootstrap_child_result(qualification: dict[str, Any], files: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a versioned, digest-addressed child plan; Bootstrap owns the combined transaction."""
    if not isinstance(qualification, dict) or qualification.get("qualified") is not True:
        status = qualification.get("status", GATEWAY_INSTANCE_UNCONFIGURED) if isinstance(qualification, dict) else GATEWAY_INSTANCE_UNCONFIGURED
        stage = qualification.get("stage", "qualification") if isinstance(qualification, dict) else "qualification"
        message = qualification.get("message", "Gateway instance qualification did not succeed.") if isinstance(qualification, dict) else "Gateway instance qualification evidence is unavailable."
        return _child_failure(str(status), str(stage), str(message))

    attestation = qualification.get("attestation")
    if not verify_qualification_attestation(attestation):
        return _child_failure("BOOTSTRAP_CHILD_ATTESTATION_INVALID", "attestation", "A valid Gateway qualification attestation is required.")
    if any(attestation.get(key) != qualification.get(key) for key in ("gateway", "source", "target", "installation")):
        return _child_failure("BOOTSTRAP_CHILD_ATTESTATION_INVALID", "attestation", "The qualification result does not match its attested Gateway, source, target, and installation.")

    if not isinstance(files, list):
        return _child_failure("BOOTSTRAP_CHILD_FILES_INVALID", "child_files", "Bootstrap child files must be a JSON array.")
    normalized_files = []
    seen_paths = set()
    for item in files:
        if not isinstance(item, dict):
            return _child_failure("BOOTSTRAP_CHILD_FILES_INVALID", "child_files", "Every child file entry must be an object.")
        path, content, digest = item.get("path"), item.get("content"), item.get("sha256")
        mode = item.get("mode", "100644")
        if not isinstance(path, str) or path not in CHILD_FILE_PATHS or path in seen_paths:
            return _child_failure("BOOTSTRAP_CHILD_FILES_INVALID", "child_files", "A child file path is unexpected, malformed, or duplicated.")
        if not isinstance(content, str) or not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
            return _child_failure("BOOTSTRAP_CHILD_FILES_INVALID", "child_files", "Every child file requires exact UTF-8 content and a SHA-256 digest.")
        if hashlib.sha256(content.encode("utf-8")).hexdigest() != digest:
            return _child_failure("BOOTSTRAP_CHILD_FILES_INVALID", "child_files", "A child file content digest does not match its exact contents.")
        if mode != "100644":
            return _child_failure("BOOTSTRAP_CHILD_FILES_INVALID", "child_files", "Gateway child files must use regular non-executable mode 100644.")
        seen_paths.add(path)
        normalized_files.append({"path": path, "mode": mode, "content": content, "sha256": digest})

    if seen_paths != CHILD_FILE_PATHS:
        missing = sorted(CHILD_FILE_PATHS - seen_paths)
        return _child_failure("BOOTSTRAP_CHILD_FILES_INVALID", "child_files", "The Gateway child file plan is incomplete: " + ", ".join(missing))

    normalized_files.sort(key=lambda item: item["path"])
    file_manifest = [{"path": item["path"], "mode": item["mode"], "sha256": item["sha256"]} for item in normalized_files]
    return {
        "contract": {"name": "BOOTSTRAP_CHILD", "version": CHILD_CONTRACT_VERSION},
        "status": "PREVIEW_PLAN_READY",
        "qualified": True,
        "gateway": qualification["gateway"],
        "source": qualification["source"],
        "target": qualification["target"],
        "installation": qualification["installation"],
        "attestation": attestation,
        "files": normalized_files,
        "files_digest": {"algorithm": "sha256", "value": _canonical_sha256(file_manifest)},
        "execution": {
            "creates_issue": False,
            "creates_branch": False,
            "creates_commit": False,
            "creates_pull_request": False,
            "starts_workflow": False,
            "merges": False,
        },
    }


def build_bootstrap_adoption_child_result(
    qualification: dict[str, Any],
    child_plan: dict[str, Any],
    source_files: list[dict[str, Any]],
    *,
    gateway_source: dict[str, Any],
    target: dict[str, Any],
    required_permissions: dict[str, str],
) -> dict[str, Any]:
    """Adapt the verified Gateway BOOTSTRAP_CHILD v1 plan to Bootstrap's pinned adoption input."""
    if not isinstance(qualification, dict) or qualification.get("qualified") is not True:
        raise ValueError("Bootstrap Adoption requires successful Gateway instance qualification")
    if required_permissions != {"contents": "read"}:
        raise ValueError("Bootstrap Adoption child qualification must request exactly contents:read")
    if (not isinstance(child_plan, dict)
            or child_plan.get("contract") != {"name": "BOOTSTRAP_CHILD", "version": CHILD_CONTRACT_VERSION}
            or child_plan.get("status") != "PREVIEW_PLAN_READY"
            or child_plan.get("qualified") is not True):
        raise ValueError("Gateway BOOTSTRAP_CHILD v1 plan is not READY")
    attestation = qualification.get("attestation")
    if (not verify_qualification_attestation(attestation)
            or any(attestation.get(key) != qualification.get(key) for key in ("gateway", "source", "target", "installation"))
            or child_plan.get("attestation") != attestation):
        raise ValueError("Gateway BOOTSTRAP_CHILD v1 attestation does not match the live qualification")
    if any(child_plan.get(key) != qualification.get(key) for key in ("gateway", "source", "target", "installation")):
        raise ValueError("Gateway BOOTSTRAP_CHILD v1 identity differs from live qualification")
    expected_execution = {
        "creates_issue": False, "creates_branch": False, "creates_commit": False,
        "creates_pull_request": False, "starts_workflow": False, "merges": False,
    }
    if child_plan.get("execution") != expected_execution:
        raise ValueError("Gateway BOOTSTRAP_CHILD must remain strictly read-only")

    expected = {
        ".github/agent-gateway.json": "templates/target-agent-gateway.json",
        ".github/agent-gateway-skill.json": "templates/target-agent-skill.json",
        ".github/agent-capabilities.md": "templates/agent-capabilities.md",
    }
    planned_files = child_plan.get("files")
    if not isinstance(planned_files, list) or len(planned_files) != len(expected):
        raise ValueError("Gateway BOOTSTRAP_CHILD must contain exactly the three manifest files")
    file_manifest = [
        {"path": item.get("path"), "mode": item.get("mode"), "sha256": item.get("sha256")}
        for item in planned_files if isinstance(item, dict)
    ]
    if len(file_manifest) != len(planned_files) or file_manifest != sorted(file_manifest, key=lambda item: item["path"]):
        raise ValueError("Gateway BOOTSTRAP_CHILD file manifest is malformed or unsorted")
    digest = child_plan.get("files_digest")
    if digest != {"algorithm": "sha256", "value": _canonical_sha256(file_manifest)}:
        raise ValueError("Gateway BOOTSTRAP_CHILD aggregate file digest is invalid")

    metadata_by_path: dict[str, dict[str, Any]] = {}
    for item in (source_files if isinstance(source_files, list) else []):
        if not isinstance(item, dict) or item.get("path") not in expected or item["path"] in metadata_by_path:
            raise ValueError("Gateway child source metadata contains an unexpected or duplicate path")
        metadata_by_path[item["path"]] = item
    if set(metadata_by_path) != set(expected):
        raise ValueError("Gateway child source metadata is incomplete")

    encoded_files = []
    for item in planned_files:
        path = item["path"]
        metadata = metadata_by_path[path]
        content = item.get("content")
        raw_content = metadata.get("content")
        if (metadata.get("source_path") != expected[path]
                or metadata.get("owner") != "externally-managed"
                or metadata.get("mode") != item.get("mode")
                or not isinstance(raw_content, bytes)
                or not isinstance(content, str)
                or raw_content.decode("utf-8") != content
                or hashlib.sha256(raw_content).hexdigest() != item.get("sha256")
                or metadata.get("sha256") != item.get("sha256")):
            raise ValueError("Gateway child source metadata does not match the verified BOOTSTRAP_CHILD plan")
        encoded_files.append({
            "path": path,
            "source_path": metadata["source_path"],
            "owner": metadata["owner"],
            "mode": item["mode"],
            "sha256": item["sha256"],
            "content_base64": base64.b64encode(raw_content).decode("ascii"),
        })

    gateway = qualification.get("gateway")
    qualified_target = qualification.get("target")
    installation = qualification.get("installation")
    if not isinstance(gateway_source, dict) or not isinstance(gateway, dict):
        raise ValueError("Pinned Gateway source identity is unavailable")
    expected_gateway = {
        "repository_id": gateway_source.get("repository_id"),
        "repository": gateway_source.get("repository"),
        "visibility": gateway_source.get("visibility"),
        "ref": gateway_source.get("commit"),
        "skill_version": gateway_source.get("version"),
    }
    if gateway != expected_gateway:
        raise ValueError("GH-022 qualification differs from the Gateway identity pinned by Bootstrap")
    if not isinstance(qualified_target, dict) or not isinstance(installation, dict) or not isinstance(target, dict):
        raise ValueError("GH-022 target or installation evidence is incomplete")
    if (qualified_target.get("repository") != target.get("repository")
            or qualified_target.get("repository_id") != target.get("repository_id")
            or qualified_target.get("visibility") != target.get("visibility")
            or installation.get("app_id") != gateway_source.get("app_id")
            or installation.get("verified") is not True
            or type(installation.get("installation_id")) is not int
            or installation.get("installation_id") <= 0):
        raise ValueError("GH-022 qualification does not prove the exact target and App installation")
    if (not isinstance(target.get("default_branch"), str) or not target["default_branch"]
            or not isinstance(target.get("destination_base_sha"), str)
            or not SHA_RE.fullmatch(target["destination_base_sha"])):
        raise ValueError("Bootstrap child target must include its exact default branch and destination SHA")

    source = {
        "repository": gateway_source["repository"], "commit": gateway_source["commit"],
        "repository_id": gateway_source["repository_id"], "visibility": gateway_source["visibility"],
        "app_id": gateway_source["app_id"], "version": gateway_source["version"],
    }
    target_identity = {
        "repository": target["repository"], "default_branch": target["default_branch"],
        "destination_base_sha": target["destination_base_sha"],
        "repository_id": qualified_target["repository_id"], "visibility": qualified_target["visibility"],
    }
    return {
        "schema_version": 1,
        "mode": "BOOTSTRAP_CHILD",
        "status": "READY",
        "qualification": {
            **qualification,
            "required_permissions": dict(required_permissions),
        },
        "source_qualification": {
            "status": "VERIFIED", "repository": source["repository"], "commit": source["commit"],
            "repository_id": source["repository_id"], "visibility": source["visibility"],
            "app_id": source["app_id"], "version": source["version"],
        },
        "target_scope": {
            "status": "VERIFIED", "repository": target_identity["repository"],
            "destination_base_sha": target_identity["destination_base_sha"],
            "repository_id": target_identity["repository_id"], "visibility": target_identity["visibility"],
            "installation_id": installation["installation_id"],
        },
        "target": target_identity,
        "source": source,
        "files": sorted(encoded_files, key=lambda item: item["path"]),
        "execution": expected_execution,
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
    started = time.monotonic()
    credential_kind = "installation" if token else "anonymous"
    try:
        with urllib.request.build_opener(_APIRedirectHandler()).open(request, timeout=15) as response:
            raw = response.read(1_000_001)
            response_headers = {key.lower(): value for key, value in getattr(response, "headers", {}).items()}
            record_api_request(
                credential_kind=credential_kind, api_family="rest", method="GET",
                endpoint=path, status_code=getattr(response, "status", 200),
                elapsed_ms=int((time.monotonic() - started) * 1000), headers=response_headers,
            )
            if len(raw) > 1_000_000:
                raise ValueError("GitHub discovery response exceeds 1 MB")
            payload = json.loads(raw.decode("utf-8"))
            return payload, response_headers
    except urllib.error.HTTPError as exc:
        record_api_request(
            credential_kind=credential_kind, api_family="rest", method="GET",
            endpoint=path, status_code=exc.code,
            elapsed_ms=int((time.monotonic() - started) * 1000), headers=exc.headers,
        )
        raise DiscoveryAPIError(exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        record_api_request(
            credential_kind=credential_kind, api_family="rest", method="GET",
            endpoint=path, status_code=None,
            elapsed_ms=int((time.monotonic() - started) * 1000), headers={},
        )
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
        return base64.b64decode(payload["content"], validate=False).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Gateway source file content is invalid") from exc


def discover_gateway_instance(
    config: Any,
    target_repository: str,
    *,
    gateway_token: str | None,
    target_app_token: str | None,
    required_permissions: dict[str, str] | None = None,
    target_app_id: int | None = None,
    target_installation_id: int | None = None,
    expected_target_repository_id: int | None = None,
) -> dict[str, Any]:
    """Fetch live GitHub evidence, then apply the pure qualification contract.

    gateway_token may be omitted only when the selected Gateway is publicly
    readable. target_app_token is the short-lived single-repository token minted
    by the protected workflow. The authenticated /installation response verifies
    its exact App ID, installation ID, and actually granted permission map;
    /installation/repositories verifies that the exact target repository is in
    scope. This function performs GETs only and never submits an Inbox Issue.
    """
    normalized, failure = _valid_config(config)
    if failure:
        return failure
    if not isinstance(target_app_token, str) or not target_app_token:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED,
            "A short-lived Gateway App installation token for the exact target is required for qualification.",
            stage="app_installation")
    if type(target_app_id) is not int or target_app_id != normalized["gateway_app_id"]:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED,
            "The workflow-minted App identity does not match the operator-selected Gateway App ID.",
            stage="app_installation")
    if type(target_installation_id) is not int or target_installation_id <= 0:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED,
            "The protected token-mint step did not provide a valid installation ID.",
            stage="app_installation")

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
        version = _read_text_file(repo_path, "VERSION", normalized["gateway_ref"], gateway_token).strip()
        skill_source = _read_text_file(repo_path, "skills/github-agent-gateway/SKILL.md", normalized["gateway_ref"], gateway_token)
        capability_catalog_source = _read_text_file(repo_path, "docs/reference/gateway/github-app-capabilities.json", normalized["gateway_ref"], gateway_token)
        routing_document_source = _read_text_file(repo_path, ".github/agent-capabilities.md", normalized["gateway_ref"], gateway_token)
    except DiscoveryAPIError:
        return _failure(GATEWAY_REF_NOT_VERIFIED, "The pinned Gateway commit or canonical Skill source could not be read.", stage="source_revision")
    except (RuntimeError, ValueError):
        return _failure(GATEWAY_REF_NOT_VERIFIED, "The pinned Gateway source revision could not be verified.", stage="source_revision")

    try:
        installation, _ = _api_get("/installation", target_app_token)
        if (
            not isinstance(installation, dict)
            or type(installation.get("id")) is not int
            or installation.get("id") != target_installation_id
            or type(installation.get("app_id")) is not int
            or installation.get("app_id") != target_app_id
        ):
            return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED,
                "The authenticated token's live installation identity does not match the protected token-mint outputs.",
                stage="app_installation")
        installation_permissions = installation.get("permissions")
        if not isinstance(installation_permissions, dict):
            return _failure(GATEWAY_PERMISSION_INSUFFICIENT,
                "The authenticated installation did not expose its actual granted permission map.",
                stage="app_installation")
        target_path = _repo_path(target_repository)
        target, _ = _api_get(target_path, target_app_token)
        if expected_target_repository_id is not None and (
            type(expected_target_repository_id) is not int or expected_target_repository_id <= 0
            or not isinstance(target, dict) or type(target.get("id")) is not int
            or target.get("id") != expected_target_repository_id
        ):
            return _failure(GATEWAY_IDENTITY_MISMATCH, "The live target repository ID does not match the Bootstrap child request.", stage="target_identity")
        repositories, _ = _api_get("/installation/repositories?per_page=100", target_app_token)
    except DiscoveryAPIError as exc:
        code = GATEWAY_PERMISSION_INSUFFICIENT if exc.status == 403 else GATEWAY_INSTALLATION_NOT_VERIFIED
        return _failure(code, "The exact target repository or its App installation could not be verified.", stage="app_installation")
    except (RuntimeError, ValueError):
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The target App installation evidence could not be read.", stage="app_installation")

    installed_repositories = repositories.get("repositories") if isinstance(repositories, dict) else None
    target_id = target.get("id") if isinstance(target, dict) else None
    included = isinstance(installed_repositories, list) and any(
        isinstance(item, dict) and type(item.get("id")) is int and item.get("id") == target_id
        for item in installed_repositories
    )
    if not included:
        return _failure(GATEWAY_INSTALLATION_NOT_VERIFIED, "The App installation token is not scoped to the exact target repository.", stage="app_installation")

    evidence = {
        "gateway_repository": gateway,
        "gateway_locator_resolution": locator_resolution,
        "gateway_commit": commit,
        "gateway_skill_version": version,
        "source_evidence": {
            "skill_sha256": hashlib.sha256(skill_source.encode("utf-8")).hexdigest(),
            "capability_catalog_sha256": hashlib.sha256(capability_catalog_source.encode("utf-8")).hexdigest(),
            "routing_document_sha256": hashlib.sha256(routing_document_source.encode("utf-8")).hexdigest(),
        },
        "target_repository": target,
        "target_installation": {
            "installed": True,
            "app_id": target_app_id,
            "installation_id": target_installation_id,
            "repository_id": target_id,
            "permissions": installation_permissions,
        },
    }
    return qualify_gateway_instance(config, evidence, required_permissions=required_permissions)
