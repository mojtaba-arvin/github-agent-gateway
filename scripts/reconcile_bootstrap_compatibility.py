#!/usr/bin/env python3
"""Discover verified Bootstrap releases and open one idempotent Gateway compatibility PR."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import PurePosixPath
from typing import Any

BOOTSTRAP_REPOSITORY = "mojtaba-arvin/github-repository-bootstrap"
MIN_GATEWAY_CHILD_VERSION = "0.3.3"
GATEWAY_REPOSITORY = "mojtaba-arvin/github-agent-gateway"
API = "https://api.github.com"
DESCRIPTOR_NAME = "bootstrap-compatibility.json"
MARKER_PREFIX = "<!-- bootstrap-gateway-compatibility:v1 "
VERSION_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TRANSIENT_GET_HTTP_STATUSES = frozenset({502, 503, 504})
MAX_GET_ATTEMPTS = 3
MAX_RETRY_AFTER_SECONDS = 5.0
GET_RETRY_BACKOFF_SECONDS = (0.25, 0.5)

# These files implement the engine that reconciles already-enrolled consumers.
# A change requires a bounded consumer Preview/Apply pass even when no destination
# managed file changes; it is not a destination-file migration itself.
CONSUMER_RECONCILIATION_ENGINE_PATHS = frozenset({
    "scripts/github-repository-bootstrap/template_update.py",
    "scripts/github-repository-bootstrap/adoption_reconciliation.py",
})


class ReconcileError(RuntimeError):
    pass


class GitHub:
    def __init__(self, bootstrap_read_token: str, gateway_write_token: str):
        if not bootstrap_read_token:
            raise ReconcileError("BOOTSTRAP_GITHUB_TOKEN is required for immutable public release reads")
        if not gateway_write_token:
            raise ReconcileError("GATEWAY_GITHUB_TOKEN is required for Gateway repository mutations")
        self.bootstrap_read_token = bootstrap_read_token
        self.gateway_write_token = gateway_write_token

    @staticmethod
    def _retry_delay(headers: Any, attempt: int) -> float:
        """Return a bounded Retry-After delay or deterministic exponential backoff."""
        raw = headers.get("Retry-After") if headers is not None else None
        delay = None
        if isinstance(raw, str) and raw.strip():
            try:
                delay = float(raw.strip())
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(raw)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
                except (TypeError, ValueError, OverflowError):
                    delay = None
        if delay is not None and math.isfinite(delay):
            return min(max(delay, 0.0), MAX_RETRY_AFTER_SECONDS)
        return GET_RETRY_BACKOFF_SECONDS[min(attempt, len(GET_RETRY_BACKOFF_SECONDS) - 1)]

    @staticmethod
    def _is_transient_transport_error(error: BaseException) -> bool:
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        return isinstance(reason, (TimeoutError, ConnectionError))

    def request(self, method: str, url: str, payload: Any = None, *, binary: bool = False):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        path = urllib.parse.urlsplit(url).path
        token = self.bootstrap_read_token if BOOTSTRAP_REPOSITORY in path else self.gateway_write_token
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json" if not binary else "application/octet-stream",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "gateway-bootstrap-compatibility-reconciler",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        # Only payload-free GETs are retried. Never replay a mutation after an
        # ambiguous network outcome; the caller must reconcile its write state.
        retryable_get = method.upper() == "GET" and data is None
        max_attempts = MAX_GET_ATTEMPTS if retryable_get else 1
        for attempt in range(max_attempts):
            try:
                with urllib.request.urlopen(req, timeout=30) as response:
                    raw = response.read(25 * 1024 * 1024 + 1)
                    if len(raw) > 25 * 1024 * 1024:
                        raise ReconcileError(f"GitHub response exceeds size limit: {url}")
                    if binary:
                        return raw, response.headers
                    return json.loads(raw.decode("utf-8")), response.headers
            except urllib.error.HTTPError as error:
                if (retryable_get and error.code in TRANSIENT_GET_HTTP_STATUSES
                        and attempt < max_attempts - 1):
                    delay = self._retry_delay(error.headers, attempt)
                    error.close()
                    time.sleep(delay)
                    continue
                detail = error.read(4000).decode("utf-8", "replace")
                raise ReconcileError(f"GitHub API {method} {url} returned {error.code}: {detail}") from error
            except urllib.error.URLError as error:
                if (retryable_get and self._is_transient_transport_error(error)
                        and attempt < max_attempts - 1):
                    time.sleep(self._retry_delay(None, attempt))
                    continue
                raise ReconcileError(f"GitHub API request failed for {url}: {error}") from error
            except (TimeoutError, ConnectionError) as error:
                if retryable_get and attempt < max_attempts - 1:
                    time.sleep(self._retry_delay(None, attempt))
                    continue
                raise ReconcileError(f"GitHub API request failed for {url}: {error}") from error
            except (UnicodeError, json.JSONDecodeError) as error:
                raise ReconcileError(f"GitHub API response was invalid for {url}: {error}") from error
        raise ReconcileError(f"GitHub API GET {url} exhausted its retry budget")
    def api(self, method: str, path: str, payload: Any = None):
        return self.request(method, API + path, payload)[0]

    def pages(self, path: str):
        page = 1
        while page <= 100:
            url = API + path + ("&" if "?" in path else "?") + f"per_page=100&page={page}"
            items = self.request("GET", url)[0]
            if not isinstance(items, list):
                raise ReconcileError(f"Expected a paginated list from {url}")
            yield from items
            if len(items) < 100:
                return
            page += 1
        raise ReconcileError(f"Pagination safety limit exceeded for {path}")

    def download(self, url: str) -> bytes:
        return self.request("GET", url, binary=True)[0]

    def get_file(self, path: str, ref: str):
        encoded = urllib.parse.quote(path, safe="/")
        item = self.api("GET", f"/repos/{GATEWAY_REPOSITORY}/contents/{encoded}?ref={urllib.parse.quote(ref, safe='')}")
        if item.get("encoding") != "base64":
            raise ReconcileError(f"Unexpected content encoding for {path}")
        content = base64.b64decode(item["content"]).decode("utf-8")
        return content, item["sha"]

    def get_bootstrap_file(self, path: str, ref: str):
        encoded = urllib.parse.quote(path, safe="/")
        item = self.api("GET", f"/repos/{BOOTSTRAP_REPOSITORY}/contents/{encoded}?ref={urllib.parse.quote(ref, safe='')}")
        if item.get("encoding") != "base64":
            raise ReconcileError(f"Unexpected Bootstrap content encoding for {path}")
        content = base64.b64decode(item["content"]).decode("utf-8")
        return content, item["sha"]

    def put_file(self, path: str, ref: str, content: str, sha: str, message: str):
        encoded = urllib.parse.quote(path, safe="/")
        return self.api("PUT", f"/repos/{GATEWAY_REPOSITORY}/contents/{encoded}", {
            "message": message,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "sha": sha,
            "branch": ref,
        })


def semver(value: str) -> tuple[int, int, int]:
    match = VERSION_RE.fullmatch(value)
    if not match:
        raise ReconcileError(f"Unsupported non-stable Bootstrap version: {value}")
    return tuple(int(part) for part in match.groups())


def asset(release: dict[str, Any], name: str) -> dict[str, Any] | None:
    return next((item for item in release.get("assets", []) if item.get("name") == name), None)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def checksum_entry(checksums: str, name: str) -> str:
    matches = [line.split()[0] for line in checksums.splitlines() if len(line.split()) == 2 and line.split()[1] == name]
    if len(matches) != 1 or not re.fullmatch(r"[0-9a-f]{64}", matches[0]):
        raise ReconcileError(f"SHA256SUMS must contain exactly one valid entry for {name}")
    return matches[0]


def verify_release_checksums(found: dict[str, Any], payloads: dict[str, bytes], names: dict[str, str], checksums: str) -> None:
    """Verify release payloads against SHA256SUMS without requiring a self-referential entry."""
    for key in found:
        if key == "checksums":
            # The SHA256SUMS asset is authenticated by its GitHub asset digest above.
            continue
        if sha256(payloads[key]) != checksum_entry(checksums, names[key]):
            raise ReconcileError(f"{names[key]} does not match SHA256SUMS")


def resolve_tag_commit(gh: GitHub, tag: str) -> str:
    ref = gh.api("GET", f"/repos/{BOOTSTRAP_REPOSITORY}/git/ref/tags/{urllib.parse.quote(tag, safe='')}")
    obj = ref.get("object", {})
    for _ in range(5):
        if obj.get("type") == "commit":
            sha = obj.get("sha", "")
            if not SHA_RE.fullmatch(sha):
                break
            gh.api("GET", f"/repos/{BOOTSTRAP_REPOSITORY}/commits/{sha}")
            return sha
        if obj.get("type") != "tag" or not SHA_RE.fullmatch(obj.get("sha", "")):
            break
        tag_obj = gh.api("GET", f"/repos/{BOOTSTRAP_REPOSITORY}/git/tags/{obj['sha']}")
        obj = tag_obj.get("object", {})
    raise ReconcileError(f"Cannot resolve {tag} to an immutable commit")


def read_pinned_gateway_version(ref: str) -> str:
    """Read VERSION from the exact immutable public Gateway commit with bounded GET retries."""
    url = f"https://raw.githubusercontent.com/{GATEWAY_REPOSITORY}/{ref}/VERSION"
    request = urllib.request.Request(
        url,
        headers={"Accept": "text/plain", "User-Agent": "gateway-bootstrap-compatibility-reconciler"},
    )
    value = ""
    for attempt in range(MAX_GET_ATTEMPTS):
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                value = response.read(4096).decode("utf-8").strip()
            break
        except urllib.error.HTTPError as error:
            if error.code in TRANSIENT_GET_HTTP_STATUSES and attempt < MAX_GET_ATTEMPTS - 1:
                delay = GitHub._retry_delay(error.headers, attempt)
                error.close()
                time.sleep(delay)
                continue
            raise ReconcileError(
                f"Cannot read pinned Gateway VERSION at {ref}: HTTP {error.code}"
            ) from error
        except urllib.error.URLError as error:
            if GitHub._is_transient_transport_error(error) and attempt < MAX_GET_ATTEMPTS - 1:
                time.sleep(GitHub._retry_delay(None, attempt))
                continue
            raise ReconcileError(f"Cannot read pinned Gateway VERSION at {ref}: {error}") from error
        except TimeoutError as error:
            if attempt < MAX_GET_ATTEMPTS - 1:
                time.sleep(GitHub._retry_delay(None, attempt))
                continue
            raise ReconcileError(f"Cannot read pinned Gateway VERSION at {ref}: {error}") from error
        except UnicodeError as error:
            raise ReconcileError(f"Cannot decode pinned Gateway VERSION at {ref}") from error
    else:
        raise ReconcileError(f"Cannot read pinned Gateway VERSION at {ref}: retry budget exhausted")
    if not value:
        raise ReconcileError(f"Pinned Gateway VERSION at {ref} is empty")
    return value


def verify_gateway_child_pin(archive_payload: bytes, version: str) -> dict[str, Any]:
    """Reject Bootstrap archives whose Gateway Child locator/Skill lock is not pinned consistently."""
    prefix = f"github-repository-bootstrap-{version}/"
    try:
        with zipfile.ZipFile(io.BytesIO(archive_payload)) as archive:
            members = archive.namelist()

            def read_json(path: str) -> dict[str, Any]:
                name = prefix + path
                if members.count(name) != 1:
                    raise ReconcileError(f"Bootstrap {version} archive must contain exactly one {path}")
                try:
                    value = json.loads(archive.read(name).decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError, KeyError) as error:
                    raise ReconcileError(f"Bootstrap {version} archive has invalid {path}") from error
                if not isinstance(value, dict):
                    raise ReconcileError(f"Bootstrap {version} archive {path} must be a JSON object")
                return value

            locator = read_json(".github/agent-gateway.json")
            lock = read_json(".github/agent-gateway-skill.json")
            manifest = read_json("bootstrap-manifest.json")
    except (zipfile.BadZipFile, OSError) as error:
        raise ReconcileError(f"Bootstrap {version} source archive is not a readable ZIP") from error

    repository = locator.get("gateway_repository")
    ref = locator.get("gateway_ref")
    skill_version = locator.get("gateway_skill_version")
    if repository != GATEWAY_REPOSITORY or not isinstance(ref, str) or not SHA_RE.fullmatch(ref):
        raise ReconcileError(f"Bootstrap {version} has an invalid immutable Gateway child locator")
    if type(locator.get("gateway_repository_id")) is not int or locator["gateway_repository_id"] <= 0:
        raise ReconcileError(f"Bootstrap {version} has an invalid Gateway repository ID")
    if type(locator.get("gateway_app_id")) is not int or locator["gateway_app_id"] <= 0:
        raise ReconcileError(f"Bootstrap {version} has an invalid Gateway App ID")
    if locator.get("gateway_visibility") not in {"public", "private"}:
        raise ReconcileError(f"Bootstrap {version} has an invalid Gateway visibility")

    source = lock.get("source") if isinstance(lock, dict) else None
    if (locator.get("schema_version") != 1
            or lock.get("schema_version") != 1
            or lock.get("document_type") != "gateway_agent_skill_lock"
            or lock.get("skill") != "github-agent-gateway"
            or not isinstance(source, dict)
            or source.get("repository_config") != ".github/agent-gateway.json"
            or source.get("repository_field") != "gateway_repository"
            or source.get("ref_field") != "gateway_ref"
            or source.get("ref") != ref
            or source.get("path") != "skills/github-agent-gateway/SKILL.md"
            or source.get("version_file") != "VERSION"
            or lock.get("version") != skill_version):
        raise ReconcileError(f"Bootstrap {version} Gateway child locator and Skill lock disagree")

    gateway = manifest.get("gateway")
    desired = manifest.get("desired_state")
    components = desired.get("components") if isinstance(desired, dict) else None
    component = components.get("github-agent-gateway") if isinstance(components, dict) else None
    expected = {
        "repository": repository,
        "commit": ref,
        "repository_id": locator["gateway_repository_id"],
        "app_id": locator["gateway_app_id"],
        "visibility": locator["gateway_visibility"],
        "skill_version": skill_version,
    }
    if (not isinstance(gateway, dict)
            or any(gateway.get(key) != value for key, value in expected.items())
            or not isinstance(component, dict)):
        raise ReconcileError(f"Bootstrap {version} manifest Gateway identity differs from its child locator")
    if (component.get("repository") != repository
            or component.get("commit") != ref
            or component.get("version") != skill_version
            or component.get("channel") != "stable"):
        raise ReconcileError(f"Bootstrap {version} Gateway component pin differs from its child Skill lock")

    remote_version = read_pinned_gateway_version(ref)
    if semver(remote_version) < semver(MIN_GATEWAY_CHILD_VERSION):
        raise ReconcileError(
            f"Bootstrap {version} Gateway child source {remote_version} is below "
            f"the minimum supported version {MIN_GATEWAY_CHILD_VERSION}"
        )
    if remote_version != skill_version:
        raise ReconcileError(
            f"Bootstrap {version} Gateway Skill lock mismatch: "
            f"lock={skill_version!r}, pinned Gateway VERSION={remote_version!r}"
        )
    return {"gateway_repository": repository, "gateway_ref": ref, "gateway_version": remote_version}


def qualify_gateway_child_for_release(archive_payload: bytes, version: str) -> dict[str, Any] | None:
    """Skip releases with invalid Gateway child pins while continuing to inspect newer releases."""
    try:
        return verify_gateway_child_pin(archive_payload, version)
    except ReconcileError as error:
        print(f"Skipping Bootstrap v{version}: {error}", file=sys.stderr)
        return None



SUPPORTED_MIGRATION_IDS = {
    "legacy-agent-policy-v1",
    "legacy-agent-workflow-v1",
    "legacy-inspect-v1",
    "gateway-capabilities-v1",
    "gateway-capabilities-v2",
    "legacy-inspect-preserve-v1",
    "update-policy-v1",
    "template-update-three-way-v1",
}
MANAGED_OWNERS = {"bootstrap-managed", "repository-owned", "owner-managed", "externally-managed"}


def safe_archive_path(value: Any, *, allow_directory: bool = False) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or value.startswith("/"):
        raise ReconcileError("Bootstrap archive contains an invalid relative path")
    normalized = value.rstrip("/") if allow_directory else value
    path = PurePosixPath(normalized)
    if (not normalized or path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts)
            or path.as_posix() != normalized):
        raise ReconcileError(f"Bootstrap archive contains an unsafe path: {value!r}")
    return normalized


def inspect_bootstrap_archive(payload: bytes, version: str) -> dict[str, Any]:
    """Index exact archive file content and validate its declared consumer ownership metadata."""
    prefix = f"github-repository-bootstrap-{version}/"
    files: dict[str, str] = {}
    schema_documents: dict[str, Any] = {}
    manifest: dict[str, Any] | None = None
    compatibility: dict[str, Any] | None = None
    total_uncompressed = 0
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            if len(archive.infolist()) > 20_000:
                raise ReconcileError("Bootstrap archive exceeds the file-count safety limit")
            for info in archive.infolist():
                if info.is_dir():
                    continue
                mode = info.external_attr >> 16
                file_type = stat.S_IFMT(mode)
                if file_type not in {0, stat.S_IFREG}:
                    raise ReconcileError("Bootstrap archive contains a non-regular file")
                if info.file_size < 0 or info.file_size > 20_000_000:
                    raise ReconcileError("Bootstrap archive member exceeds the size safety limit")
                total_uncompressed += info.file_size
                if total_uncompressed > 100_000_000:
                    raise ReconcileError("Bootstrap archive exceeds the total uncompressed size limit")
                if not info.filename.startswith(prefix):
                    raise ReconcileError("Bootstrap archive contains a path outside its exact release root")
                relative = safe_archive_path(info.filename[len(prefix):])
                if relative in files:
                    raise ReconcileError(f"Bootstrap archive contains a duplicate path: {relative}")
                content = archive.read(info)
                files[relative] = sha256(content)
                if relative.endswith(".schema.json") or (relative.startswith("migration-bases/") and relative.endswith(".json")):
                    try:
                        schema_value = json.loads(content.decode("utf-8"))
                    except (UnicodeError, json.JSONDecodeError) as error:
                        raise ReconcileError(f"Bootstrap archive has invalid schema document {relative}") from error
                    if not isinstance(schema_value, dict):
                        raise ReconcileError(f"Bootstrap archive schema document {relative} must be a JSON object")
                    schema_documents[relative] = schema_value
                if relative in {"bootstrap-manifest.json", "component-compatibility.json"}:
                    try:
                        value = json.loads(content.decode("utf-8"))
                    except (UnicodeError, json.JSONDecodeError) as error:
                        raise ReconcileError(f"Bootstrap archive has invalid {relative}") from error
                    if not isinstance(value, dict):
                        raise ReconcileError(f"Bootstrap archive {relative} must be a JSON object")
                    if relative == "bootstrap-manifest.json":
                        manifest = value
                    else:
                        compatibility = value
    except (zipfile.BadZipFile, OSError) as error:
        raise ReconcileError("Bootstrap release archive is not a readable ZIP") from error

    if not isinstance(manifest, dict) or not isinstance(compatibility, dict):
        raise ReconcileError("Bootstrap archive must contain its manifest and component compatibility matrix")
    if manifest.get("schema_version") != 2 or manifest.get("repository") != BOOTSTRAP_REPOSITORY:
        raise ReconcileError("Bootstrap archive manifest identity or schema is unsupported")
    desired = manifest.get("desired_state")
    components = desired.get("components") if isinstance(desired, dict) else None
    bootstrap = components.get("github-repository-bootstrap") if isinstance(components, dict) else None
    if (not isinstance(bootstrap, dict)
            or bootstrap.get("repository") != BOOTSTRAP_REPOSITORY
            or bootstrap.get("version") != version
            or bootstrap.get("channel") != "stable"
            or not isinstance(bootstrap.get("commit"), str)
            or not SHA_RE.fullmatch(bootstrap["commit"])
            or not isinstance(bootstrap.get("contracts"), dict)
            or not isinstance(bootstrap["contracts"].get("manifest_schemas"), list)
            or not bootstrap["contracts"]["manifest_schemas"]):
        raise ReconcileError("Bootstrap archive manifest does not declare its exact stable component contract")
    if (compatibility.get("schema_version") != 1
            or not isinstance(compatibility.get("components"), dict)
            or not isinstance(compatibility.get("supported_combinations"), list)
            or not isinstance(compatibility.get("unsupported_combinations"), list)):
        raise ReconcileError("Bootstrap archive component compatibility matrix is malformed")
    matrix_component = compatibility["components"].get("github-repository-bootstrap")
    if (not isinstance(matrix_component, dict)
            or matrix_component.get("repository") != BOOTSTRAP_REPOSITORY
            or matrix_component.get("version") != version
            or matrix_component.get("commit") != bootstrap["commit"]
            or matrix_component.get("channel") != "stable"):
        raise ReconcileError("Bootstrap archive compatibility matrix disagrees with its manifest")

    managed_paths = desired.get("managed_paths") if isinstance(desired, dict) else None
    if not isinstance(managed_paths, dict):
        raise ReconcileError("Bootstrap archive manifest has no managed-path ownership map")
    normalized_managed: dict[str, dict[str, Any]] = {}
    for destination, raw_record in managed_paths.items():
        destination = safe_archive_path(destination, allow_directory=True)
        if not isinstance(raw_record, dict) or raw_record.get("owner") not in MANAGED_OWNERS:
            raise ReconcileError(f"Bootstrap archive has unknown ownership for {destination}")
        record = dict(raw_record)
        source_path = record.get("source_path")
        if source_path is not None:
            source_path = safe_archive_path(source_path)
            if source_path not in files:
                raise ReconcileError(f"Bootstrap-managed source path is absent from archive: {source_path}")
            declared_sha = record.get("sha256")
            if declared_sha is not None and declared_sha != files[source_path]:
                raise ReconcileError(f"Bootstrap-managed source digest mismatch: {source_path}")
            record["source_path"] = source_path
        elif record["owner"] == "bootstrap-managed":
            raise ReconcileError(f"Bootstrap-managed destination has no immutable source path: {destination}")
        reconciliation = record.get("reconciliation")
        if reconciliation is not None:
            if not isinstance(reconciliation, dict):
                raise ReconcileError(f"Invalid migration metadata for {destination}")
            migration_id = reconciliation.get("migration_id")
            base_path = reconciliation.get("base_source_path")
            base_sha = reconciliation.get("base_sha256")
            if (reconciliation.get("version") != 1
                    or migration_id not in SUPPORTED_MIGRATION_IDS
                    or not isinstance(base_path, str)
                    or not isinstance(base_sha, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", base_sha)):
                raise ReconcileError(f"Unsupported or malformed migration metadata for {destination}")
            base_path = safe_archive_path(base_path)
            if base_path not in files or files[base_path] != base_sha:
                raise ReconcileError(f"Migration base source digest mismatch for {destination}")
            record["reconciliation"] = {
                "migration_id": migration_id,
                "base_source_path": base_path,
                "base_sha256": base_sha,
            }
        normalized_managed[destination] = record

    return {
        "archive_file_hashes": files,
        "archive_schema_documents": schema_documents,
        "consumer_manifest": manifest,
        "component_compatibility": compatibility,
        "managed_paths": normalized_managed,
        "archive_sha256": sha256(payload),
    }


def _component_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    desired = manifest.get("desired_state")
    components = desired.get("components") if isinstance(desired, dict) else None
    bootstrap = components.get("github-repository-bootstrap") if isinstance(components, dict) else None
    if not isinstance(bootstrap, dict):
        raise ReconcileError("Bootstrap release manifest component is missing")
    return bootstrap


def _is_additive_optional_schema_extension(
    old_schema: Any,
    new_schema: Any,
    *,
    allowed_enum_additions: dict[tuple[str, ...], set[str]] | None = None,
    allowed_property_additions: dict[tuple[str, ...], Any] | None = None,
    allowed_definition_additions: dict[tuple[str, ...], Any] | None = None,
    allowed_schema_replacements: dict[tuple[str, ...], tuple[Any, Any]] | None = None,
) -> bool:
    """Accept optional additions and only explicitly bound schema replacements; preserve all other old constraints."""
    if not isinstance(old_schema, dict) or not isinstance(new_schema, dict):
        return False

    map_keys = {"properties", "$defs", "definitions"}
    unsafe_property_guards = {
        "additionalProperties",
        "unevaluatedProperties",
        "propertyNames",
        "patternProperties",
    }
    allowed_enum_additions = allowed_enum_additions or {}
    allowed_property_additions = allowed_property_additions or {}
    allowed_definition_additions = allowed_definition_additions or {}
    allowed_schema_replacements = allowed_schema_replacements or {}

    def blocks_added_properties(parent: dict[str, Any]) -> bool:
        for guard in unsafe_property_guards:
            if guard not in parent:
                continue
            # A closed object stays closed when a newly declared optional
            # property is added: only that explicit property becomes valid.
            if guard == "additionalProperties" and parent[guard] is False:
                continue
            return True
        return False

    def compatible(old_value: Any, new_value: Any, path: tuple[str, ...] = ()) -> bool:
        replacement = allowed_schema_replacements.get(path)
        if replacement is not None and old_value != new_value:
            expected_old, expected_new = replacement
            return old_value == expected_old and new_value == expected_new
        if isinstance(old_value, dict) and isinstance(new_value, dict):
            for key, old_child in old_value.items():
                if key not in new_value:
                    return False
                if key in map_keys:
                    old_map = old_child
                    new_map = new_value[key]
                    if not isinstance(old_map, dict) or not isinstance(new_map, dict):
                        return False
                    added = set(new_map) - set(old_map)
                    if key == "properties" and added:
                        if allowed_property_additions and any(
                            path + (key, name) not in allowed_property_additions
                            or new_map[name] != allowed_property_additions[path + (key, name)]
                            for name in added
                        ):
                            return False
                        if blocks_added_properties(old_value) and any(
                            path + (key, name) not in allowed_property_additions
                            or new_map[name] != allowed_property_additions[path + (key, name)]
                            for name in added
                        ):
                            return False
                    if key in {"$defs", "definitions"} and added and allowed_definition_additions:
                        if any(
                            path + (key, name) not in allowed_definition_additions
                            or new_map[name] != allowed_definition_additions[path + (key, name)]
                            for name in added
                        ):
                            return False
                    for name, old_definition in old_map.items():
                        if name not in new_map or not compatible(
                            old_definition, new_map[name], path + (key, name)
                        ):
                            return False
                elif not compatible(old_child, new_value[key], path + (key,)):
                    return False

            for key, new_child in new_value.items():
                if key not in old_value:
                    if key not in map_keys or not isinstance(new_child, dict):
                        return False
                    if key == "properties" and new_child and blocks_added_properties(old_value):
                        return False
            return True

        if isinstance(old_value, list) or isinstance(new_value, list):
            if type(old_value) is not type(new_value):
                return False
            allowed = allowed_enum_additions.get(path)
            if allowed is not None:
                return (
                    isinstance(old_value, list)
                    and isinstance(new_value, list)
                    and all(isinstance(item, str) for item in old_value + new_value)
                    and len(old_value) == len(set(old_value))
                    and len(new_value) == len(set(new_value))
                    and set(old_value).issubset(new_value)
                    and bool(set(new_value) - set(old_value))
                    and (set(new_value) - set(old_value)).issubset(allowed)
                )
            return old_value == new_value
        return type(old_value) is type(new_value) and old_value == new_value

    return compatible(old_schema, new_schema)


def classify_release_impact(baseline: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """Classify exact source archive changes using manifest ownership and registered migrations."""
    if semver(target.get("version", "")) <= semver(baseline.get("version", "")):
        raise ReconcileError("Target Bootstrap release must be newer than the accepted baseline")
    for release in (baseline, target):
        if (not isinstance(release.get("archive_file_hashes"), dict)
                or not isinstance(release.get("managed_paths"), dict)
                or not isinstance(release.get("consumer_manifest"), dict)
                or not isinstance(release.get("component_compatibility"), dict)):
            raise ReconcileError("Release impact classification requires verified archive and ownership evidence")

    old_manifest, new_manifest = baseline["consumer_manifest"], target["consumer_manifest"]
    old_managed, new_managed = baseline["managed_paths"], target["managed_paths"]
    old_files, new_files = baseline["archive_file_hashes"], target["archive_file_hashes"]
    changed = sorted(path for path in set(old_files) | set(new_files)
                     if old_files.get(path) != new_files.get(path)
                     and path not in {"bootstrap-manifest.json", "component-compatibility.json"})
    managed_destinations: set[str] = set()
    migration_ids: set[str] = set()
    internal_paths: list[str] = []
    unsafe: list[dict[str, str]] = []

    for destination, old_record in old_managed.items():
        new_record = new_managed.get(destination)
        if new_record is None:
            unsafe.append({"code": "MANAGED_DESTINATION_REMOVED", "path": destination})
            continue
        if old_record.get("owner") != new_record.get("owner"):
            unsafe.append({"code": "MANAGED_OWNER_CHANGED", "path": destination})
        if old_record.get("source_path") != new_record.get("source_path"):
            migration = new_record.get("reconciliation")
            if not migration:
                unsafe.append({"code": "MANAGED_SOURCE_MAPPING_CHANGED_WITHOUT_MIGRATION", "path": destination})
            else:
                migration_ids.add(migration["migration_id"])
        old_migration = old_record.get("reconciliation")
        new_migration = new_record.get("reconciliation")
        if old_migration != new_migration and new_migration:
            migration_ids.add(new_migration["migration_id"])

    source_owners: dict[str, tuple[str, str]] = {}
    migration_sources: dict[str, tuple[str, str]] = {}
    for destination, record in {**old_managed, **new_managed}.items():
        source_path = record.get("source_path")
        if source_path:
            source_owners[source_path] = (destination, record["owner"])
        migration = record.get("reconciliation")
        if migration:
            migration_sources[migration["base_source_path"]] = (destination, migration["migration_id"])

    for path in changed:
        source_owner = source_owners.get(path)
        migration_source = migration_sources.get(path)
        if migration_source:
            migration_ids.add(migration_source[1])
        elif source_owner:
            destination, owner = source_owner
            if owner != "bootstrap-managed":
                unsafe.append({"code": "NON_BOOTSTRAP_OWNED_SOURCE_CHANGED", "path": path})
            else:
                record = new_managed.get(destination, {})
                migration = record.get("reconciliation")
                if migration:
                    migration_ids.add(migration["migration_id"])
                else:
                    managed_destinations.add(destination)
        else:
            internal_paths.append(path)

    reconciliation_engine_paths = sorted(set(internal_paths) & CONSUMER_RECONCILIATION_ENGINE_PATHS)
    if reconciliation_engine_paths:
        engine_path_set = set(reconciliation_engine_paths)
        internal_paths = [path for path in internal_paths if path not in engine_path_set]

    # A new managed destination is a consumer addition only when it has a verified source file.
    for destination, record in new_managed.items():
        if destination not in old_managed and record.get("owner") == "bootstrap-managed":
            managed_destinations.add(destination)

    old_component = _component_manifest(old_manifest)
    new_component = _component_manifest(new_manifest)
    old_schema_versions = set(old_component.get("contracts", {}).get("manifest_schemas", []))
    new_schema_versions = set(new_component.get("contracts", {}).get("manifest_schemas", []))
    old_matrix = baseline["component_compatibility"]
    new_matrix = target["component_compatibility"]
    old_supported = {item.get("id"): item for item in old_matrix.get("supported_combinations", []) if isinstance(item, dict)}
    new_supported = {item.get("id"): item for item in new_matrix.get("supported_combinations", []) if isinstance(item, dict)}
    new_unsupported = {
        json.dumps(item.get("components"), sort_keys=True): item
        for item in new_matrix.get("unsupported_combinations", []) if isinstance(item, dict)
    }
    old_components = old_matrix.get("components", {})
    new_components = new_matrix.get("components", {})
    component_contracts_changed = any(
        old_components.get(name, {}).get("contracts") != new_components.get(name, {}).get("contracts")
        for name in {"github-repository-bootstrap", "github-agent-gateway"}
    )
    old_supported_components = {
        json.dumps(item.get("components"), sort_keys=True)
        for item in old_supported.values()
    }
    newly_unsupported_old_support = bool(old_supported_components & set(new_unsupported))
    def is_version_only_bootstrap_transition(previous: dict[str, Any]) -> bool:
        previous_components = previous.get("components")
        if not isinstance(previous_components, dict):
            return False
        if previous_components.get("github-repository-bootstrap") != baseline.get("version"):
            return False
        previous_other_components = {
            key: value for key, value in previous_components.items()
            if key != "github-repository-bootstrap"
        }
        previous_contract = {
            key: value for key, value in previous.items()
            if key not in {"id", "components"}
        }
        for candidate in new_supported.values():
            candidate_components = candidate.get("components")
            if not isinstance(candidate_components, dict):
                continue
            if candidate_components.get("github-repository-bootstrap") != target.get("version"):
                continue
            candidate_other_components = {
                key: value for key, value in candidate_components.items()
                if key != "github-repository-bootstrap"
            }
            candidate_contract = {
                key: value for key, value in candidate.items()
                if key not in {"id", "components"}
            }
            if (candidate_other_components == previous_other_components
                    and candidate_contract == previous_contract):
                return True
        return False

    removed_supported_combination = any(
        (key not in new_supported or old_supported[key] != new_supported[key])
        and not is_version_only_bootstrap_transition(old_supported[key])
        for key in old_supported
    )
    manifest_schema_break = (
        old_manifest.get("schema_version") != new_manifest.get("schema_version")
        or bool(old_schema_versions - new_schema_versions)
    )
    schema_paths = sorted(
        path for path in set(old_files) | set(new_files)
        if path.endswith(".schema.json") and old_files.get(path) != new_files.get(path)
    )
    compatibility_contract_break = (
        removed_supported_combination or newly_unsupported_old_support or component_contracts_changed
    )
    protocol_migration_ids: set[str] = set()
    schema_migration_paths = []
    for path in schema_paths:
        source_owner = source_owners.get(path)
        destination = source_owner[0] if source_owner else None
        managed_record = new_managed.get(destination, {}) if destination else {}
        # A newly introduced schema file is an additive consumer-file addition,
        # not a migration of an existing schema, but only when the manifest binds
        # the exact source path and archive digest.
        if (
            path not in old_files
            and managed_record.get("owner") == "bootstrap-managed"
            and managed_record.get("source_path") == path
            and managed_record.get("sha256") == new_files.get(path)
        ):
            managed_destinations.add(destination)
            continue
        schema_migration_paths.append(path)
        migration = managed_record.get("reconciliation")
        migration_id = migration.get("migration_id") if isinstance(migration, dict) else None
        if migration_id in {"gateway-capabilities-v1", "gateway-capabilities-v2"}:
            protocol_migration_ids.add(migration_id)
        elif migration_id == "update-policy-v1" and path == "bootstrap-manifest.schema.json":
            old_schema = (baseline.get("archive_schema_documents") or {}).get(path)
            new_schema = (target.get("archive_schema_documents") or {}).get(path)
            base_schema = (target.get("archive_schema_documents") or {}).get(migration.get("base_source_path"))
            if (
                base_schema == old_schema
                and _is_additive_optional_schema_extension(
                    old_schema,
                    new_schema,
                    allowed_enum_additions={
                        (
                            "$defs", "managed_path", "properties", "reconciliation",
                            "properties", "migration_id", "enum",
                        ): {"update-policy-v1", "template-update-three-way-v1", "legacy-inspect-preserve-v1"}
                    },
                    allowed_property_additions={
                        ("properties", "update_policy"): {"$ref": "#/$defs/update_policy"},
                        ("$defs", "managed_path", "properties", "source_sha256"): {
                            "type": "string",
                            "pattern": "^[0-9a-f]{64}$",
                        },
                    },
                    allowed_schema_replacements={
                        (
                            "$defs", "repository_administration", "properties", "desired",
                            "properties", "delete_branch_on_merge",
                        ): ({"const": True}, {"type": "boolean"}),
                    },
                    allowed_definition_additions={
                        ("$defs", "update_policy"): {
                            "type": "object",
                            "additionalProperties": False,
                            "required": [
                                "contract_version",
                                "enabled",
                                "auto_merge",
                                "update_channels",
                                "require_required_checks",
                                "require_exact_preview_apply_binding",
                            ],
                            "properties": {
                                "contract_version": {"const": 1},
                                "enabled": {"type": "boolean"},
                                "auto_merge": {
                                    "enum": ["when_required_checks_pass", "never"]
                                },
                                "update_channels": {
                                    "type": "array",
                                    "minItems": 1,
                                    "items": {"enum": ["compatible", "registered_migration"]},
                                },
                                "require_required_checks": {"const": True},
                                "require_exact_preview_apply_binding": {"const": True},
                            },
                        }
                    },
                )
            ):
                protocol_migration_ids.add(migration_id)
            else:
                unsafe.append({"code": "UPDATE_POLICY_SCHEMA_NOT_ADDITIVE_OPTIONAL", "path": path})
        else:
            unsafe.append({"code": "SCHEMA_FILE_CHANGED_WITHOUT_PATH_BOUND_MIGRATION", "path": path})
    protocol_changed = manifest_schema_break or compatibility_contract_break or bool(schema_migration_paths)
    if compatibility_contract_break:
        protocol_migration_ids.update(
            migration_id for migration_id in migration_ids
            if migration_id in {"gateway-capabilities-v1", "gateway-capabilities-v2"}
        )
        # The capability migration can already be registered in the current
        # manifest even when its destination file did not change in this release.
        # Count it only when the exact path-bound migration base is present and
        # its archive digest matches the manifest declaration.
        for destination, record in new_managed.items():
            migration = record.get("reconciliation") if isinstance(record, dict) else None
            if destination != ".github/agent-capabilities.md" or not isinstance(migration, dict):
                continue
            migration_id = migration.get("migration_id")
            base_path = migration.get("base_source_path")
            base_digest = migration.get("base_sha256")
            if (
                migration_id in {"gateway-capabilities-v1", "gateway-capabilities-v2"}
                and isinstance(base_path, str)
                and isinstance(base_digest, str)
                and target.get("archive_file_hashes", {}).get(base_path) == base_digest
            ):
                protocol_migration_ids.add(migration_id)
                migration_ids.add(migration_id)
        if not protocol_migration_ids:
            unsafe.append({"code": "COMPATIBILITY_CONTRACT_CHANGED_WITHOUT_REGISTERED_MIGRATION", "path": "component-compatibility.json"})
    if manifest_schema_break:
        unsafe.append({"code": "MANIFEST_SCHEMA_VERSION_CHANGED_WITHOUT_EXPLICIT_SCHEMA_MIGRATION", "path": "bootstrap-manifest.json"})

    if unsafe:
        classification = "INCOMPATIBLE_UNSAFE"
    elif protocol_changed or migration_ids:
        classification = "CONSUMER_PROTOCOL_SCHEMA_MIGRATION"
    elif managed_destinations:
        classification = "BOOTSTRAP_MANAGED_CONSUMER_FILES"
    elif reconciliation_engine_paths:
        classification = "CONSUMER_RECONCILIATION_ENGINE"
    else:
        classification = "GATEWAY_INTERNAL_ONLY"

    return {
        "schema_version": 1,
        "classification": classification,
        "consumer_update_required": classification in {
            "BOOTSTRAP_MANAGED_CONSUMER_FILES",
            "CONSUMER_PROTOCOL_SCHEMA_MIGRATION",
            "CONSUMER_RECONCILIATION_ENGINE",
        },
        "blocked": classification == "INCOMPATIBLE_UNSAFE",
        "baseline": {
            "version": baseline["version"],
            "tag": baseline["tag"],
            "release_commit": baseline["release_commit"],
            "functional_source_commit": baseline["functional_source_commit"],
            "descriptor_sha256": baseline["descriptor_sha256"],
            "release_manifest_sha256": baseline["release_manifest_sha256"],
            "archive_sha256": baseline["archive_sha256"],
        },
        "target": {
            "version": target["version"],
            "tag": target["tag"],
            "release_commit": target["release_commit"],
            "functional_source_commit": target["functional_source_commit"],
            "descriptor_sha256": target["descriptor_sha256"],
            "release_manifest_sha256": target["release_manifest_sha256"],
            "archive_sha256": target["archive_sha256"],
        },
        "changed_archive_paths": changed,
        "managed_destination_paths": sorted(managed_destinations),
        "migration_ids": sorted(migration_ids),
        "consumer_reconciliation_engine_paths": reconciliation_engine_paths,
        "internal_changed_paths": internal_paths,
        "diagnostics": unsafe,
    }


def verify_release(gh: GitHub, release: dict[str, Any]) -> dict[str, Any] | None:
    if release.get("draft") or release.get("prerelease") or not release.get("published_at"):
        return None
    tag = release.get("tag_name", "")
    if not tag.startswith("v"):
        return None
    version = tag[1:]
    semver(version)
    names = {
        "descriptor": DESCRIPTOR_NAME,
        "manifest": "release-manifest.json",
        "checksums": "SHA256SUMS",
        "archive": f"github-repository-bootstrap-{version}.zip",
    }
    found = {key: asset(release, name) for key, name in names.items()}
    # Older releases predate the descriptor protocol and are intentionally ignored.
    if found["descriptor"] is None:
        return None
    if any(found[key] is None for key in ("manifest", "checksums")):
        raise ReconcileError(f"{tag} has a compatibility descriptor but is missing release provenance assets")
    payloads = {key: gh.download(item["browser_download_url"]) for key, item in found.items()}
    for key, item in found.items():
        observed = sha256(payloads[key])
        declared = item.get("digest")
        if declared and declared != f"sha256:{observed}":
            raise ReconcileError(f"{tag} {names[key]} GitHub asset digest mismatch")
    checksums = payloads["checksums"].decode("utf-8")
    verify_release_checksums(found, payloads, names, checksums)
    gateway_child = qualify_gateway_child_for_release(payloads["archive"], version)
    if gateway_child is None:
        raise ReconcileError(f"{tag} has no qualified Gateway Child locator/Skill lock")
    impact_data = inspect_bootstrap_archive(payloads["archive"], version)
    descriptor = json.loads(payloads["descriptor"].decode("utf-8"))
    manifest = json.loads(payloads["manifest"].decode("utf-8"))
    tag_commit = resolve_tag_commit(gh, tag)
    required = {
        "descriptor_schema_version": 1,
        "component": "github-repository-bootstrap",
        "version": version,
        "channel": "stable",
        "tag": tag,
        "tag_commit": tag_commit,
    }
    for key, expected in required.items():
        if descriptor.get(key) != expected:
            raise ReconcileError(f"{tag} descriptor field {key} mismatch")
    functional = descriptor.get("functional_source_commit")
    if not isinstance(functional, str) or not SHA_RE.fullmatch(functional):
        raise ReconcileError(f"{tag} has an invalid functional_source_commit")
    if not isinstance(descriptor.get("manifest_schema_versions"), list) or not descriptor["manifest_schema_versions"]:
        raise ReconcileError(f"{tag} does not declare supported manifest schema versions")
    gateway = descriptor.get("gateway_compatibility", {})
    if gateway.get("channel") != "existing_consumer_template_update" or gateway.get("request_protocol") != "gateway-request:v1":
        raise ReconcileError(f"{tag} declares an unsupported Gateway compatibility channel")
    expected_operations = {"bootstrap.adoption.template_update_preview", "bootstrap.adoption.template_update_apply"}
    if set(gateway.get("operations", [])) != expected_operations:
        raise ReconcileError(f"{tag} declares unsupported Gateway operations")
    if gateway.get("status") != "PENDING_GATEWAY":
        raise ReconcileError(f"{tag} must not claim Gateway compatibility before Gateway independently verifies it")
    if descriptor.get("release_url") != release.get("html_url"):
        raise ReconcileError(f"{tag} descriptor release_url mismatch")
    if manifest.get("product") != "github-repository-bootstrap" or manifest.get("version") != version or manifest.get("tag") != tag or manifest.get("source_commit") != tag_commit:
        raise ReconcileError(f"{tag} release-manifest provenance mismatch")
    archive_records = [item for item in manifest.get("artifacts", []) if item.get("name") == names["archive"]]
    if len(archive_records) != 1 or archive_records[0].get("sha256") != sha256(payloads["archive"]):
        raise ReconcileError(f"{tag} source archive is not bound by release-manifest provenance")
    gh.api("GET", f"/repos/{BOOTSTRAP_REPOSITORY}/commits/{functional}")
    if not SHA_RE.fullmatch(tag_commit):
        raise ReconcileError(f"{tag} tag commit is malformed")
    return {
        "version": version,
        "tag": tag,
        "release_commit": tag_commit,
        "functional_source_commit": functional,
        "descriptor_sha256": sha256(payloads["descriptor"]),
        "release_manifest_sha256": sha256(payloads["manifest"]),
        "archive_sha256": sha256(payloads["archive"]),
        "manifest_schema_versions": descriptor["manifest_schema_versions"],
        "gateway_child": gateway_child,
        **impact_data,
    }


def discover(gh: GitHub) -> list[dict[str, Any]]:
    """Verify each published descriptor release independently.

    An invalid release is skippable only when a strictly newer descriptor-bearing
    stable release has been fully verified. An unorderable or newest invalid
    release remains a fail-closed condition.
    """
    releases = list(gh.pages(f"/repos/{BOOTSTRAP_REPOSITORY}/releases"))
    verified: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for release in releases:
        if release.get("draft") or release.get("prerelease") or not release.get("published_at"):
            continue
        if asset(release, DESCRIPTOR_NAME) is None:
            # Pre-descriptor historical releases are not candidates.
            continue

        tag_value = release.get("tag_name")
        tag = tag_value if isinstance(tag_value, str) else "<missing-tag>"
        if not isinstance(tag_value, str) or not tag_value.startswith("v"):
            rejected.append({
                "tag": tag,
                "version": None,
                "error": "descriptor-bearing release tag is not vMAJOR.MINOR.PATCH",
            })
            continue

        version = tag_value[1:]
        try:
            semver(version)
        except ReconcileError as error:
            rejected.append({
                "tag": tag,
                "version": None,
                "error": " ".join(str(error).split()),
            })
            continue

        try:
            result = verify_release(gh, release)
            if result is None:
                raise ReconcileError(
                    "descriptor-bearing release did not qualify for Gateway compatibility"
                )
            verified.append(result)
        except (ReconcileError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
            rejected.append({
                "tag": tag,
                "version": version,
                "error": " ".join(str(error).split()),
            })

    if rejected:
        unorderable = [item for item in rejected if item["version"] is None]
        newest_verified = max(
            (semver(item["version"]) for item in verified),
            default=None,
        )
        newest_rejected = max(
            (semver(item["version"]) for item in rejected if item["version"] is not None),
            default=None,
        )
        if unorderable or newest_verified is None or newest_rejected >= newest_verified:
            failed = unorderable[0] if unorderable else max(
                (item for item in rejected if item["version"] is not None),
                key=lambda item: semver(item["version"]),
            )
            raise ReconcileError(
                f"Newest published descriptor-bearing release {failed['tag']} "
                f"failed verification: {failed['error']}"
            )
        diagnostics = sorted(rejected, key=lambda item: semver(item["version"]))
    else:
        diagnostics = []

    verified.sort(key=lambda item: semver(item["version"]))
    for item in verified:
        item["skipped_release_diagnostics"] = diagnostics
    return verified

def format_skipped_release_diagnostics(diagnostics: list[dict[str, Any]]) -> str:
    if not diagnostics:
        return ""
    lines = [
        "## Superseded invalid Bootstrap releases skipped",
        "",
        "These immutable releases were rejected because a strictly newer stable release passed all provenance checks:",
    ]
    for item in diagnostics:
        version = item.get("version") or "unorderable"
        tag = item.get("tag") or "unknown tag"
        reason = " ".join(str(item.get("error") or "release failed qualification").split())
        lines.append(f"- **{tag}** (version **{version}**): {reason}")
    return "\n".join(lines)


def write_discovery_summary(diagnostics: list[dict[str, Any]]) -> None:
    rendered = format_skipped_release_diagnostics(diagnostics)
    if not rendered:
        return
    print(rendered)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write(rendered + "\n")
        except OSError as error:
            print(f"Could not append skipped-release diagnostics to the workflow summary: {error}", file=sys.stderr)


def build_compatibility_pr_body(release: dict[str, Any], issue_number: int) -> str:
    marker = (
        f"{MARKER_PREFIX}tag={release['tag']} "
        f"sha={release['release_commit']} "
        f"descriptor={release['descriptor_sha256']} -->"
    )
    sections = [
        marker,
        (
            "## Summary\n\n"
            f"- Advance existing-consumer Template Update and GH-021 self-adoption to verified Bootstrap {release['version']}.\n"
            "- Preserve previous immutable Template Update sources only for already-bound work.\n"
            "- Keep the immutable self-adoption engine and separate initial-adoption source pins unchanged.\n"
            "- Update executable pins, strict schemas, capability catalog, branch-enforcement and product documentation, and regression fixtures.\n"
            "- Do not bump Gateway VERSION or its product release; Bootstrap and Gateway release lifecycles remain independent."
        ),
        format_skipped_release_diagnostics(release.get("skipped_release_diagnostics", [])),
        (
            f"Closes #{issue_number}\n\n"
            f"Descriptor SHA-256: {release['descriptor_sha256']}\n"
            f"Tag commit: {release['release_commit']}\n"
            f"Functional source commit: {release['functional_source_commit']}"
        ),
    ]
    return "\n\n".join(section for section in sections if section)


def find_capability(catalog: dict[str, Any]) -> dict[str, Any]:
    for capability in catalog.get("capabilities", []):
        if capability.get("id") == "GH-021":
            return capability
    raise ReconcileError("GH-021 is missing from the capability catalog")


def update_compatibility_discriminator(node: Any, primary_source: str) -> None:
    """Keep the Template Update source discriminator aligned with primary and preview-only pins."""
    if isinstance(node, dict):
        properties = node.get("properties")
        if isinstance(properties, dict):
            source_schema = properties.get("source_commit")
            not_policy = source_schema.get("not") if isinstance(source_schema, dict) else None
            if isinstance(not_policy, dict) and "const" in not_policy:
                not_policy["const"] = primary_source
            elif isinstance(not_policy, dict) and isinstance(not_policy.get("enum"), list) and not_policy["enum"]:
                not_policy["enum"][0] = primary_source
        for value in node.values():
            update_compatibility_discriminator(value, primary_source)
    elif isinstance(node, list):
        for value in node:
            update_compatibility_discriminator(value, primary_source)


def render_updates(files: dict[str, str], releases: list[dict[str, Any]]) -> dict[str, str]:
    if not releases:
        return {}
    catalog = json.loads(files["docs/reference/gateway/github-app-capabilities.json"])
    capability = find_capability(catalog)
    template = capability["parameters"]["template_update"]
    self_adoption = capability["parameters"]["self_adoption"]
    current = template.get("release_version")
    old_functional_source = template.get("functional_source_commit")
    old_gateway_child = template.get("gateway_child")
    old_self_adoption_source = self_adoption["preview"]["values"]["source_commit"]
    if not isinstance(old_self_adoption_source, str) or not re.fullmatch(r"[0-9a-f]{40}", old_self_adoption_source):
        raise ReconcileError("GH-021 self-adoption source pin must be a full lowercase commit SHA")
    if not current:
        raise ReconcileError("GH-021 template_update.release_version must be initialized before automated reconciliation")
    current_version = semver(current)
    newer = [item for item in releases if semver(item["version"]) > current_version]
    if not newer:
        return {}
    newest = newer[-1]
    old_sha = template["preview"]["values"]["source_commit"]
    all_compat = list(dict.fromkeys([old_sha, old_self_adoption_source, *[item["release_commit"] for item in newer[:-1]], *template.get("accepted_source_commits", [])]))
    template["release_version"] = newest["version"]
    template["release_tag"] = newest["tag"]
    template["release_commit"] = newest["release_commit"]
    template["functional_source_commit"] = newest["functional_source_commit"]
    template["descriptor_sha256"] = newest["descriptor_sha256"]
    child = newest.get("gateway_child")
    if not isinstance(child, dict) or not isinstance(child.get("gateway_version"), str) or not re.fullmatch(r"[0-9a-f]{40}", str(child.get("gateway_ref") or "")):
        raise ReconcileError("Verified Bootstrap release has no qualified Gateway child pin")
    template["gateway_child"] = {"gateway_version": child["gateway_version"], "gateway_ref": child["gateway_ref"]}
    for mode in ("preview", "apply"):
        template[mode]["values"]["source_commit"] = newest["release_commit"]
    template["accepted_source_commits"] = [newest["release_commit"], *[sha for sha in all_compat if sha != newest["release_commit"]]]
    for mode in ("preview", "apply"):
        self_adoption[mode]["values"]["source_commit"] = newest["release_commit"]
    capability["parameters"]["apply"]["branch_enforcement"]["bootstrap_policy_source"]["commit"] = newest["release_commit"]

    schema = json.loads(files["schemas/gateway-request-v1.schema.json"])
    adoption = next(item for item in schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.adoption")
    variants = adoption["then"]["properties"]["params"]["oneOf"]
    self_adoption_schema = next(item for item in schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.self_adoption")
    self_adoption_variants = self_adoption_schema["then"]["properties"]["params"]["oneOf"]
    for operation in ("preview", "apply"):
        variant = next(item for item in self_adoption_variants if item.get("properties", {}).get("operation", {}).get("const") == operation)
        source = variant["properties"]["source_commit"]
        source["const"] = newest["release_commit"]
        source["default"] = newest["release_commit"]
        source["description"] = (
            f"Exact immutable Bootstrap v{newest['version']} release SHA {newest['release_commit']}, "
            "selected as the latest published prior source release for this self-adoption candidate."
        )
    for operation in ("template_update_preview", "template_update_apply"):
        variant = next(item for item in variants if item.get("properties", {}).get("operation", {}).get("const") == operation)
        source = variant["properties"]["source_commit"]
        enum = source.setdefault("enum", [])
        for sha in [newest["release_commit"], *all_compat]:
            if sha not in enum:
                enum.insert(0, sha)
        source["default"] = newest["release_commit"]
        update_compatibility_discriminator(variant, newest["release_commit"])
        source["description"] = (
            f"Exact approved immutable Bootstrap {newest['version']} release commit {newest['release_commit']} for new existing-consumer Template Update requests; "
            f"the release manifest binds functional source commit {newest['functional_source_commit']} and Gateway child v{child['gateway_version']} at {child['gateway_ref']}. "
            "Older immutable revisions are compatibility-only and require the exact existing PR binding for Preview or exact prior Preview bindings for Apply."
        )

    files["gateway/api_contract.py"] = update_api_contract(files["gateway/api_contract.py"], newest, all_compat)
    files["schemas/gateway-request-v1.schema.json"] = json.dumps(schema, indent=2) + "\n"
    files["docs/reference/gateway/github-app-capabilities.json"] = json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"
    files["docs/product/capabilities.md"] = update_product_catalog(
        files["docs/product/capabilities.md"], newest, old_sha, current, old_self_adoption_source
    )
    files["docs/reference/gateway/bootstrap-branch-enforcement.md"] = update_branch_enforcement_doc(
        files["docs/reference/gateway/bootstrap-branch-enforcement.md"], newest, old_sha, current
    )
    files["skills/github-agent-gateway/SKILL.md"] = update_skill(files["skills/github-agent-gateway/SKILL.md"], newest, old_sha, current)
    files[".github/agent-capabilities.md"] = update_human_catalog(
        files[".github/agent-capabilities.md"], newest, old_sha, current, old_self_adoption_source
    )
    files["tests/test_bootstrap_adoption_contract.py"] = update_test_contract(
        files["tests/test_bootstrap_adoption_contract.py"], newest, old_sha, all_compat
    )
    files["tests/test_bootstrap_self_adoption.py"] = update_self_adoption_test_contract(
        files["tests/test_bootstrap_self_adoption.py"], newest
    )
    files["tests/test_gateway_api_contract.py"] = re.sub(
        r'(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,\s*")[0-9a-f]{40}(")',
        rf'\g<1>{newest["release_commit"]}\g<2>',
        files["tests/test_gateway_api_contract.py"],
        count=1,
    )
    files["tests/test_gateway_api_contract.py"], self_source_count = re.subn(
        r'(self\.assertEqual\(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT,\s*")[0-9a-f]{40}("\))',
        rf'\g<1>{newest["release_commit"]}\g<2>',
        files["tests/test_gateway_api_contract.py"],
        count=1,
    )
    if self_source_count != 1 and f'self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, "{newest["release_commit"]}")' not in files["tests/test_gateway_api_contract.py"]:
        raise ReconcileError("Cannot update the current self-adoption source assertion in contract tests")
    source_assignment = f'source = "{old_self_adoption_source}"'
    if source_assignment in files["tests/test_gateway_api_contract.py"]:
        files["tests/test_gateway_api_contract.py"] = files["tests/test_gateway_api_contract.py"].replace(
            source_assignment, f'source = "{newest["release_commit"]}"', 1
        )
    elif f'source = "{newest["release_commit"]}"' not in files["tests/test_gateway_api_contract.py"]:
        raise ReconcileError("Cannot update the self-adoption request fixture source pin")
    if isinstance(old_functional_source, str):
        files["tests/test_gateway_api_contract.py"] = files["tests/test_gateway_api_contract.py"].replace(
            f'"{old_functional_source}"',
            f'"{newest["functional_source_commit"]}"',
        )
    if isinstance(old_gateway_child, dict):
        files["tests/test_gateway_api_contract.py"] = files["tests/test_gateway_api_contract.py"].replace(
            f"Gateway child version `{old_gateway_child['gateway_version']}`",
            f"Gateway child version `{child['gateway_version']}`",
        ).replace(old_gateway_child["gateway_ref"], child["gateway_ref"])
    files["tests/test_gateway_api_contract.py"], version_count = re.subn(
        r'("Bootstrap v)[0-9.]+(")',
        lambda match: f'{match.group(1)}{newest["version"]}{match.group(2)}',
        files["tests/test_gateway_api_contract.py"],
        count=1,
    )
    if version_count != 1:
        raise ReconcileError("Cannot update the current Bootstrap version assertion in contract tests")
    files["tests/test_gateway_api_contract.py"], selector_count = re.subn(
        r'if "Immutable Bootstrap v[0-9.]+ release commit" in line',
        f'if "Immutable Bootstrap v{newest["version"]} release commit" in line',
        files["tests/test_gateway_api_contract.py"],
        count=1,
    )
    if selector_count != 1:
        raise ReconcileError("Cannot update the current Bootstrap source selector in contract tests")
    files["tests/test_gateway_api_contract.py"] = update_gateway_api_test_contract(
        files["tests/test_gateway_api_contract.py"], newest, old_sha
    )
    files["tests/test_gateway_queue.py"] = update_queue_test_contract(
        files["tests/test_gateway_queue.py"], old_sha, newest["release_commit"]
    )
    # Bootstrap source compatibility is reconciled independently of Gateway product releases.
    return files


def update_api_contract(content: str, newest: dict[str, Any], compatibility: list[str]) -> str:
    self_pattern = r'BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT = "[0-9a-f]{40}"'
    self_replacement = f'BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT = "{newest["release_commit"]}"'
    updated, self_count = re.subn(self_pattern, self_replacement, content, count=1)
    if self_count != 1:
        raise ReconcileError("Cannot locate executable self-adoption primary source pin")
    self_comment_pattern = r"# Latest prior immutable Bootstrap v[0-9.]+ release used as the source for the next self-adoption candidate\."
    self_comment_replacement = (
        f"# Latest prior immutable Bootstrap v{newest['version']} release used as the source for the next self-adoption candidate."
    )
    updated, self_comment_count = re.subn(self_comment_pattern, self_comment_replacement, updated, count=1)
    if self_comment_count != 1:
        raise ReconcileError("Cannot locate executable self-adoption source provenance comment")
    content = updated
    pattern = r'BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT = "[0-9a-f]{40}"'
    replacement = f'BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT = "{newest["release_commit"]}"'
    updated, count = re.subn(pattern, replacement, content, count=1)
    if count != 1:
        raise ReconcileError("Cannot locate executable Template Update primary source pin")
    child = newest.get("gateway_child")
    if not isinstance(child, dict):
        raise ReconcileError("Verified Bootstrap release has no qualified Gateway child pin")
    comment_pattern = r"# Immutable Bootstrap v[0-9.]+ release commit; its manifest pins functional source [0-9a-f]{40} and Gateway child v[0-9.]+ at [0-9a-f]{40}\."
    comment_replacement = (
        f"# Immutable Bootstrap v{newest['version']} release commit; its manifest pins functional source "
        f"{newest['functional_source_commit']} and Gateway child v{child['gateway_version']} at {child['gateway_ref']}."
    )
    updated, comment_count = re.subn(comment_pattern, comment_replacement, updated, count=1)
    if comment_count != 1:
        raise ReconcileError("Cannot locate the executable Template Update source provenance comment")
    start = updated.index("BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS = frozenset({")
    end = updated.index("\n})", start)
    block = updated[start:end]
    for sha in compatibility:
        if sha == newest["release_commit"] or sha in block:
            continue
        block = block.replace(
            "    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,",
            f'    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,\n    "{sha}",',
            1,
        )
    return updated[:start] + block + updated[end:]


def update_skill(content: str, newest: dict[str, Any], old_sha: str, old_version: str) -> str:
    pattern = (
        r"The primary source is the immutable Bootstrap v?[0-9.]+ release commit [0-9a-f]{40}; "
        r"its release manifest pins component version [0-9.]+ to functional source commit [0-9a-f]{40}"
        r"(?: and Gateway child version [0-9.]+ at [0-9a-f]{40})?\."
        r"(?: Keep the previous Bootstrap v?[0-9.]+ release commit [0-9a-f]{40} compatibility-only\.)?"
    )
    child = newest.get("gateway_child")
    if not isinstance(child, dict):
        raise ReconcileError("Verified Bootstrap release has no qualified Gateway child pin")
    replacement = (
        f"The primary source is the immutable Bootstrap {newest['version']} release commit {newest['release_commit']}; "
        f"its release manifest pins component version {newest['version']} to functional source commit {newest['functional_source_commit']} "
        f"and Gateway child version {child['gateway_version']} at {child['gateway_ref']}. "
        f"Keep the previous Bootstrap {old_version} release commit {old_sha} compatibility-only."
    )
    updated, count = re.subn(pattern, replacement, content, count=1)
    if count != 1:
        raise ReconcileError("Cannot locate the GH-021 primary-source paragraph in the Skill")
    return updated


def update_human_catalog(content: str, newest: dict[str, Any], old_sha: str, old_version: str,
                         old_self_adoption_source: str) -> str:
    pattern = (
        r"Existing schema-v2 adopters use immutable Template Update release source `[0-9a-f]{40}` "
        r"\(Bootstrap v[0-9.]+; release manifest binds component version [0-9.]+ to functional source `[0-9a-f]{40}`"
        r"(?: and Gateway child v[0-9.]+ at `[0-9a-f]{40}`)?\);"
        r"(?: the previous Bootstrap v[0-9.]+ release (?:source|commit) `[0-9a-f]{40}` (?:is|remains) compatibility-only for already-bound work;)?"
    )
    child = newest.get("gateway_child")
    if not isinstance(child, dict):
        raise ReconcileError("Verified Bootstrap release has no qualified Gateway child pin")
    replacement = (
        f"Existing schema-v2 adopters use immutable Template Update release source `{newest['release_commit']}` "
        f"(Bootstrap v{newest['version']}; release manifest binds component version {newest['version']} "
        f"to functional source `{newest['functional_source_commit']}` and Gateway child v{child['gateway_version']} at `{child['gateway_ref']}`); "
        f"the previous Bootstrap v{old_version} release commit `{old_sha}` remains compatibility-only for already-bound work;"
    )
    updated, count = re.subn(pattern, replacement, content, count=1)
    if count != 1:
        raise ReconcileError("Cannot locate the existing-adopter Template Update source paragraph in the human catalog")
    tick = chr(96)
    old_branch_version = f"exact Bootstrap v{old_version} pattern"
    new_branch_version = f"exact Bootstrap v{newest['version']} pattern"
    if old_branch_version not in updated:
        raise ReconcileError("Cannot locate the human catalog branch-enforcement version")
    updated = updated.replace(old_branch_version, new_branch_version, 1)
    old_branch_commit = f"against pinned Bootstrap v{old_version} commit {tick}{old_sha}{tick}"
    new_branch_commit = f"against pinned Bootstrap v{newest['version']} commit {tick}{newest['release_commit']}{tick}"
    if old_branch_commit not in updated:
        raise ReconcileError("Cannot locate the human catalog branch-enforcement source")
    updated = updated.replace(old_branch_commit, new_branch_commit, 1)
    old_self_phrase = (
        f"the self-adoption prior-release source is the latest published Bootstrap v{old_version} "
        f"Release commit {tick}{old_self_adoption_source}{tick}"
    )
    new_self_phrase = (
        f"the self-adoption prior-release source is the latest published Bootstrap v{newest['version']} "
        f"Release commit {tick}{newest['release_commit']}{tick}"
    )
    if old_self_phrase not in updated:
        raise ReconcileError("Cannot locate the human catalog self-adoption source")
    updated = updated.replace(old_self_phrase, new_self_phrase, 1)
    old_self_request = (
        f"request {tick}source_commit{tick} must equal {tick}BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT{tick} "
        f"(Bootstrap v{old_version} Release commit {tick}{old_self_adoption_source}{tick})"
    )
    new_self_request = (
        f"request {tick}source_commit{tick} must equal {tick}BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT{tick} "
        f"(Bootstrap v{newest['version']} Release commit {tick}{newest['release_commit']}{tick})"
    )
    if old_self_request not in updated:
        raise ReconcileError("Cannot locate the human catalog self-adoption request source")
    updated = updated.replace(old_self_request, new_self_request, 1)
    return updated


def update_product_catalog(content: str, newest: dict[str, Any], old_sha: str, old_version: str,
                           old_self_adoption_source: str) -> str:
    lines = content.splitlines()
    matches = [index for index, line in enumerate(lines) if line.startswith("| GH-021 |")]
    if len(matches) != 1:
        raise ReconcileError("Cannot locate the unique GH-021 product summary row")
    index = matches[0]
    row = lines[index]
    pattern = (
        r"Current primary Template Update source is the immutable Bootstrap v[0-9.]+ "
        r"release commit `[0-9a-f]{40}`; its release manifest binds Bootstrap component version "
        r"`[0-9.]+` to functional source `[0-9a-f]{40}`"
        r"(?: and Gateway child version `[0-9.]+` at `[0-9a-f]{40}`)?"
        r"(?:; the previous Bootstrap v[0-9.]+ release commit `[0-9a-f]{40}` (?:is|remains) compatibility-only for already-bound work)?"
    )
    child = newest.get("gateway_child")
    if not isinstance(child, dict):
        raise ReconcileError("Verified Bootstrap release has no qualified Gateway child pin")
    replacement = (
        f"Current primary Template Update source is the immutable Bootstrap v{newest['version']} "
        f"release commit `{newest['release_commit']}`; its release manifest binds Bootstrap component version "
        f"`{newest['version']}` to functional source `{newest['functional_source_commit']}` "
        f"and Gateway child version `{child['gateway_version']}` at `{child['gateway_ref']}`; "
        f"the previous Bootstrap v{old_version} release commit `{old_sha}` remains compatibility-only for already-bound work"
    )
    updated, count = re.subn(pattern, replacement, row, count=1)
    if count != 1:
        raise ReconcileError("Cannot update the GH-021 product summary's primary Template Update provenance")
    lines[index] = updated
    tick = chr(96)
    self_matches = [i for i, line in enumerate(lines) if line.startswith(f"| {tick}bootstrap.self_adoption{tick} |")]
    if len(self_matches) != 1:
        raise ReconcileError("Cannot locate the unique self-adoption product capability row")
    self_index = self_matches[0]
    old_self_phrase = (
        f"source is pinned to the latest prior immutable Bootstrap v{old_version} Release SHA "
        f"{tick}{old_self_adoption_source}{tick}"
    )
    new_self_phrase = (
        f"source is pinned to the latest prior immutable Bootstrap v{newest['version']} Release SHA "
        f"{tick}{newest['release_commit']}{tick}"
    )
    if old_self_phrase not in lines[self_index]:
        raise ReconcileError("Cannot locate the self-adoption product source pin")
    lines[self_index] = lines[self_index].replace(old_self_phrase, new_self_phrase, 1)
    return "\n".join(lines) + "\n"



def update_branch_enforcement_doc(content: str, newest: dict[str, Any], old_sha: str, old_version: str) -> str:
    child = newest.get("gateway_child")
    if not isinstance(child, dict):
        raise ReconcileError("Verified Bootstrap release has no qualified Gateway child pin")
    updated = content.replace(f"v{old_version}", f"v{newest['version']}")
    tick = chr(96)
    release_marker = f"The policy is pinned to Bootstrap v{newest['version']} release commit {tick}{old_sha}{tick}"
    source_marker = f"The policy is pinned to Bootstrap v{newest['version']} source commit {tick}{old_sha}{tick}"
    marker = release_marker if release_marker in updated else source_marker
    new_sentence = (
        f"The policy is pinned to Bootstrap v{newest['version']} release commit {tick}{newest['release_commit']}{tick} "
        f"(functional source {tick}{newest['functional_source_commit']}{tick} and Gateway child v{child['gateway_version']} "
        f"at {tick}{child['gateway_ref']}{tick}), file {tick}scripts/github-repository-bootstrap/bootstrap.sh{tick}; "
        f"the previous Bootstrap v{old_version} release commit {tick}{old_sha}{tick} remains compatibility-only for already-bound work."
    )
    if marker not in updated:
        raise ReconcileError("Cannot locate the pinned Bootstrap branch-enforcement source paragraph")
    marker_index = updated.index(marker)
    line_start = updated.rfind("\n", 0, marker_index) + 1
    line_end = updated.find("\n", marker_index)
    if line_end < 0:
        line_end = len(updated)
    return updated[:line_start] + new_sentence + updated[line_end:]


def update_self_adoption_test_contract(content: str, newest: dict[str, Any]) -> str:
    pattern = r'(self\.assertEqual\(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT,\s*")[0-9a-f]{40}("\))'
    updated, count = re.subn(pattern, rf'\g<1>{newest["release_commit"]}\g<2>', content, count=1)
    expected = f'self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, "{newest["release_commit"]}")'
    if count != 1 and expected not in updated:
        raise ReconcileError("Cannot update the pinned self-adoption source assertion")
    import_old = "BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_SOURCE_REPOSITORY"
    import_new = "BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, BOOTSTRAP_SOURCE_REPOSITORY"
    if import_old in updated:
        updated = updated.replace(import_old, import_new, 1)
    equality = "        self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)"
    if equality not in updated:
        if expected not in updated:
            raise ReconcileError("Cannot locate self-adoption source assertion for release alignment")
        updated = updated.replace(expected, expected + "\n" + equality, 1)
    return updated


def update_gateway_api_test_contract(content: str, newest: dict[str, Any], old_sha: str) -> str:
    start = content.find("    def test_gh021_product_summary_and_source_comment_match_primary_pin")
    end = content.find("\n    def ", start + 1)
    if start < 0 or end < 0:
        raise ReconcileError("Cannot locate the GH-021 product-summary regression test")
    section = content[start:end]
    marker = (
        "        self.assertEqual(\n"
        "            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,\n"
        "            \""
    )
    if marker not in section:
        raise ReconcileError("Cannot locate the primary Template Update source assertion")
    source_start = section.index(marker) + len(marker)
    source_end = section.index("\",\n        )", source_start)
    section = section[:source_start] + newest["release_commit"] + section[source_end:]
    equal = (
        "        self.assertEqual(\n"
        "            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,\n"
        "            BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT,\n"
        "        )"
    )
    not_equal = equal.replace("assertEqual", "assertNotEqual", 1)
    if not_equal in section:
        section = section.replace(not_equal, equal, 1)
    elif equal not in section:
        raise ReconcileError("Cannot align the current self-adoption and Template Update release pins")
    section = re.sub(
        r'"Bootstrap v[0-9.]+"',
        f'"Bootstrap v{newest["version"]}"',
        section,
        count=1,
    )
    child = newest["gateway_child"]
    section = re.sub(
        r'("gateway_version": ")[0-9.]+(")',
        lambda match: match.group(1) + child["gateway_version"] + match.group(2),
        section,
        count=1,
    )
    section = re.sub(
        r'("gateway_ref": ")[0-9a-f]{40}(")',
        lambda match: match.group(1) + child["gateway_ref"] + match.group(2),
        section,
        count=1,
    )
    compat_anchor = (
        "        self.assertIn(\n"
        "            \"7851d6633de8749b8567cd02bcc12e2fa36025fd\",\n"
        "            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,\n"
        "        )"
    )
    compat_addition = compat_anchor + (
        "\n        self.assertIn(\n"
        f'            "{old_sha}",\n'
        "            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,\n"
        "        )"
    )
    if f'"{old_sha}"' not in section:
        if compat_anchor not in section:
            raise ReconcileError("Cannot locate the Template Update compatibility assertion")
        section = section.replace(compat_anchor, compat_addition, 1)
    child_anchor = (
        f'        self.assertEqual(capability["parameters"]["template_update"]["gateway_child"], {{\n'
        f'            "gateway_version": "{child["gateway_version"]}",\n'
        f'            "gateway_ref": "{child["gateway_ref"]}",\n'
        "        })"
    )
    doc_addition = child_anchor + (
        "\n        branch_doc = (root / \"docs/reference/gateway/bootstrap-branch-enforcement.md\").read_text(encoding=\"utf-8\")"
        "\n        self.assertIn(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, branch_doc)"
        "\n        self.assertIn(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, branch_doc)"
    )
    if "branch_doc = (root /" not in section:
        if child_anchor not in section:
            raise ReconcileError("Cannot locate the Gateway child assertion for branch-enforcement documentation coverage")
        section = section.replace(child_anchor, doc_addition, 1)
    return content[:start] + section + content[end:]


def update_test_contract(content: str, newest: dict[str, Any], old_sha: str,
                         compatibility_sources: list[str]) -> str:
    source_assertion = re.compile(
        r'(self\.assertEqual\(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,\s*")[0-9a-f]{40}(")'
    )
    updated, source_count = source_assertion.subn(
        rf'\g<1>{newest["release_commit"]}\g<2>',
        content,
        count=1,
    )
    if source_count != 1 and f'self.assertEqual(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, "{newest["release_commit"]}")' not in content:
        raise ReconcileError("Cannot update or verify the Template Update source assertion in contract tests")
    updated, source_alignment_count = re.subn(
        r"assertNotEqual\(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT\)",
        "assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)",
        updated,
        count=1,
    )
    if source_alignment_count != 1 and "assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)" not in updated:
        raise ReconcileError("Cannot align self-adoption and Template Update source pins in contract tests")
    for pattern in (
        r'(self\.assertEqual\(enforcement\["bootstrap_policy_source"\]\["commit"\],\s*")[0-9a-f]{40}("\))',
        r'(self\.assertEqual\(SELF_SOURCE,\s*")[0-9a-f]{40}("\))',
        r'(self\.assertEqual\(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT,\s*")[0-9a-f]{40}("\))',
    ):
        updated, pin_count = re.subn(pattern, rf'\g<1>{newest["release_commit"]}\g<2>', updated, count=1)
        if pin_count != 1 and f'"{newest["release_commit"]}"' not in updated:
            raise ReconcileError("Cannot update a pinned self-adoption or branch-enforcement test assertion")
    tick = chr(96)
    catalog_source_pattern = (
        r"Bootstrap v[0-9.]+ Release commit " + re.escape(tick) + r"\{SELF_SOURCE\}" + re.escape(tick)
    )
    catalog_source_replacement = f"Bootstrap v{newest['version']} Release commit {tick}{{SELF_SOURCE}}{tick}"
    updated, catalog_source_count = re.subn(catalog_source_pattern, catalog_source_replacement, updated, count=1)
    if catalog_source_count != 1 and catalog_source_replacement not in updated:
        raise ReconcileError("Cannot update the self-adoption source version assertion in contract tests")
    initial_source = re.search(
        r'assertEqual\(BOOTSTRAP_SOURCE_COMMIT, "([0-9a-f]{40})"\)',
        updated,
    )
    if initial_source is None:
        raise ReconcileError("Cannot locate the independent initial-adoption source pin in contract tests")
    # The raw schema count includes self-adoption fields, plus initial-adoption fields when they share the primary release commit.
    expected_schema_count = 15 if newest["release_commit"] == initial_source.group(1) else 13
    updated, count = re.subn(
        r"(schema_text\.count\(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT\), )\d+(\))",
        rf"\g<1>{expected_schema_count}\g<2>",
        updated,
        count=1,
    )
    if count != 1 and f"schema_text.count(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT), {expected_schema_count})" not in updated:
        raise ReconcileError("Cannot update the independent Template Update schema pin count")
    start = updated.find("expected_sources = [")
    if start < 0:
        raise ReconcileError("Cannot locate the expected Template Update source list")
    end = updated.find("]", start)
    if end < 0:
        raise ReconcileError("Malformed expected Template Update source list")
    expected = [newest["release_commit"], *[sha for sha in compatibility_sources if sha != newest["release_commit"]]]
    rendered = "expected_sources = " + json.dumps(list(dict.fromkeys(expected)), indent=4)
    updated = updated[:start] + rendered + updated[end + 1:]
    selector_pattern = r'if "Immutable Bootstrap v[0-9.]+ release commit" in line'
    if re.search(selector_pattern, updated):
        updated, selector_count = re.subn(
            selector_pattern,
            f'if "Immutable Bootstrap v{newest["version"]} release commit" in line',
            updated,
            count=1,
        )
        if selector_count != 1:
            raise ReconcileError("Cannot update the primary-source selector in contract tests")
    return updated

def update_queue_test_contract(content: str, old_sha: str, new_sha: str) -> str:
    updated, count = re.subn(
        r'("source_commit"\s*:\s*")[0-9a-f]{40}(")',
        rf"\g<1>{new_sha}\g<2>",
        content,
        count=1,
    )
    if count == 1 or new_sha in content:
        return updated if count == 1 else content
    raise ReconcileError("Cannot locate the queue Preview fixture source pin")


def bump_patch(content: str) -> str:
    version = content.strip()
    major, minor, patch = semver(version)
    return f"{major}.{minor}.{patch + 1}\n"


def set_json_value(content: str, key: str, value: str) -> str:
    data = json.loads(content)
    data[key] = value
    return json.dumps(data, indent=2) + "\n"


def update_changelog(content: str, gateway_version: str, release: dict[str, Any]) -> str:
    heading = "## [Unreleased]"
    if heading not in content:
        raise ReconcileError("CHANGELOG.md has no Unreleased heading")
    section = (
        f"## [{gateway_version}] - {date.today().isoformat()}\n\n"
        "### Fixed\n"
        f"- Reconcile existing-consumer Template Update and GH-021 self-adoption to Bootstrap {release['version']} from its verified release descriptor; preserve older Template Update sources only for bound compatibility.\n\n"
    )
    return content.replace(heading, heading + "\n\n" + section.rstrip() + "\n", 1)


def create_or_reuse_issue(gh: GitHub, release: dict[str, Any]) -> dict[str, Any]:
    marker = f"{MARKER_PREFIX}tag={release['tag']} sha={release['release_commit']} descriptor={release['descriptor_sha256']} -->"
    query = urllib.parse.quote(f"repo:{GATEWAY_REPOSITORY} is:issue {marker}")
    found = gh.api("GET", f"/search/issues?q={query}&per_page=100")
    for item in found.get("items", []):
        if marker in item.get("body", ""):
            return item
    return gh.api("POST", f"/repos/{GATEWAY_REPOSITORY}/issues", {
        "title": f"fix(bootstrap): reconcile Bootstrap source pins v{release['version'].replace('.', '-')}",
        "body": marker + "\n\nAutomatically generated from the verified public Bootstrap release descriptor. Advance both existing-consumer Template Update and GH-021 self-adoption to the latest immutable release, retain the previous Template Update source only for already-bound compatibility, and keep the self-adoption engine plus initial-adoption source pins independent.",
    })


def create_or_reuse_branch(gh: GitHub, branch: str):
    try:
        return gh.api("GET", f"/repos/{GATEWAY_REPOSITORY}/git/ref/heads/{urllib.parse.quote(branch, safe='/')}")
    except ReconcileError as error:
        if "returned 404" not in str(error):
            raise
    main = gh.api("GET", f"/repos/{GATEWAY_REPOSITORY}/git/ref/heads/main")
    return gh.api("POST", f"/repos/{GATEWAY_REPOSITORY}/git/refs", {
        "ref": f"refs/heads/{branch}",
        "sha": main["object"]["sha"],
    })


def changed_files(original: dict[str, str], rendered: dict[str, str]) -> dict[str, str]:
    """Return generated files that differ from the immutable pre-render snapshot."""
    return {
        path: content
        for path, content in rendered.items()
        if content != original[path]
    }


def find_open_compatibility_pr(gh: GitHub, release: dict[str, Any]) -> str | None:
    """Reuse an open PR for this exact release; defer auto-merge until declared PR dependencies merge."""
    marker = (
        f"{MARKER_PREFIX}tag={release['tag']} "
        f"sha={release['release_commit']} "
        f"descriptor={release['descriptor_sha256']} -->"
    )
    pulls = gh.api(
        "GET",
        f"/repos/{GATEWAY_REPOSITORY}/pulls?state=open&base=main&per_page=100",
    )
    for pull in pulls:
        body = pull.get("body") or ""
        if marker not in body:
            continue
        dependencies = re.findall(r"(?m)^\s*Depends on #(\d+)\s*$", body)
        for dependency_number in dependencies:
            dependency = gh.api("GET", f"/repos/{GATEWAY_REPOSITORY}/pulls/{dependency_number}")
            if not dependency.get("merged_at"):
                return ""
        url = pull.get("html_url")
        if isinstance(url, str) and url.startswith("https://github.com/"):
            return url
    return None

def reconcile(gh: GitHub, release: dict[str, Any], verified_releases: list[dict[str, Any]] | None = None) -> str:
    replacement = find_open_compatibility_pr(gh, release)
    if replacement is not None:
        return replacement
    issue = create_or_reuse_issue(gh, release)
    issue_number = issue["number"]
    branch = f"fix/issue-{issue_number}"
    pulls = gh.api("GET", f"/repos/{GATEWAY_REPOSITORY}/pulls?state=all&head={urllib.parse.quote(GATEWAY_REPOSITORY.split('/')[0] + ':' + branch)}&base=main&per_page=100")
    for pull in pulls:
        if pull.get("merged_at"):
            return ""
        if pull.get("state") == "open":
            return pull["html_url"]
        if pull.get("state") == "closed":
            reopened = gh.api("PATCH", f"/repos/{GATEWAY_REPOSITORY}/pulls/{pull['number']}", {"state": "open"})
            return reopened["html_url"]
    create_or_reuse_branch(gh, branch)
    paths = [
        "gateway/api_contract.py",
        "schemas/gateway-request-v1.schema.json",
        "docs/reference/gateway/github-app-capabilities.json",
        "docs/product/capabilities.md",
        "docs/reference/gateway/bootstrap-branch-enforcement.md",
        "skills/github-agent-gateway/SKILL.md",
        ".github/agent-capabilities.md",
        "tests/test_bootstrap_adoption_contract.py",
        "tests/test_bootstrap_self_adoption.py",
        "tests/test_gateway_api_contract.py",
        "tests/test_gateway_queue.py",
    ]
    files = {}
    main_shas = {}
    for path in paths:
        files[path], main_shas[path] = gh.get_file(path, "main")
    original_files = dict(files)
    rendered = render_updates(files, verified_releases if verified_releases is not None else discover(gh))
    if not rendered:
        return ""
    changed = changed_files(original_files, rendered)
    if not changed:
        return ""
    for path, content in changed.items():
        branch_content, branch_sha = gh.get_file(path, branch)
        if branch_content != content:
            gh.put_file(path, branch, content, branch_sha, "fix(bootstrap): reconcile verified Bootstrap source pins")
    pr = gh.api("POST", f"/repos/{GATEWAY_REPOSITORY}/pulls", {
        "title": f"fix(bootstrap): reconcile Bootstrap source pins v{release['version'].replace('.', '-')}",
        "head": branch,
        "base": "main",
        "body": build_compatibility_pr_body(release, issue_number),
    })
    return pr["html_url"]


def main() -> int:
    bootstrap_read_token = os.environ.get("BOOTSTRAP_GITHUB_TOKEN")
    gateway_write_token = os.environ.get("GATEWAY_GITHUB_TOKEN")
    try:
        gh = GitHub(bootstrap_read_token or "", gateway_write_token or "")
        releases = discover(gh)
        diagnostics = releases[-1].get("skipped_release_diagnostics", []) if releases else []
        write_discovery_summary(diagnostics)
        if not releases:
            print("No Bootstrap release with a verified compatibility descriptor is available.")
            return 0
        # The catalog stores the current immutable primary and version; do not infer from Git tags.
        catalog_text, _ = gh.get_file("docs/reference/gateway/github-app-capabilities.json", "main")
        catalog = json.loads(catalog_text)
        template = find_capability(catalog)["parameters"]["template_update"]
        current = template.get("release_version")
        if not current:
            raise ReconcileError("GH-021 template_update.release_version is not initialized")
        candidates = [item for item in releases if semver(item["version"]) > semver(current)]
        if not candidates:
            print(f"Gateway already advertises Bootstrap {current}; no update is required.")
            return 0
        latest = candidates[-1]
        url = reconcile(gh, latest, releases)
        if url:
            output = os.environ.get("GITHUB_OUTPUT")
            if output:
                with open(output, "a", encoding="utf-8") as handle:
                    handle.write(f"pull_request_url={url}\n")
            print(f"Compatibility PR: {url}")
        else:
            print("No compatibility change was necessary.")
        return 0
    except (ReconcileError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"Bootstrap compatibility reconciliation failed closed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
