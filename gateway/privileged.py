"""Strict request validation and digest construction for isolated privileged workflows.

This module is deliberately not imported by task-v1. It validates proposals only;
it does not authenticate to GitHub, mint tokens, or perform writes.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import tomllib
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import urlopen

from .task import REQUEST_ID_RE, SHA_RE, TaskError, strict_json_loads

METADATA_MARKER = "agent-metadata:v1"
RELEASE_MARKER = "agent-release:v1"
POLICY_VERSION = "privileged-policy-v1"
TOPIC_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$")
SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class MetadataRequest:
    request_id: str
    description_present: bool
    description: str | None
    topics_present: bool
    topics: tuple[str, ...] | None


@dataclass(frozen=True)
class ReleaseRequest:
    request_id: str
    ref: str
    profile: str


@dataclass(frozen=True)
class PythonReleaseFacts:
    package_name: str
    version: str
    tag: str
    changelog_sha256: str
    lock_sha256: str
    publish_workflow_sha256: str


def _parse_marked_object(body: str, marker: str, *, max_bytes: int = 8192) -> dict[str, Any]:
    if not isinstance(body, str) or len(body.encode("utf-8")) > max_bytes:
        raise TaskError(f"request body must be text no larger than {max_bytes} bytes")
    lines = body.splitlines()
    if not lines or lines[0].strip() != marker:
        raise TaskError(f"missing exact {marker} marker")
    try:
        payload = strict_json_loads("\n".join(lines[1:]).strip())
    except (json.JSONDecodeError, TypeError) as exc:
        raise TaskError("request payload must be valid JSON without duplicate keys") from exc
    if not isinstance(payload, dict):
        raise TaskError("request payload must be a JSON object")
    return payload


def parse_metadata_request(body: str) -> MetadataRequest:
    payload = _parse_marked_object(body, METADATA_MARKER)
    allowed = {"schema_version", "request_id", "description", "topics"}
    if set(payload) - allowed or not {"schema_version", "request_id"}.issubset(payload):
        raise TaskError("metadata request contains missing or unknown fields")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise TaskError("unsupported metadata schema_version")
    request_id = payload["request_id"]
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise TaskError("invalid metadata request_id")
    description_present = "description" in payload
    description = payload.get("description")
    if description_present and description is not None:
        if not isinstance(description, str) or len(description) > 350:
            raise TaskError("description must be null or a string of at most 350 characters")
        if any(ord(char) < 32 or ord(char) == 127 for char in description):
            raise TaskError("description must not contain control characters")
    topics_present = "topics" in payload
    topics_value = payload.get("topics")
    topics: tuple[str, ...] | None = None
    if topics_present:
        if not isinstance(topics_value, list) or len(topics_value) > 20:
            raise TaskError("topics must be an array containing at most 20 topics")
        if any(not isinstance(topic, str) or not TOPIC_RE.fullmatch(topic) for topic in topics_value):
            raise TaskError("each topic must be lowercase alphanumeric text with internal hyphens")
        if len(set(topics_value)) != len(topics_value):
            raise TaskError("topics must not contain duplicates")
        topics = tuple(topics_value)
    if not description_present and not topics_present:
        raise TaskError("metadata request must explicitly set description and/or topics")
    return MetadataRequest(
        request_id=request_id,
        description_present=description_present,
        description=description,
        topics_present=topics_present,
        topics=topics,
    )


def metadata_preview(
    repository: str,
    before_description: str | None,
    before_topics: list[str],
    request: MetadataRequest,
    *,
    policy_version: str = POLICY_VERSION,
) -> dict[str, Any]:
    if not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise TaskError("repository identity must be resolved by the server")
    if before_description is not None and (not isinstance(before_description, str) or len(before_description) > 350):
        raise TaskError("current repository description is invalid")
    if not isinstance(before_topics, list) or any(not isinstance(x, str) or not TOPIC_RE.fullmatch(x) for x in before_topics):
        raise TaskError("current repository topics are invalid")
    if len(before_topics) > 20 or len(set(before_topics)) != len(before_topics):
        raise TaskError("current repository topics are invalid")
    after_description = request.description if request.description_present else before_description
    before_topics = sorted(before_topics)
    after_topics = sorted(request.topics or ()) if request.topics_present else list(before_topics)
    preview = {
        "policy_version": policy_version,
        "request_id": request.request_id,
        "repository": repository.lower(),
        "before": {"description": before_description, "topics": list(before_topics)},
        "after": {"description": after_description, "topics": after_topics},
    }
    canonical = json.dumps(preview, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"preview": preview, "digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}


def parse_release_request(body: str) -> ReleaseRequest:
    payload = _parse_marked_object(body, RELEASE_MARKER)
    required = {"schema_version", "request_id", "ref", "profile"}
    if set(payload) != required:
        raise TaskError("release request must contain exactly schema_version, request_id, ref, and profile")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise TaskError("unsupported release schema_version")
    request_id = payload["request_id"]
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise TaskError("invalid release request_id")
    ref = payload["ref"]
    if not isinstance(ref, str) or not SHA_RE.fullmatch(ref):
        raise TaskError("release ref must be a full lowercase 40-character commit SHA")
    profile = payload["profile"]
    if profile != "python-pypi":
        raise TaskError("unsupported release profile")
    return ReleaseRequest(request_id=request_id, ref=ref, profile=profile)


def derive_python_release_facts(pyproject_text: str, changelog_text: str, lock_bytes: bytes, publish_workflow_bytes: bytes) -> PythonReleaseFacts:
    try:
        project = tomllib.loads(pyproject_text).get("project")
    except (tomllib.TOMLDecodeError, AttributeError) as exc:
        raise TaskError("pyproject.toml must contain valid static project metadata") from exc
    if not isinstance(project, dict):
        raise TaskError("pyproject.toml must define [project]")
    name = project.get("name")
    version = project.get("version")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", name) or not isinstance(version, str) or not SEMVER_RE.fullmatch(version) or "-" in version:
        raise TaskError("python-pypi profile requires a static package name and stable SemVer version")
    if not isinstance(changelog_text, str):
        raise TaskError("CHANGELOG.md must be UTF-8 text")
    if not re.search(rf"^## \[{re.escape(version)}\](?:\s+-\s+.+)?$", changelog_text, re.MULTILINE):
        raise TaskError("CHANGELOG.md must contain an exact heading for the package version")
    if not isinstance(lock_bytes, bytes) or not lock_bytes:
        raise TaskError("uv.lock must be a non-empty file")
    if not isinstance(publish_workflow_bytes, bytes) or not publish_workflow_bytes:
        raise TaskError("the canonical PyPI publish workflow must be present")
    try:
        publish_workflow = publish_workflow_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TaskError("PyPI publish workflow must be UTF-8 text") from exc
    required_publish_markers = ("name: Publish to PyPI", "tags:", '"v*"', "id-token: write", "pypa/gh-action-pypi-publish")
    if any(marker not in publish_workflow for marker in required_publish_markers):
        raise TaskError("PyPI publish workflow does not satisfy the fixed Trusted Publishing contract")
    return PythonReleaseFacts(
        package_name=name,
        version=version,
        tag=f"v{version}",
        changelog_sha256=hashlib.sha256(changelog_text.encode("utf-8")).hexdigest(),
        lock_sha256=hashlib.sha256(lock_bytes).hexdigest(),
        publish_workflow_sha256=hashlib.sha256(publish_workflow_bytes).hexdigest(),
    )


def release_preview_digest(
    repository: str,
    default_branch: str,
    default_branch_head: str,
    request: ReleaseRequest,
    facts: PythonReleaseFacts,
    *,
    registry_state: dict[str, Any],
    quality_evidence: dict[str, Any],
    policy_version: str = POLICY_VERSION,
) -> dict[str, Any]:
    if not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise TaskError("repository identity must be resolved by the server")
    if not isinstance(default_branch, str) or not default_branch:
        raise TaskError("default branch must be resolved by the server")
    if not SHA_RE.fullmatch(default_branch_head) or request.ref != default_branch_head:
        raise TaskError("release ref must equal the current protected default-branch HEAD")
    if not isinstance(registry_state, dict) or registry_state.get("status") != "not_published":
        raise TaskError("registry must confirm that this package version is not already published")
    if (
        not isinstance(quality_evidence, dict)
        or quality_evidence.get("head_sha") != request.ref
        or quality_evidence.get("conclusion") != "success"
        or type(quality_evidence.get("run_id")) is not int
        or quality_evidence.get("run_id", 0) <= 0
        or type(quality_evidence.get("workflow_id")) is not int
        or quality_evidence.get("workflow_id", 0) <= 0
        or quality_evidence.get("check_name") != "PR gate"
        or type(quality_evidence.get("check_run_id")) is not int
        or quality_evidence.get("check_run_id", 0) <= 0
    ):
        raise TaskError("successful quality evidence for the exact release SHA is required")
    if (
        not isinstance(facts.package_name, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", facts.package_name)
        or not isinstance(facts.version, str)
        or not SEMVER_RE.fullmatch(facts.version)
        or facts.tag != f"v{facts.version}"
    ):
        raise TaskError("derived Python release facts are invalid")
    if not HEX64_RE.fullmatch(facts.changelog_sha256) or not HEX64_RE.fullmatch(facts.lock_sha256) or not HEX64_RE.fullmatch(facts.publish_workflow_sha256):
        raise TaskError("release source digests are invalid")
    preview = {
        "policy_version": policy_version,
        "request_id": request.request_id,
        "repository": repository.lower(),
        "default_branch": default_branch,
        "source_sha": request.ref,
        "profile": request.profile,
        "package": facts.package_name,
        "version": facts.version,
        "tag": facts.tag,
        "changelog_sha256": facts.changelog_sha256,
        "lock_sha256": facts.lock_sha256,
        "publish_workflow_sha256": facts.publish_workflow_sha256,
        "registry_state": registry_state,
        "quality_evidence": quality_evidence,
    }
    canonical = json.dumps(preview, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"preview": preview, "digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}


def pypi_registry_state(package_name: str, version: str) -> dict[str, Any]:
    """Fail closed unless PyPI confirms this stable version is absent and newer than latest."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", package_name):
        raise TaskError("invalid derived PyPI package name")
    if not SEMVER_RE.fullmatch(version) or "-" in version:
        raise TaskError("only stable SemVer releases are supported by python-pypi")
    package = quote(package_name, safe="")
    requested = quote(version, safe="")
    version_url = f"https://pypi.org/pypi/{package}/{requested}/json"
    try:
        with urlopen(version_url, timeout=10) as response:
            if response.status == 200:
                raise TaskError("this package version is already published on PyPI")
            raise TaskError("PyPI returned an ambiguous response for the requested version")
    except HTTPError as exc:
        if exc.code != 404:
            raise TaskError(f"PyPI version lookup failed with HTTP {exc.code}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise TaskError("PyPI version lookup failed; refusing to release") from exc

    latest_version: str | None = None
    latest_url = f"https://pypi.org/pypi/{package}/json"
    try:
        with urlopen(latest_url, timeout=10) as response:
            if response.status != 200:
                raise TaskError("PyPI latest-version lookup returned an ambiguous response")
            latest_data = json.loads(response.read().decode("utf-8"))
            latest_version = latest_data.get("info", {}).get("version")
    except HTTPError as exc:
        if exc.code != 404:
            raise TaskError(f"PyPI latest-version lookup failed with HTTP {exc.code}") from exc
    except (URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TaskError("PyPI latest-version lookup failed; refusing to release") from exc

    if latest_version is not None:
        if not isinstance(latest_version, str) or not SEMVER_RE.fullmatch(latest_version) or "-" in latest_version:
            raise TaskError("latest PyPI version is not comparable stable SemVer; refusing to release")
        candidate = tuple(int(part) for part in version.split("."))
        latest = tuple(int(part) for part in latest_version.split("."))
        if candidate <= latest:
            raise TaskError("requested package version is not newer than the latest PyPI version")
    return {"status": "not_published", "latest_version": latest_version}
