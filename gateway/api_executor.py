"""Bounded GitHub App API executor for the Gateway Issue Inbox.

Only operations declared in api_contract.OPERATIONS are executable. The API host,
headers, methods, and GraphQL documents are selected by this module, never by callers.
"""
from __future__ import annotations

import ast
import base64
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
from types import SimpleNamespace

from .api_contract import GatewayRequest, TaskError, release_bundle_idempotency_key, release_workflow_idempotency_key
from .branch_policy import (
    BranchPolicyError,
    is_target_branch_policy_repository,
    verify_target_branch_policy_source,
)
from .api_usage import record_api_request
from .rate_limit import is_rate_limit_response, is_secondary_rate_limit_response
from .release_retry import ReleaseRetryValidationError, verify_release_retry_predecessor

API = "https://api.github.com"
UPLOAD_API = "https://uploads.github.com"
API_VERSION = "2022-11-28"
ACTIONS_POLICIES_API_VERSION = "2026-03-10"
MAX_RESPONSE = 1_000_000
MAX_TREE_RESPONSE = 8_000_000
TIMEOUT = 25
MAX_PAGES = 10
MAX_GRAPHQL_RESULT_BYTES = 4_000_000
MAX_BRANCH_DELETE_CHANGED_PATHS = 300
MAX_BRANCH_DELETE_TREE_LOOKUPS = 200
MAX_BRANCH_DELETE_PATH_DEPTH = 32


def _decode_github_blob_content(content: str) -> bytes:
    """Decode GitHub's base64 blob field, allowing its documented line wrapping."""
    if not isinstance(content, str):
        raise ValueError("GitHub blob content must be a base64 string")
    normalized = "".join(char for char in content if char not in " \t\r\n\v\f")
    return base64.b64decode(normalized, validate=True)


def _is_ordered_line_subset(candidate: bytes, containing: bytes) -> bool:
    """Return whether every exact candidate line remains, in order, in containing text."""
    try:
        candidate_lines = candidate.decode("utf-8").splitlines(keepends=True)
        containing_lines = containing.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return False
    if not candidate_lines:
        return True
    index = 0
    for line in containing_lines:
        if line == candidate_lines[index]:
            index += 1
            if index == len(candidate_lines):
                return True
    return False
MACHINE_STATE_INDEX_LABELS = frozenset({"bootstrap:state", "gateway:state"})


def _graphql_rate_limit_cost(payload: Any) -> int | None:
    """Extract only the numeric cost signal from a successful GraphQL response."""
    if not isinstance(payload, dict):
        return None
    extensions = payload.get("extensions")
    if isinstance(extensions, dict):
        cost_metadata = extensions.get("cost")
        if isinstance(cost_metadata, dict):
            actual_cost = cost_metadata.get("actualQueryCost")
            if type(actual_cost) is int and 0 < actual_cost <= 1_000_000:
                return actual_cost
    data = payload.get("data")
    if isinstance(data, dict):
        rate_limit = data.get("rateLimit")
        if isinstance(rate_limit, dict):
            cost = rate_limit.get("cost")
            if type(cost) is int and 0 < cost <= 1_000_000:
                return cost
    return None


def _is_mutation_request(method: str, path: str, payload: Any) -> bool:
    method_upper = method.upper()
    if method_upper in {"GET", "HEAD", "OPTIONS"}:
        return False
    if path.rstrip("/") == "/graphql":
        query = payload.get("query") if isinstance(payload, dict) else None
        return isinstance(query, str) and re.match(r"^\s*mutation\b", query) is not None
    return True


def _is_machine_state_index_issue(issue: dict[str, Any]) -> bool:
    """Ignore only known bot-authored pending-work indexes, never ordinary bot Issues."""
    if not isinstance(issue, dict):
        return False
    author = issue.get("user") or {}
    if not isinstance(author, dict) or author.get("login") != "github-actions[bot]":
        return False
    labels = {
        str(label.get("name") or "").casefold()
        for label in (issue.get("labels") or [])
        if isinstance(label, dict)
    }
    return bool(labels & MACHINE_STATE_INDEX_LABELS)



def _safe_github_validation_message(status: int, raw_message: str) -> str:
    """Extract bounded, non-secret authorization and validation diagnostics from GitHub JSON."""
    if status not in {403, 422} or not isinstance(raw_message, str):
        return ""
    try:
        payload = json.loads(raw_message)
    except (TypeError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    parts: list[str] = []
    top_message = payload.get("message")
    if isinstance(top_message, str) and top_message.strip():
        parts.append(top_message.strip())
    errors = payload.get("errors")
    if isinstance(errors, list):
        for item in errors[:3]:
            if not isinstance(item, dict):
                continue
            field = item.get("field")
            code = item.get("code")
            message = item.get("message")
            detail = ":".join(str(value).strip() for value in (field, code, message)
                              if isinstance(value, (str, int)) and str(value).strip())
            if detail:
                parts.append(detail)
    diagnostic = " | ".join(parts)
    diagnostic = re.sub(r"-----BEGIN [^-]+ PRIVATE KEY-----.*?-----END [^-]+ PRIVATE KEY-----",
                        "[REDACTED PRIVATE KEY]", diagnostic, flags=re.DOTALL | re.IGNORECASE)
    diagnostic = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [REDACTED]", diagnostic)
    diagnostic = re.sub(r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b",
                        "[REDACTED TOKEN]", diagnostic)
    diagnostic = re.sub(r"[\r\n\t]+", " ", diagnostic)
    diagnostic = re.sub(r"[^A-Za-z0-9_.:/()' -]", " ", diagnostic)
    diagnostic = re.sub(r"\s+", " ", diagnostic).strip()
    return diagnostic[:200]


class _GitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or parsed.netloc not in {"api.github.com", "uploads.github.com"}:
            raise TaskError("GitHub API attempted to redirect outside the fixed GitHub API hosts")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

class GitHubAPIError(RuntimeError):
    def __init__(self, status: int, message: str, headers: Any = None, *, retry_safe: bool = False):
        super().__init__(f"GitHub API {status}: {message[:800]}")
        self.status = status
        self.headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        self.retry_after = self.headers.get("retry-after")
        self.rate_limit_remaining = self.headers.get("x-ratelimit-remaining")
        self.rate_limit_reset = self.headers.get("x-ratelimit-reset")
        self.stage: str | None = None
        self.retry_safe = bool(retry_safe)
        self.rate_limited = is_rate_limit_response(status, self.headers, message)
        self.secondary_rate_limited = is_secondary_rate_limit_response(status, self.headers, message)
        self.safe_message = _safe_github_validation_message(status, message)
        self.request_id = self.headers.get("x-github-request-id", "")[:100]


class GitHubResponseTooLarge(TaskError):
    """A bounded GitHub API read exceeded its configured response cap."""

    def __init__(self, method: str, path: str, limit_bytes: int, actual_bytes: int):
        self.method = method.upper()
        self.path = path
        self.limit_bytes = limit_bytes
        self.actual_bytes = actual_bytes
        limit_label = "8 MB" if limit_bytes == MAX_TREE_RESPONSE else "1 MB"
        super().__init__(
            f"GitHub API response for {self.method} {path} exceeds the {limit_label} limit "
            f"(at least {actual_bytes} bytes)",
            code="PREFLIGHT_RESPONSE_TOO_LARGE",
        )


def _call_with_stage(client: Any, stage: str, callback: Any, *args: Any, **kwargs: Any) -> Any:
    """Attach a fixed, non-sensitive stage to a GitHub API or bounded-response failure."""
    try:
        return callback(*args, **kwargs)
    except (GitHubAPIError, GitHubResponseTooLarge) as exc:
        exc.stage = stage
        raise

def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

def _pagination_path_is_allowed(next_url: str, original_path: str, expected_repository_id: int | None) -> bool:
    parsed = urllib.parse.urlparse(next_url)
    if parsed.scheme != "https" or parsed.netloc != "api.github.com":
        return False
    original = urllib.parse.urlparse(original_path).path
    parts = original.split("/")
    if len(parts) < 5 or parts[1] != "repos" or not parts[2] or not parts[3]:
        return False
    repo_prefix = "/repos/" + parts[2] + "/" + parts[3]
    suffix = original[len(repo_prefix):]
    if not suffix.startswith("/"):
        return False
    if parsed.path == original:
        return True
    if type(expected_repository_id) is int and expected_repository_id > 0:
        return parsed.path == f"/repositories/{expected_repository_id}{suffix}"
    return False


def _verify_ref_absent(client: "GitHubClient", path: str, resource_label: str, stage: str = "read_after_delete") -> None:
    """Verify a deleted Git ref with bounded GET-only retries for eventual consistency."""
    for attempt in range(4):
        try:
            _call_with_stage(client, stage, client.get, path)
        except GitHubAPIError as exc:
            if exc.status == 404:
                return
            raise
        if attempt < 3:
            time.sleep(0.5)
    raise TaskError(f"{resource_label} still exists after deletion verification window")


class GitHubClient:
    def __init__(self, token: str, *, credential_kind: str = "installation"):
        if not token or "\n" in token or "\r" in token:
            raise TaskError("missing or invalid GitHub App token")
        self.token = token
        self.credential_kind = credential_kind
        self.expected_repository_id: int | None = None
        self.mutation_succeeded = False
        self.mutation_evidence: list[dict[str, Any]] = []
        self._pending_mutation_index: int | None = None
        self._last_response_metadata: dict[str, Any] = {}

    def request(self, method: str, path: str, payload: Any = None, *, host: str = API,
                content_type: str = "application/json", raw: bytes | None = None,
                retryable: bool | None = None, api_version: str | None = None) -> tuple[Any, dict[str, str]]:
        method_upper = method.upper()
        if not _is_mutation_request(method_upper, path, payload):
            try:
                result = self._request(method, path, payload, host=host, content_type=content_type, raw=raw, retryable=retryable, api_version=api_version)
            except Exception as exc:
                self._record_readback(method_upper, path, exc)
                raise
            self._record_readback(method_upper, path, None)
            return result
        request_bytes = raw if raw is not None else (None if payload is None else _json_bytes(payload))
        if len(self.mutation_evidence) >= 64:
            if self.mutation_evidence:
                last = self.mutation_evidence[-1]
                last["additional_mutations_omitted"] = int(last.get("additional_mutations_omitted", 0)) + 1
            return self._request(method, path, payload, host=host, content_type=content_type, raw=raw, retryable=retryable)
        entry = {
            "sequence": len(self.mutation_evidence) + 1,
            "method": method_upper,
            "path": path[:500],
            "request_sha256": hashlib.sha256(request_bytes or b"").hexdigest(),
            "outcome": "in_flight",
            "accepted": None,
            "http_status": None,
            "response_sha256": "",
            "elapsed_ms": None,
            "retry_safe": False,
            "error_type": "",
            "readbacks": [],
        }
        self.mutation_evidence.append(entry)
        self._pending_mutation_index = len(self.mutation_evidence) - 1
        self._persist_journal_event("mutation_started", entry)
        try:
            result = self._request(method, path, payload, host=host, content_type=content_type, raw=raw, retryable=retryable)
        except Exception as exc:
            self._finish_mutation(entry, exc)
            raise
        self._finish_mutation(entry, None)
        return result

    def _finish_mutation(self, entry: dict[str, Any], error: Exception | None) -> None:
        metadata = self._last_response_metadata
        status = metadata.get("http_status")
        entry["http_status"] = status
        entry["response_sha256"] = metadata.get("response_sha256", "")
        entry["elapsed_ms"] = metadata.get("elapsed_ms")
        if error is None:
            entry["outcome"] = "accepted"
            entry["accepted"] = True
            self.mutation_succeeded = True
            self._persist_journal_event("mutation_finished", entry)
            return
        entry["error_type"] = type(error).__name__
        entry["retry_safe"] = bool(getattr(error, "retry_safe", False)) or (entry["method"] in {"PUT", "DELETE"} and not self.mutation_succeeded)
        if isinstance(status, int) and 200 <= status < 300:
            entry["outcome"] = "accepted_unreadable"
            entry["accepted"] = True
            self.mutation_succeeded = True
        elif isinstance(status, int) and 400 <= status < 500:
            entry["outcome"] = "rejected"
            entry["accepted"] = False
        elif status is not None:
            entry["outcome"] = "unconfirmed_upstream_error"
            entry["accepted"] = None
        elif isinstance(error, TaskError):
            entry["outcome"] = "rejected_before_send"
            entry["accepted"] = False
        else:
            entry["outcome"] = "unconfirmed_transport_error"
            entry["accepted"] = None
        self._persist_journal_event("mutation_finished", entry)

    def annotate_last_mutation(self, *, error_code: str, error_count: int = 0) -> None:
        if self._pending_mutation_index is None:
            return
        entry = self.mutation_evidence[self._pending_mutation_index]
        entry["outcome"] = "unconfirmed_graphql_errors"
        entry["accepted"] = None
        entry["error_code"] = error_code[:80]
        entry["error_count"] = max(0, min(int(error_count), 100))
        self._persist_journal_event("graphql_errors", entry)

    def _record_readback(self, method: str, path: str, error: Exception | None) -> None:
        if self._pending_mutation_index is None:
            return
        entry = self.mutation_evidence[self._pending_mutation_index]
        readbacks = entry["readbacks"]
        if len(readbacks) >= 12:
            entry["readbacks_truncated"] = True
            return
        metadata = self._last_response_metadata
        status = metadata.get("http_status")
        readbacks.append({
            "method": method,
            "path": path[:500],
            "http_status": status,
            "response_sha256": metadata.get("response_sha256", ""),
            "elapsed_ms": metadata.get("elapsed_ms"),
            "observation": "read" if error is None else "not_found" if status == 404 else "read_failed",
            "error_type": "" if error is None else type(error).__name__,
        })
        self._persist_journal_event("readback_recorded", entry)

    def _persist_journal_event(self, event: str, entry: dict[str, Any]) -> None:
        path = os.environ.get("GATEWAY_EXECUTION_JOURNAL_PATH")
        if not path:
            return
        context = {
            "request_id": os.environ.get("GATEWAY_REQUEST_ID", "")[:128],
            "request_digest": os.environ.get("GATEWAY_REQUEST_DIGEST", "")[:64],
            "repository": os.environ.get("GATEWAY_TARGET_REPOSITORY", "")[:256],
            "operation": os.environ.get("GATEWAY_OPERATION", "")[:128],
            "idempotency_key": os.environ.get("GATEWAY_IDEMPOTENCY_KEY", "")[:256],
            "source_issue_number": os.environ.get("GATEWAY_SOURCE_ISSUE_NUMBER", "")[:32],
            "run_id": os.environ.get("GATEWAY_CURRENT_RUN_ID", "")[:32],
        }
        record = {
            "schema_version": 1,
            "event": event,
            "timestamp_ns": time.time_ns(),
            "step_id": f"{context['request_id']}:{entry.get('sequence', 0)}:{str(entry.get('request_sha256', ''))[:12]}",
            **context,
            "mutation": entry,
        }
        try:
            encoded = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                payload = (encoded + "\n").encode("utf-8")
                if os.write(descriptor, payload) != len(payload):
                    raise OSError("short mutation journal write")
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except (OSError, TypeError, ValueError):
            entry["journal_persist_error"] = True

    def record_semantic_verification(
        self, mutation_path: str, readback_path: str, fields: list[str], readback: dict[str, Any]
    ) -> str:
        entry = next((item for item in reversed(self.mutation_evidence)
                      if item.get("path") == mutation_path
                      and item.get("outcome") in {"accepted", "accepted_unreadable"}), None)
        if entry is None or not fields or any(not isinstance(field, str) or not field for field in fields):
            raise TaskError("semantic verification is not bound to an accepted mutation")
        observations = [item for item in entry.get("readbacks", [])
                        if item.get("path") == readback_path and item.get("method") == "GET"
                        and (
                            (item.get("http_status") == 200 and item.get("observation") == "read")
                            or (fields == ["deleted"] and item.get("http_status") == 404 and item.get("observation") == "not_found")
                        )]
        if not observations:
            raise TaskError("semantic verification lacks an exact successful read-back")
        projection: dict[str, Any] = {}
        missing = object()
        for field in fields:
            value: Any = readback
            for component in field.split("."):
                if not isinstance(value, dict) or component not in value:
                    value = missing
                    break
                value = value[component]
            if value is missing:
                raise TaskError("semantic verification read-back omitted a verified field")
            projection[field] = value
        encoded = json.dumps(projection, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        entry["semantic_verification"] = {
            "readback_path": readback_path[:500],
            "fields": list(fields),
            "projection_sha256": digest,
        }
        self._persist_journal_event("semantic_verified", entry)
        return digest

    def _request(self, method: str, path: str, payload: Any = None, *, host: str = API,
                content_type: str = "application/json", raw: bytes | None = None,
                retryable: bool | None = None, api_version: str | None = None) -> tuple[Any, dict[str, str]]:
        self._last_response_metadata = {}
        if not path.startswith("/") or path.startswith("//") or ".." in path.split("/"):
            raise TaskError("unsafe API resource path")
        if host not in {API, UPLOAD_API}:
            raise TaskError("unsupported GitHub API host")
        data = raw if raw is not None else (None if payload is None else _json_bytes(payload))
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + self.token,
            "X-GitHub-Api-Version": api_version or API_VERSION,
            "User-Agent": "github-agent-gateway",
        }
        if data is not None:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(host + path, data=data, method=method, headers=headers)
        # A transport error or transient 5xx can occur after GitHub has already
        # applied a write. Retry only methods whose HTTP semantics are idempotent;
        # never replay POST/PATCH mutations implicitly.
        retryable_request = ((not _is_mutation_request(method, path, payload)) or method.upper() in {"PUT", "DELETE"}) if retryable is None else retryable
        max_attempts = 3 if retryable_request else 1
        for attempt in range(max_attempts):
            started = time.monotonic()
            api_family = "upload" if host == UPLOAD_API else "graphql" if path.rstrip("/") == "/graphql" else "rest"
            try:
                with urllib.request.build_opener(_GitHubRedirectHandler()).open(req, timeout=TIMEOUT) as response:
                    parsed_path = urllib.parse.urlsplit(path)
                    nonrecursive_tree_read = (
                        method.upper() == "GET"
                        and not parsed_path.query
                        and re.fullmatch(r"/repos/[^/]+/[^/]+/git/trees/[0-9a-f]{40}", parsed_path.path) is not None
                    )
                    response_limit = MAX_TREE_RESPONSE if nonrecursive_tree_read else MAX_RESPONSE
                    body = response.read(response_limit + 1)
                    response_headers = {k.lower(): v for k, v in getattr(response, "headers", {}).items()}
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    self._last_response_metadata = {
                        "http_status": getattr(response, "status", 200),
                        "response_sha256": hashlib.sha256(body).hexdigest(),
                        "elapsed_ms": elapsed_ms,
                        "response_size": len(body),
                    }
                    if len(body) > response_limit:
                        record_api_request(
                            credential_kind=self.credential_kind, api_family=api_family, method=method,
                            endpoint=path, status_code=getattr(response, "status", 200),
                            elapsed_ms=elapsed_ms, headers=response_headers,
                        )
                        raise GitHubResponseTooLarge(
                            method.upper(), parsed_path.path, response_limit, len(body)
                        )
                    try:
                        decoded = json.loads(body.decode("utf-8")) if body else None
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        record_api_request(
                            credential_kind=self.credential_kind, api_family=api_family, method=method,
                            endpoint=path, status_code=getattr(response, "status", 200),
                            elapsed_ms=elapsed_ms, headers=response_headers,
                        )
                        raise
                    rate_limit_cost = _graphql_rate_limit_cost(decoded) if api_family == "graphql" else None
                    record_api_request(
                        credential_kind=self.credential_kind, api_family=api_family, method=method,
                        endpoint=path, status_code=getattr(response, "status", 200),
                        elapsed_ms=elapsed_ms, headers=response_headers,
                        rate_limit_cost=rate_limit_cost,
                    )
                    if _is_mutation_request(method, path, payload):
                        self.mutation_succeeded = True
                    return decoded, response_headers
            except urllib.error.HTTPError as exc:
                detail_bytes = exc.read(MAX_RESPONSE)
                detail = detail_bytes.decode("utf-8", "replace")
                self._last_response_metadata = {
                    "http_status": exc.code,
                    "response_sha256": hashlib.sha256(detail_bytes).hexdigest(),
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "response_size": len(detail_bytes),
                }
                secondary_rate_limit = is_secondary_rate_limit_response(exc.code, exc.headers, detail)
                record_api_request(
                    credential_kind=self.credential_kind, api_family=api_family, method=method,
                    endpoint=path, status_code=exc.code,
                    elapsed_ms=int((time.monotonic() - started) * 1000), headers=exc.headers,
                    secondary_rate_limit=secondary_rate_limit,
                )
                if is_rate_limit_response(exc.code, exc.headers, detail):
                    raise GitHubAPIError(exc.code, detail, exc.headers, retry_safe=not self.mutation_succeeded) from exc
                if retryable_request and exc.code in {502, 503, 504} and attempt + 1 < max_attempts:
                    delay = min(int(exc.headers.get("Retry-After", "2") or "2"), 10)
                    time.sleep(max(delay, 1))
                    continue
                retry_safe = not self.mutation_succeeded and (not _is_mutation_request(method, path, payload) or method.upper() in {"PUT", "DELETE"})
                raise GitHubAPIError(exc.code, detail, exc.headers, retry_safe=retry_safe) from exc
            except urllib.error.URLError as exc:
                self._last_response_metadata = {
                    "http_status": None,
                    "response_sha256": "",
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "error_type": type(exc).__name__,
                }
                record_api_request(
                    credential_kind=self.credential_kind, api_family=api_family, method=method,
                    endpoint=path, status_code=None,
                    elapsed_ms=int((time.monotonic() - started) * 1000), headers={},
                )
                if retryable_request and attempt + 1 < max_attempts:
                    time.sleep(attempt + 1)
                    continue
                raise RuntimeError("GitHub API transport failed") from exc
        raise RuntimeError("GitHub API retry budget exhausted")

    def get(self, path: str, *, api_version: str | None = None) -> Any:
        return self.request("GET", path, api_version=api_version)[0]

    def paginate(self, path: str, *, api_version: str | None = None) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        separator = "&" if "?" in path else "?"
        next_path = path if re.search(r"(?:[?&])per_page=", path) else path + separator + "per_page=100"
        for _ in range(MAX_PAGES):
            page, headers = self.request("GET", next_path, api_version=api_version)
            if isinstance(page, dict):
                collection = next((page[k] for k in ("jobs","workflow_runs","workflows","check_runs","environments","branch_policies","secrets","variables","milestones","releases","deployments","labels","tags","annotations","assets","artifacts","rulesets","policies","comments") if isinstance(page.get(k),list)), None)
                if collection is None:
                    raise TaskError("expected a paginated GitHub API collection")
                page = collection
            if not isinstance(page, list):
                raise TaskError("expected a GitHub API collection")
            results.extend(x for x in page if isinstance(x, dict))
            if len(results) > 1000:
                raise TaskError("GitHub API collection exceeds 1000 records")
            link = headers.get("link", "")
            match = re.search(r'<([^>]+)>;\s*rel="next"', link)
            if not match:
                return results
            if not _pagination_path_is_allowed(match.group(1), path, self.expected_repository_id):
                raise TaskError("GitHub pagination returned an unexpected host, repository, or path")
            parsed = urllib.parse.urlparse(match.group(1))
            next_path = parsed.path + ("?" + parsed.query if parsed.query else "")
        raise TaskError("GitHub API pagination exceeded the 10-page safety limit")


    def paginate_installation_repositories(self) -> tuple[list[dict[str, Any]], int]:
        """Read the complete App installation inventory using the explicit GH-023 scope."""
        path = "/installation/repositories?per_page=100"
        records: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        expected_total: int | None = None
        page_number = 1
        for _ in range(MAX_PAGES):
            response, headers = self.request("GET", path)
            if not isinstance(response, dict) or not isinstance(response.get("repositories"), list):
                raise TaskError("installation inventory returned an invalid response shape")
            total = response.get("total_count")
            page_records = response["repositories"]
            if type(total) is not int or total < 0 or total > MAX_PAGES * 100:
                raise TaskError("installation inventory total is outside the bounded pagination contract")
            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                raise TaskError("installation inventory changed during pagination; refusing an incomplete snapshot")
            for record in page_records:
                if not isinstance(record, dict):
                    raise TaskError("installation inventory contains a malformed repository record")
                repository_id = record.get("id")
                if type(repository_id) is not int or repository_id <= 0 or repository_id in seen_ids:
                    raise TaskError("installation inventory contains an invalid or duplicate repository identity")
                seen_ids.add(repository_id)
                records.append(record)
            link = headers.get("link", "")
            next_match = re.search(r'<([^>]+)>;\s*rel="next"', link)
            if not next_match:
                if len(records) != expected_total:
                    raise TaskError("installation inventory pagination ended before total_count was reached")
                return records, page_number
            next_url = urllib.parse.urlparse(next_match.group(1))
            if next_url.scheme != "https" or next_url.netloc != "api.github.com" or next_url.path != "/installation/repositories":
                raise TaskError("installation inventory pagination returned an unexpected host or endpoint")
            query = urllib.parse.parse_qs(next_url.query, strict_parsing=True)
            if set(query) != {"per_page", "page"} or query.get("per_page") != ["100"] or query.get("page") != [str(page_number + 1)]:
                raise TaskError("installation inventory pagination returned an unexpected page cursor")
            path = next_url.path + "?" + next_url.query
            page_number += 1
        raise TaskError("installation inventory pagination exceeded the 10-page safety limit")

def _repo_path(request: GatewayRequest) -> str:
    owner, name = request.repository.split("/", 1)
    return f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}"

def _segment(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 255 or value in {".", ".."}:
        raise TaskError(f"invalid {label}")
    return urllib.parse.quote(value, safe="")

def _git_reference_path(repo: str, namespace: str, name: str, *, plural: bool = False) -> str:
    """Build a Git References API path without encoding ref-name separators.

    GitHub routes nested refs as path segments (for example archive/topic/name).
    Escape each segment independently so '/' remains a separator while reserved
    characters inside a segment cannot alter the request path.
    """
    if namespace not in {"heads", "tags"}:
        raise TaskError("invalid Git reference namespace")
    if not isinstance(name, str) or not name or len(name) > 255:
        raise TaskError("invalid Git reference name")
    segments = name.split("/")
    if any(not segment or segment in {".", ".."} for segment in segments):
        raise TaskError("invalid Git reference path segments")
    endpoint = "refs" if plural else "ref"
    encoded_name = "/".join(urllib.parse.quote(segment, safe="") for segment in segments)
    return f"{repo}/git/{endpoint}/{namespace}/{encoded_name}"

def _check_bool(params: dict[str, Any], key: str, default: bool) -> bool:
    value = params.get(key, default)
    if type(value) is not bool:
        raise TaskError(f"{key} must be boolean")
    return value

def _require_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TaskError(f"{label} must be an object")
    return value

def _verify_generic_rest_readback(method: str, path: str, body: Any, readback: Any) -> list[str]:
    """Require exact read-after-write verification for generic REST mutations."""
    if not isinstance(readback, dict):
        raise TaskError("generic REST mutation read-back did not return an object")
    # GitHub's immutable-release enable endpoint is deliberately bodyless:
    # PUT returns 204 and GET returns {"enabled": true, ...}. Its postcondition
    # is the observed enabled flag, not a comparison with a request body.
    if method == "PUT" and path == "/immutable-releases":
        if body is not None:
            raise TaskError("immutable-release enable must remain a bodyless PUT")
        if readback.get("enabled") is not True:
            raise TaskError("immutable-release policy read-back did not confirm enabled=true")
        return ["enabled"]
    if method in {"POST", "PATCH", "PUT"} and not isinstance(body, dict):
        raise TaskError("generic REST mutation requires an object body for exact read-back verification")
    verified: list[str] = []
    if method == "POST":
        if path == "/labels":
            keys = ("name", "color", "description")
            for key in keys:
                if key in (body or {}) and readback.get(key) != body[key]:
                    raise TaskError(f"generic REST label creation read-back did not match {key}")
                if key in (body or {}):
                    verified.append(key)
        elif path == "/issues":
            for key in ("title", "body", "state"):
                if key in (body or {}):
                    if readback.get(key) != body[key]:
                        raise TaskError(f"generic REST issue creation read-back did not match {key}")
                    verified.append(key)
            if "labels" in body:
                if not isinstance(body["labels"], list):
                    raise TaskError("generic REST issue labels must be a list")
                expected = sorted(item if isinstance(item, str) else item.get("name", "") if isinstance(item, dict) else "" for item in body["labels"])
                actual = sorted(item.get("name", "") for item in (readback.get("labels") or []) if isinstance(item, dict))
                if expected != actual:
                    raise TaskError("generic REST issue creation read-back did not match labels")
                verified.append("labels")
            if "assignees" in body:
                if not isinstance(body["assignees"], list):
                    raise TaskError("generic REST issue assignees must be a list")
                expected = sorted(item if isinstance(item, str) else item.get("login", "") if isinstance(item, dict) else "" for item in body["assignees"])
                actual = sorted(item.get("login", "") for item in (readback.get("assignees") or []) if isinstance(item, dict))
                if expected != actual:
                    raise TaskError("generic REST issue creation read-back did not match assignees")
                verified.append("assignees")
            if "milestone" in (body or {}):
                milestone = readback.get("milestone")
                observed = milestone.get("number") if isinstance(milestone, dict) else None
                if observed != body["milestone"]:
                    raise TaskError("generic REST issue creation read-back did not match milestone")
                verified.append("milestone")
        elif path == "/releases":
            for key in ("tag_name", "name", "draft", "prerelease", "body"):
                if key in (body or {}):
                    if readback.get(key) != body[key]:
                        raise TaskError(f"generic REST release creation read-back did not match {key}")
                    verified.append(key)
        elif path == "/git/refs":
            if readback.get("ref") != (body or {}).get("ref"):
                raise TaskError("generic REST ref creation read-back did not match ref")
            observed = readback.get("object", {}).get("sha") if isinstance(readback.get("object"), dict) else None
            if observed != (body or {}).get("sha"):
                raise TaskError("generic REST ref creation read-back did not match target SHA")
            verified.extend(["ref", "object.sha"])
        elif path == "/pages":
            for key in ("build_type", "cname", "https_enforced"):
                if key in (body or {}):
                    expected = body[key]
                    if readback.get(key) != expected:
                        raise TaskError(f"generic REST Pages read-back did not match {key}")
                    verified.append(key)
        else:
            raise TaskError("generic REST create has no registered exact read-back verifier")
    elif method in {"PATCH", "PUT"}:
        if path.startswith("/contents/"):
            expected_content = (body or {}).get("content")
            actual_content = readback.get("content")
            if not isinstance(expected_content, str) or not isinstance(actual_content, str) or readback.get("encoding") != "base64":
                raise TaskError("generic REST contents update read-back is missing exact base64 content")
            normalize = lambda value: "".join(value.split())
            if normalize(expected_content) != normalize(actual_content):
                raise TaskError("generic REST contents update read-back did not match submitted content")
            expected_path = path.split("?", 1)[0].removeprefix("/contents/")
            if readback.get("path") != expected_path:
                raise TaskError("generic REST contents update read-back did not match the exact file path")
            if not isinstance(readback.get("sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", readback["sha"]):
                raise TaskError("generic REST contents update read-back did not contain a valid blob SHA")
            verified.extend(["content", "sha"])
        else:
            if not isinstance(body, dict) or not body:
                raise TaskError("generic REST update requires a non-empty object body for exact verification")
            for key, expected in body.items():
                if key not in readback or readback.get(key) != expected:
                    raise TaskError(f"generic REST update read-back did not match requested field {key}")
                verified.append(key)
    return verified


def _result(operation: str, status: str, data: Any = None, **extra: Any) -> dict[str, Any]:
    return {"operation": operation, "status": status, "data": data, **extra}

def _sanitize_graphql_errors(raw_errors: Any) -> list[dict[str, Any]]:
    if raw_errors is not None and not isinstance(raw_errors, list):
        raise TaskError("GraphQL errors field has an unexpected shape")
    safe_errors = []
    for error in (raw_errors or [])[:20]:
        if not isinstance(error, dict):
            continue
        message = error.get("message")
        if isinstance(message, str):
            safe = {"message": " ".join(message.split())[:400]}
            path = error.get("path")
            if isinstance(path, list) and len(path) <= 12 and all(isinstance(x, (str, int)) for x in path):
                safe["path"] = path
            code = (error.get("extensions") or {}).get("code") if isinstance(error.get("extensions"), dict) else None
            if isinstance(code, str):
                safe["code"] = code[:80]
            safe_errors.append(safe)
    return safe_errors


def _graphql_connection(data: Any, path: list[str]) -> dict[str, Any]:
    current = data
    for part in path:
        if not isinstance(current, dict) or part not in current:
            raise TaskError("GraphQL pagination connection path is missing from response data")
        current = current[part]
    if not isinstance(current, dict):
        raise TaskError("GraphQL pagination connection response is not an object")
    page_info = current.get("pageInfo")
    if not isinstance(page_info, dict) or type(page_info.get("hasNextPage")) is not bool:
        raise TaskError("GraphQL pagination response must include boolean pageInfo.hasNextPage")
    cursor = page_info.get("endCursor")
    if cursor is not None and not isinstance(cursor, str):
        raise TaskError("GraphQL pagination endCursor has an unexpected type")
    return {"connection": current, "has_next": page_info["hasNextPage"], "cursor": cursor}


def _graphql_rate_limit(headers: dict[str, str]) -> dict[str, str]:
    keys = ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset", "retry-after")
    return {key: headers[key] for key in keys if key in headers}


def _run_name_contains_request_input(yaml_text: str, input_name: str) -> bool:
    run_name = next((line for line in yaml_text.splitlines() if line.strip().startswith("run-name:")), "")
    # GitHub expressions may include a fallback (for example, || github.run_number).
    # Correlation is valid when the requested input is referenced anywhere in the
    # run-name expression, not only when it is the entire expression.
    pattern = r"\$\{\{[^}]*\binputs\." + re.escape(input_name) + r"\b[^}]*\}\}"
    return "workflow_dispatch:" in yaml_text and bool(re.search(pattern, run_name))

def _workflow_runs_page(client: "GitHubClient", path: str) -> list[dict[str, Any]]:
    """Read only the newest bounded workflow-run page; never paginate the full history."""
    response = client.get(path)
    if not isinstance(response, dict) or not isinstance(response.get("workflow_runs"), list):
        raise TaskError("workflow run lookup response is invalid")
    return response["workflow_runs"]

def _active_branch_workflow_run(
    client: "GitHubClient", repo: str, branch: str, expected_sha: str, status: str
) -> dict[str, Any] | None:
    """Read one server-filtered active-run page for the exact branch and SHA."""
    path = (repo + "/actions/runs?branch=" + urllib.parse.quote(branch, safe="")
            + "&status=" + status + "&per_page=20")
    response = client.get(path)
    if not isinstance(response, dict) or not isinstance(response.get("workflow_runs"), list):
        raise TaskError(f"active workflow inventory is malformed for branch {branch} at expected SHA {expected_sha}; page_count=1")
    runs = response["workflow_runs"]
    total_count = response.get("total_count")
    if type(total_count) is not int or total_count < len(runs) or len(runs) > 20:
        raise TaskError(f"active workflow inventory is incomplete for branch {branch} at expected SHA {expected_sha}; page_count=1")
    if total_count > 20:
        raise TaskError(
            f"active workflow inventory exceeds the 20-record bound for exact branch {branch} "
            f"at expected SHA {expected_sha}; page_count=1; total_count={total_count}; "
            "inspect sanitized API-usage evidence before retrying"
        )
    for run in runs:
        if not isinstance(run, dict):
            raise TaskError(f"active workflow inventory contains a malformed run for branch {branch}; page_count=1")
        if run.get("head_branch") != branch:
            continue
        head_sha = run.get("head_sha")
        if not isinstance(head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", head_sha):
            raise TaskError(f"active workflow inventory omitted a valid head SHA for branch {branch}; page_count=1")
        if head_sha == expected_sha:
            return run
    return None



def _workflow_declares_dispatch_input(yaml_text: str, input_name: str) -> bool:
    in_dispatch = False
    dispatch_indent = -1
    inputs_indent = -1
    in_inputs = False
    for line in yaml_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if stripped == "workflow_dispatch:":
            in_dispatch = True
            dispatch_indent = indent
            continue
        if not in_dispatch:
            continue
        if indent <= dispatch_indent:
            break
        if stripped == "inputs:" and not in_inputs:
            in_inputs = True
            inputs_indent = indent
            continue
        if in_inputs:
            if indent <= inputs_indent:
                break
            key = stripped.split(":", 1)[0].strip()
            if key == input_name:
                return True
    return False


def _require_organization_project(client: GitHubClient, organization: str, project_id: str) -> None:
    query = "query($id:ID!){node(id:$id){... on ProjectV2{id owner{... on Organization{login}}}}}"
    result = _graphql(client, query, {"id": project_id})
    node = result["data"].get("node")
    owner = node.get("owner") if isinstance(node, dict) else None
    login = owner.get("login") if isinstance(owner, dict) else None
    if not isinstance(login, str) or login.casefold() != organization.casefold():
        raise TaskError("project_id does not belong to the requested organization")


def _require_target_repository_content(client: GitHubClient, content_node_id: str, repository: str) -> None:
    query = ("query($id:ID!){node(id:$id){... on Issue{repository{nameWithOwner}} "
             "... on PullRequest{repository{nameWithOwner}}}}")
    result = _graphql(client, query, {"id": content_node_id})
    node = result["data"].get("node")
    actual = node.get("repository", {}).get("nameWithOwner") if isinstance(node, dict) else None
    if not isinstance(actual, str) or actual.casefold() != repository.casefold():
        raise TaskError("content_node_id must reference an Issue or Pull Request in the requested target repository")


def _graphql(client: GitHubClient, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    payload, _ = client.request("POST", "/graphql", {"query": query, "variables": variables})
    if not isinstance(payload, dict):
        raise TaskError("GraphQL returned a non-object response")
    errors = payload.get("errors") or []
    if errors and _is_mutation_request("POST", "/graphql", {"query": query}):
        annotate = getattr(client, "annotate_last_mutation", None)
        if callable(annotate):
            annotate(error_code="GRAPHQL_ERRORS", error_count=len(errors))
    data = payload.get("data")
    if errors and not isinstance(data, dict):
        message = "; ".join(str(x.get("message", "GraphQL error")) for x in errors if isinstance(x, dict))
        raise GitHubAPIError(422, message or "GraphQL operation failed")
    if not isinstance(data, dict):
        raise TaskError("GraphQL response omitted data")
    return {"data": data, "errors": errors}

def _artifact_payload(client: GitHubClient, request: GatewayRequest, token: str) -> tuple[bytes, dict[str, Any]]:
    p=request.params
    repo=_repo_path(request)
    run_id=p["artifact_run_id"]
    run=client.get(f"{repo}/actions/runs/{run_id}")
    run_repo=(run.get("repository") or {}).get("full_name") if isinstance(run,dict) else None
    if str(run_repo or "").lower()!=request.repository.lower():
        raise TaskError("artifact workflow run does not belong to the exact target repository")
    if run.get("status")!="completed" or run.get("conclusion")!="success":
        raise TaskError("artifact workflow run must be completed successfully")
    artifacts=client.paginate(f"{repo}/actions/runs/{run_id}/artifacts")
    matches=[item for item in artifacts if item.get("name")==p["artifact_name"]]
    if len(matches)!=1:
        raise TaskError("the requested artifact name must resolve to exactly one artifact")
    artifact=matches[0]
    if artifact.get("expired") is not False:
        raise TaskError("the requested artifact is expired or its expiry state is unknown")
    if "artifact_id" in p and artifact.get("id") != p["artifact_id"]:
        raise TaskError("the requested artifact ID does not match the exact run/name artifact")
    if type(artifact.get("size_in_bytes")) is not int or artifact["size_in_bytes"]<=0 or artifact["size_in_bytes"]>100_000_000:
        raise TaskError("artifact archive exceeds the 100 MB compressed-size limit")
    with tempfile.TemporaryDirectory(prefix="gateway-release-artifact-") as temp:
        root=Path(temp).resolve()
        env=os.environ.copy()
        env["GH_TOKEN"]=token
        env["GH_PROMPT_DISABLED"]="1"
        command=["gh","run","download",str(run_id),"--repo",request.repository,
                 "--name",p["artifact_name"],"--dir",str(root)]
        try:
            subprocess.run(command,check=True,env=env,stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL,timeout=180)
        except (OSError,subprocess.SubprocessError) as exc:
            raise TaskError("the exact target workflow artifact could not be downloaded") from exc
        relative=PurePosixPath(p["artifact_path"])
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            raise TaskError("artifact_path is not a safe relative path")
        candidate=root.joinpath(*relative.parts)
        current=root
        for part in relative.parts:
            current=current/part
            if current.is_symlink():
                raise TaskError("artifact paths containing symlinks are not accepted")
        resolved=candidate.resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise TaskError("artifact path escapes the extraction directory") from exc
        if not resolved.is_file():
            raise TaskError("requested file is missing from the downloaded artifact")
        size=resolved.stat().st_size
        if size<=0 or size>100_000_000:
            raise TaskError("release asset exceeds the 100 MB uncompressed-size limit")
        raw=resolved.read_bytes()
        digest=hashlib.sha256(raw).hexdigest()
        if digest!=p["sha256"]:
            raise TaskError("release asset SHA-256 does not match the requested digest")
        return raw, {"artifact_id":artifact.get("id"),"artifact_name":artifact.get("name"),
                     "workflow_run_id":run_id,"source_sha":run.get("head_sha"),
                     "size":size,"sha256":digest}



def _parse_ci_patch_metadata(raw: bytes) -> dict[str, str]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TaskError("formatter artifact metadata is not UTF-8") from exc
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line or "=" not in line:
            raise TaskError("formatter artifact metadata has a malformed line")
        key, value = line.split("=", 1)
        if key in values or not key or not value:
            raise TaskError("formatter artifact metadata has duplicate or empty fields")
        values[key] = value
    if set(values) != {"pull_request", "head_sha", "head_branch", "workflow_run_id"}:
        raise TaskError("formatter artifact metadata does not match the exact required field set")
    return values


def _validate_ci_patch_paths(patch: bytes, allowed_prefix: str) -> list[str]:
    try:
        text = patch.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TaskError("formatter patch is not valid UTF-8") from exc
    if not text or len(patch) > 5_000_000 or "\x00" in text:
        raise TaskError("formatter patch is empty or exceeds the bounded text limit")
    if any(marker in text for marker in ("GIT binary patch", "new file mode ", "deleted file mode ", "old mode ", "new mode ", "rename from ", "rename to ")):
        raise TaskError("formatter patch may only modify existing text files")
    pairs = re.findall(r"(?m)^diff --git a/(.+) b/(.+)$", text)
    if not pairs or len(pairs) > 100:
        raise TaskError("formatter patch has no bounded Git diff file inventory")
    paths: list[str] = []
    for old_path, new_path in pairs:
        if old_path != new_path or "\\" in old_path:
            raise TaskError("formatter patch contains a rename or unsafe path")
        path = PurePosixPath(old_path)
        if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise TaskError("formatter patch contains a path traversal")
        if not old_path.startswith(allowed_prefix) or not old_path.endswith(".dart"):
            raise TaskError("formatter patch contains a path outside the explicit Dart workspace allowlist")
        paths.append(old_path)
    if len(paths) != len(set(paths)):
        raise TaskError("formatter patch contains duplicate file paths")
    return sorted(paths)


def _update_branch_commit_policy(
    client: GitHubClient, repo: str, base_branch: str, pull: dict[str, Any],
    *, actor_id: int, actor_login: str,
) -> dict[str, Any]:
    """Fail closed unless the target policy's own validator allowlists the commit author."""
    policy_path = f"{repo}/contents/COMMIT_IDENTITY.md?ref={urllib.parse.quote(base_branch, safe='')}"
    try:
        policy_file = client.get(policy_path)
    except GitHubAPIError as exc:
        if exc.status == 404:
            return {
                "policy_present": False, "policy_path": "COMMIT_IDENTITY.md",
                "policy_ref": base_branch, "actor_id": actor_id, "actor_login": actor_login,
                "allowed": True, "reason": "no_explicit_commit_identity_policy",
            }
        raise
    if (not isinstance(policy_file, dict) or policy_file.get("encoding") != "base64"
            or not isinstance(policy_file.get("content"), str)
            or not isinstance(policy_file.get("sha"), str)):
        return {
            "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
            "policy_ref": base_branch, "actor_id": actor_id, "actor_login": actor_login,
            "allowed": False, "reason": "policy_contract_incomplete",
            "policy_contract_error": "target COMMIT_IDENTITY.md policy response is incomplete",
        }
    try:
        policy_text = base64.b64decode(
            "".join(policy_file["content"].split()), validate=True
        ).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return {
            "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
            "policy_ref": base_branch, "actor_id": actor_id, "actor_login": actor_login,
            "allowed": False, "reason": "policy_contract_invalid",
            "policy_contract_error": "target COMMIT_IDENTITY.md policy is not valid base64 UTF-8",
        }
    if "allow-automation-commits" not in policy_text or "scripts/check_commit_identity.py" not in policy_text:
        return {
            "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
            "policy_ref": base_branch, "policy_blob_sha": policy_file.get("sha"),
            "actor_id": actor_id, "actor_login": actor_login,
            "allowed": False, "reason": "policy_contract_incomplete",
            "policy_contract_error": "target commit-identity policy does not expose its enforceable automation contract",
        }

    validator_path = f"{repo}/contents/scripts/check_commit_identity.py?ref={urllib.parse.quote(base_branch, safe='')}"
    try:
        validator_file = client.get(validator_path)
    except GitHubAPIError as exc:
        if exc.status == 404:
            return {
                "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
                "policy_ref": base_branch, "policy_blob_sha": policy_file["sha"],
                "validator_path": "scripts/check_commit_identity.py",
                "actor_id": actor_id, "actor_login": actor_login,
                "allowed": False, "reason": "policy_validator_missing",
                "policy_contract_error": "target commit-identity validator is missing",
            }
        raise
    if (not isinstance(validator_file, dict) or validator_file.get("encoding") != "base64"
            or not isinstance(validator_file.get("content"), str)
            or not isinstance(validator_file.get("sha"), str)):
        return {
            "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
            "policy_ref": base_branch, "policy_blob_sha": policy_file["sha"],
            "validator_path": "scripts/check_commit_identity.py",
            "actor_id": actor_id, "actor_login": actor_login,
            "allowed": False, "reason": "policy_validator_incomplete",
            "policy_contract_error": "target commit-identity validator response is incomplete",
        }
    try:
        validator_text = base64.b64decode(
            "".join(validator_file["content"].split()), validate=True
        ).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return {
            "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
            "policy_ref": base_branch, "policy_blob_sha": policy_file["sha"],
            "validator_path": "scripts/check_commit_identity.py",
            "validator_blob_sha": validator_file["sha"],
            "actor_id": actor_id, "actor_login": actor_login,
            "allowed": False, "reason": "policy_validator_invalid",
            "policy_contract_error": "target commit-identity validator is not valid base64 UTF-8",
        }
    match = re.search(r"(?m)^AUTO_LOGINS\s*=\s*(\{[^\n]*\})\s*$", validator_text)
    if match is None:
        return {
            "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
            "policy_ref": base_branch, "policy_blob_sha": policy_file["sha"],
            "validator_path": "scripts/check_commit_identity.py",
            "validator_blob_sha": validator_file["sha"],
            "actor_id": actor_id, "actor_login": actor_login,
            "allowed": False, "reason": "policy_validator_unverifiable",
            "policy_contract_error": "target commit-identity validator has no statically verifiable AUTO_LOGINS set",
        }
    try:
        allowed_logins = ast.literal_eval(match.group(1))
    except (SyntaxError, ValueError):
        return {
            "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
            "policy_ref": base_branch, "policy_blob_sha": policy_file["sha"],
            "validator_path": "scripts/check_commit_identity.py",
            "validator_blob_sha": validator_file["sha"],
            "actor_id": actor_id, "actor_login": actor_login,
            "allowed": False, "reason": "policy_validator_unverifiable",
            "policy_contract_error": "target commit-identity validator AUTO_LOGINS set is not a literal",
        }
    if (not isinstance(allowed_logins, set)
            or any(not isinstance(login, str) for login in allowed_logins)):
        return {
            "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
            "policy_ref": base_branch, "policy_blob_sha": policy_file["sha"],
            "validator_path": "scripts/check_commit_identity.py",
            "validator_blob_sha": validator_file["sha"],
            "actor_id": actor_id, "actor_login": actor_login,
            "allowed": False, "reason": "policy_validator_malformed",
            "policy_contract_error": "target commit-identity validator AUTO_LOGINS set is malformed",
        }
    labels = {
        str(item.get("name", "")).casefold()
        for item in pull.get("labels", [])
        if isinstance(item, dict)
    } if isinstance(pull.get("labels"), list) else set()
    actor_allowlisted = actor_login.casefold() in {login.casefold() for login in allowed_logins}
    authorization_label_present = "allow-automation-commits" in labels
    return {
        "policy_present": True, "policy_path": "COMMIT_IDENTITY.md",
        "policy_ref": base_branch, "policy_blob_sha": policy_file["sha"],
        "validator_path": "scripts/check_commit_identity.py",
        "validator_blob_sha": validator_file["sha"],
        "actor_id": actor_id, "actor_login": actor_login,
        "actor_allowlisted": actor_allowlisted,
        "authorization_label_present": authorization_label_present,
        "allowed": actor_allowlisted and authorization_label_present,
        "reason": "explicit_bot_allowlist_and_pr_label" if actor_allowlisted and authorization_label_present
                  else "bot_actor_not_explicitly_authorized",
    }


def _detect_untrusted_gateway_bootstrap_contract(
    client: GitHubClient, repo: str, pull: dict[str, Any], expected_head_sha: str,
) -> dict[str, Any] | None:
    """Classify a PR that introduces the Gateway GH-020 contract; never authorize it.

    This inspection is deliberately read-only. PR-controlled policy code is not
    executed and cannot authorize an update-branch mutation. A complete candidate
    only selects the precise terminal reason requiring trusted-base support.
    """
    user = pull.get("user") if isinstance(pull.get("user"), dict) else {}
    head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
    head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
    repo_full_name = repo.removeprefix("/repos/") if repo.startswith("/repos/") else repo
    head_sha = head.get("sha")
    if (
        pull.get("state") != "open"
        or pull.get("merged") is True
        or user.get("login") != "mojtaba-arvin"
        or pull.get("author_association") not in {"OWNER", "MEMBER"}
        or str(head_repo.get("full_name", "")).casefold() != repo_full_name.casefold()
        or not isinstance(head_sha, str)
        or not re.fullmatch(r"[0-9a-f]{40}", head_sha)
        or head_sha != expected_head_sha
        or not isinstance(head.get("ref"), str)
        or not head.get("ref")
    ):
        return None

    def read_text(path: str) -> tuple[str, str] | None:
        encoded_path = urllib.parse.quote(path, safe="/")
        try:
            payload = client.get(
                f"{repo}/contents/{encoded_path}?ref={urllib.parse.quote(head_sha, safe='')}"
            )
        except GitHubAPIError as exc:
            if exc.status == 404:
                return None
            raise
        if (
            not isinstance(payload, dict)
            or payload.get("encoding") != "base64"
            or not isinstance(payload.get("content"), str)
            or not isinstance(payload.get("sha"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", payload["sha"])
        ):
            raise TaskError("PR-head commit-identity bootstrap inspection returned an incomplete file")
        try:
            text = base64.b64decode(
                "".join(payload["content"].split()), validate=True
            ).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise TaskError("PR-head commit-identity bootstrap files are not valid base64 UTF-8") from exc
        return text, payload["sha"]

    policy_file = read_text("COMMIT_IDENTITY.md")
    validator_file = read_text("scripts/check_commit_identity.py")
    if policy_file is None or validator_file is None:
        return None
    policy_text, policy_sha = policy_file
    validator_text, validator_sha = validator_file

    policy_markers = (
        "Gateway App's exact GH-020 PR branch-update merge commit",
        "allow-automation-commits",
        "mojtaba-repository-automation[bot]",
        "365439602",
        "365439602+mojtaba-repository-automation[bot]@users.noreply.github.com",
        "exactly two parents",
        "Merge branch '<base-ref>' into <head-ref>",
    )
    policy_text_folded = policy_text.casefold()
    if not all(marker.casefold() in policy_text_folded for marker in policy_markers):
        return None

    try:
        tree = ast.parse(validator_text)
    except SyntaxError:
        return None

    def literal_assignment(name: str) -> Any:
        values = []
        for node in tree.body:
            value = None
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
                value = node.value
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
                value = node.value
            if any(isinstance(target, ast.Name) and target.id == name for target in targets):
                try:
                    values.append(ast.literal_eval(value))
                except (SyntaxError, ValueError, TypeError):
                    return None
        return values[0] if len(values) == 1 else None

    if (
        literal_assignment("AUTO_LOGINS") != {"mojtaba-repository-automation[bot]"}
        or literal_assignment("GATEWAY_AUTOMATION_LOGIN") != "mojtaba-repository-automation[bot]"
        or literal_assignment("GATEWAY_AUTOMATION_EMAIL")
        != "365439602+mojtaba-repository-automation[bot]@users.noreply.github.com"
        or literal_assignment("GATEWAY_AUTOMATION_ACCOUNT_ID") != 365439602
    ):
        return None

    functions = {
        node.name: ast.get_source_segment(validator_text, node) or ""
        for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    merge_predicate = functions.get("is_gateway_update_merge", "")
    validator_entrypoint = functions.get("validate", "")
    required_predicate_checks = (
        'user.get("login") == "mojtaba-arvin"',
        '"allow-automation-commits" in label_names',
        "author.get(\"id\") == GATEWAY_AUTOMATION_ACCOUNT_ID",
        'account_type == "Bot"',
        "name == GATEWAY_AUTOMATION_LOGIN",
        "email.casefold() == GATEWAY_AUTOMATION_EMAIL.casefold()",
        "len(parents) == 2",
        'commit.get("message", "").splitlines()[:1] == [expected_message]',
    )
    if (
        not merge_predicate
        or not all(check in merge_predicate for check in required_predicate_checks)
        or "is_gateway_update_merge(pr, item, name, email, login, account_type)" not in validator_entrypoint
    ):
        return None

    return {
        "candidate_detected": True,
        "authorization_granted": False,
        "trusted_base_support": False,
        "head_sha": head_sha,
        "head_ref": head.get("ref"),
        "head_policy_path": "COMMIT_IDENTITY.md",
        "head_policy_blob_sha": policy_sha,
        "head_validator_path": "scripts/check_commit_identity.py",
        "head_validator_blob_sha": validator_sha,
        "gateway_bot_login": "mojtaba-repository-automation[bot]",
        "gateway_bot_account_id": 365439602,
        "maintainer_pr_author_verified": True,
        "contract_check": "literal_policy_and_ast_predicate",
    }


def _maintainer_commit_identity(
    client: GitHubClient, request: GatewayRequest, pull: dict[str, Any],
    default_branch: str, actor_id: int | None, actor_login: str | None,
) -> tuple[str, str]:
    """Resolve identity only from the authenticated Gateway actor map and target policy."""
    if type(actor_id) is not int or actor_id <= 0 or not isinstance(actor_login, str):
        raise TaskError("authenticated Gateway actor identity is required for a maintainer-directed patch commit")
    identity_path = Path(__file__).resolve().parents[1] / ".github" / "actor-commit-identities.json"
    try:
        identity_doc = json.loads(identity_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TaskError("Gateway trusted actor commit-identity map is unavailable or malformed") from exc
    actors = identity_doc.get("actors") if isinstance(identity_doc, dict) else None
    identity = actors.get(str(actor_id)) if isinstance(actors, dict) else None
    if (not isinstance(identity, dict) or identity.get("login", "").casefold() != actor_login.casefold()
            or not isinstance(identity.get("name"), str) or not identity["name"].strip()
            or not isinstance(identity.get("email"), str)
            or identity["email"].count("@") != 1 or any(ch.isspace() for ch in identity["email"]) or "." not in identity["email"].split("@", 1)[1]):
        raise TaskError("authenticated Gateway actor has no exact trusted commit identity")
    pr_body = pull.get("body") if isinstance(pull.get("body"), str) else ""
    if "<!-- maintainer-directed-ai-work -->" not in pr_body or "## AI assistance" not in pr_body:
        raise TaskError("target PR must disclose maintainer-directed AI assistance before applying an implementation patch")
    policy_path = f"{_repo_path(request)}/contents/COMMIT_IDENTITY.md?ref={urllib.parse.quote(default_branch, safe='')}"
    policy_file = client.get(policy_path)
    if not isinstance(policy_file, dict) or policy_file.get("encoding") != "base64" or not isinstance(policy_file.get("content"), str):
        raise TaskError("target COMMIT_IDENTITY.md policy could not be read from the default branch")
    try:
        encoded_policy = "".join(policy_file["content"].split())
        policy_text = base64.b64decode(encoded_policy, validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise TaskError("target COMMIT_IDENTITY.md policy is not valid base64 UTF-8") from exc
    names = re.findall(r"(?m)^- Name: \x60([^\x60]+)\x60$", policy_text)
    emails = re.findall(r"(?m)^- Email: \x60([^\x60]+)\x60$", policy_text)
    if len(names) != 1 or len(emails) != 1:
        raise TaskError("target commit identity policy does not declare one exact maintainer name and email")
    if (identity["name"] != names[0] or identity["email"].casefold() != emails[0].casefold()
            or "verified on the maintainer's GitHub account" not in policy_text):
        raise TaskError("trusted Gateway actor identity does not match the target's verified maintainer identity policy")
    return identity["name"], identity["email"]

def _verify_ci_patch_readback(client, pull_path, ref_path, branch, expected_sha, new_sha):
    """Wait for the branch ref and PR projection to expose the one pushed commit."""
    for attempt in range(10):
        branch_ref = client.get(ref_path)
        ref_object = branch_ref.get("object") if isinstance(branch_ref, dict) else {}
        ref_sha = ref_object.get("sha") if isinstance(ref_object, dict) else None
        readback = client.get(pull_path)
        readback_head = readback.get("head") if isinstance(readback, dict) else {}
        if readback.get("state") != "open" or readback.get("merged") is True or readback_head.get("ref") != branch:
            raise TaskError("PR state or branch changed after formatter patch push; refusing to claim success")
        pull_sha = readback_head.get("sha")
        if ref_sha not in {expected_sha, new_sha} or pull_sha not in {expected_sha, new_sha}:
            raise TaskError("PR branch moved to an unexpected commit after formatter patch push")
        if ref_sha == new_sha and pull_sha == new_sha:
            return readback
        if attempt < 9:
            time.sleep(2)
    raise TaskError("formatter patch push did not become visible on both the exact branch ref and PR head")

def _apply_ci_patch_artifact(client: GitHubClient, request: GatewayRequest, token: str, *, actor_id: int | None = None, actor_login: str | None = None) -> dict[str, Any]:
    p = request.params
    op = request.operation
    repo = _repo_path(request)
    pull_number = p["pull_number"]
    pull_path = f"{repo}/pulls/{pull_number}"
    pull = client.get(pull_path)
    if not isinstance(pull, dict) or pull.get("number") != pull_number or pull.get("state") != "open" or pull.get("merged") is True:
        raise TaskError("patch application requires the exact open, unmerged pull request")
    head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
    head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
    base = pull.get("base") if isinstance(pull.get("base"), dict) else {}
    current_sha, branch = head.get("sha"), head.get("ref")
    if str(head_repo.get("full_name", "")).casefold() != request.repository.casefold():
        raise TaskError("formatter patch application rejects fork-head pull requests")
    if branch != p["expected_branch"] or not isinstance(current_sha, str):
        raise TaskError("pull request branch does not match the exact artifact target")
    repository = client.get(repo)
    default_branch = repository.get("default_branch") if isinstance(repository, dict) else None
    if not isinstance(default_branch, str) or branch == default_branch:
        raise TaskError("formatter patch application must target a non-default PR branch")
    request_marker = "Gateway-Request-ID: " + request.request_id
    digest_marker = "Artifact-SHA256: " + p["patch_sha256"]
    if current_sha != p["expected_head_sha"]:
        comparison = client.get(repo + "/compare/" + p["expected_head_sha"] + "..." + current_sha)
        history = comparison.get("commits") if isinstance(comparison, dict) else None
        ahead_by = comparison.get("ahead_by") if isinstance(comparison, dict) else None
        behind_by = comparison.get("behind_by") if isinstance(comparison, dict) else None
        if not isinstance(history, list) or not isinstance(ahead_by, int) or ahead_by != len(history) or behind_by != 0:
            return _result(op, "error", {"pull_number": pull_number, "branch": branch,
                "expected_head_sha": p["expected_head_sha"], "actual_head_sha": current_sha,
                "errors": [{"code": "INCOMPLETE_HISTORY", "message": "Could not verify the complete PR commit ancestry; no patch was applied."}]})
        applied_commit = None
        for candidate in history:
            candidate_data = candidate.get("commit") if isinstance(candidate, dict) else {}
            candidate_message = (candidate_data.get("message") if isinstance(candidate_data, dict) else "") or ""
            candidate_parents = (candidate.get("parents") or []) if isinstance(candidate, dict) else []
            candidate_parent_shas = [item.get("sha") for item in candidate_parents if isinstance(item, dict)]
            prior_request = re.search(r"(?m)^Gateway-Request-ID:\s*([A-Za-z0-9._-]+)\s*$", candidate_message)
            metadata_marker = "Metadata-SHA256: " + p["metadata_sha256"]
            artifact_marker = "Artifact-ID: " + str(p["artifact_id"])
            source_marker = "Source-Run-ID: " + str(p["expected_source_run_id"])
            optional_markers_valid = (
                ("Metadata-SHA256:" not in candidate_message or metadata_marker in candidate_message)
                and ("Artifact-ID:" not in candidate_message or artifact_marker in candidate_message)
                and ("Source-Run-ID:" not in candidate_message or source_marker in candidate_message)
            )
            if (digest_marker in candidate_message and prior_request and optional_markers_valid
                    and candidate_parent_shas == [p["expected_head_sha"]]):
                candidate_sha = candidate.get("sha")
                if isinstance(candidate_sha, str):
                    applied_commit = client.get(repo + "/commits/" + candidate_sha)
                    break
        if applied_commit is not None:
            commit_data = applied_commit.get("commit") if isinstance(applied_commit, dict) else {}
            author = commit_data.get("author") if isinstance(commit_data, dict) else {}
            committer = commit_data.get("committer") if isinstance(commit_data, dict) else {}
            commit_files = applied_commit.get("files") if isinstance(applied_commit, dict) else []
            commit_paths = sorted(
                item.get("filename", "") for item in commit_files
                if isinstance(item, dict)
            )
            manifest_valid = bool(commit_paths) and len(commit_paths) == len(commit_files) and all(
                item.get("status") == "modified"
                and isinstance(item.get("filename"), str)
                and item["filename"].startswith(p["allowed_path_prefix"])
                and item["filename"].endswith(".dart")
                and "\\" not in item["filename"]
                and all(part not in {"", ".", ".."} for part in PurePosixPath(item["filename"]).parts)
                for item in commit_files if isinstance(item, dict)
            )
            commit_name, commit_email = _maintainer_commit_identity(
                client, request, pull, default_branch, actor_id, actor_login
            )
            identity_valid = (
                isinstance(author, dict) and author.get("name") == commit_name
                and str(author.get("email", "")).casefold() == commit_email.casefold()
                and isinstance(committer, dict) and committer.get("name") == commit_name
                and str(committer.get("email", "")).casefold() == commit_email.casefold()
            )
            ref_path = repo + "/git/ref/" + urllib.parse.quote("heads/" + branch, safe="/")
            branch_ref = client.get(ref_path)
            ref_object = branch_ref.get("object") if isinstance(branch_ref, dict) else {}
            ref_sha = ref_object.get("sha") if isinstance(ref_object, dict) else None
            if manifest_valid and identity_valid and ref_sha == current_sha:
                prior_id_match = re.search(
                    r"(?m)^Gateway-Request-ID:\s*([A-Za-z0-9._-]+)\s*$",
                    (commit_data.get("message") or ""),
                )
                checks = client.paginate(repo + "/commits/" + current_sha + "/check-runs?per_page=100")
                terminal = bool(checks) and all(item.get("status") == "completed" for item in checks)
                failed = [item for item in checks if item.get("status") == "completed"
                          and item.get("conclusion") not in {"success", "neutral", "skipped"}]
                check_summary = [{
                    "name": item.get("name"), "status": item.get("status"),
                    "conclusion": item.get("conclusion"), "url": item.get("html_url"),
                } for item in checks]
                prior_id = prior_id_match.group(1) if prior_id_match else None
                return _result(op, "ok" if terminal and not failed else "partial", {
                    "pull_number": pull_number, "branch": branch,
                    "previous_head_sha": p["expected_head_sha"], "head_sha": current_sha,
                    "applied_commit_sha": applied_commit.get("sha"),
                    "applied_request_id": prior_id,
                    "artifact_id": p["artifact_id"], "artifact_run_id": p["artifact_run_id"],
                    "source_run_id": p["expected_source_run_id"],
                    "patch_sha256": p["patch_sha256"], "metadata_sha256": p["metadata_sha256"],
                    "changed_paths": commit_paths, "change_count": len(commit_paths),
                    "already_applied": True, "patch_applied": True,
                    "recovered_from_ambiguous_write": prior_id != request.request_id,
                    "commit_parent_verified": True, "commit_identity_verified": True,
                    "commit_manifest_verified": True, "readback_verified": True,
                    "non_force_push": True, "default_branch_untouched": True,
                    "checks_terminal": terminal, "checks": check_summary,
                })
        return _result(op, "error", {"pull_number": pull_number, "branch": branch,
            "expected_head_sha": p["expected_head_sha"], "actual_head_sha": current_sha,
            "errors": [{"code": "STALE_HEAD", "message": "PR history contains no exact-parent commit for this artifact digest and verified maintainer identity."}]})


    def artifact_file(path: str, digest: str) -> tuple[bytes, dict[str, Any]]:
        params = dict(p)
        params["artifact_path"] = path
        params["sha256"] = digest
        artifact_request = type("ArtifactFileRequest", (), {
            "repository": request.repository, "params": params
        })()
        raw, source = _artifact_payload(client, artifact_request, token)
        if source.get("artifact_id") != p["artifact_id"]:
            raise TaskError("downloaded artifact ID does not match the exact requested artifact")
        return raw, source

    patch, patch_source = artifact_file("dart-format.patch", p["patch_sha256"])
    metadata_raw, metadata_source = artifact_file("metadata.txt", p["metadata_sha256"])
    metadata = _parse_ci_patch_metadata(metadata_raw)
    if (metadata.get("pull_request") != str(pull_number)
        or metadata.get("head_sha") != p["expected_head_sha"]
        or metadata.get("head_branch") != branch
        or metadata.get("workflow_run_id") != str(p["expected_source_run_id"])):
        raise TaskError("formatter artifact metadata does not bind to this exact PR, branch, head, and source run")
    paths = _validate_ci_patch_paths(patch, p["allowed_path_prefix"])
    if not paths:
        raise TaskError("formatter patch contains no allowed file changes")
    commit_name, commit_email = _maintainer_commit_identity(client, request, pull, default_branch, actor_id, actor_login)

    with tempfile.TemporaryDirectory(prefix="gateway-ci-patch-") as temp:
        root = Path(temp).resolve()
        worktree = root / "repo"
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
        env["GIT_CONFIG_VALUE_0"] = "AUTHORIZATION: basic " + base64.b64encode(
            ("x-access-token:" + token).encode("utf-8")
        ).decode("ascii")

        def git(args: list[str], *, cwd: Path | None = None, timeout: int = 180) -> str:
            try:
                result = subprocess.run(
                    ["git", *args], cwd=str(cwd) if cwd else None, env=env,
                    check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, timeout=timeout,
                )
                return result.stdout.strip()
            except (OSError, subprocess.SubprocessError) as exc:
                raise TaskError("guarded formatter patch Git operation failed; no force push or protection bypass was attempted") from exc

        git(["clone", "--depth", "1", "--single-branch", "--branch", branch,
             "https://github.com/" + request.repository + ".git", str(worktree)], timeout=240)
        cloned_sha = git(["rev-parse", "HEAD"], cwd=worktree)
        if cloned_sha != p["expected_head_sha"]:
            raise TaskError("PR branch moved during clone; refusing to apply a stale formatter patch")
        patch_file = root / "formatter.patch"
        patch_file.write_bytes(patch)
        git(["apply", "--check", str(patch_file)], cwd=worktree)
        git(["apply", str(patch_file)], cwd=worktree)
        changed = git(["diff", "--name-only"], cwd=worktree).splitlines()
        if sorted(changed) != paths:
            raise TaskError("applied formatter patch changed a file set different from its validated manifest")
        git(["diff", "--check"], cwd=worktree)
        git(["config", "user.name", commit_name], cwd=worktree)
        git(["config", "user.email", commit_email], cwd=worktree)
        git(["add", "--", *paths], cwd=worktree)
        metadata_marker = "Metadata-SHA256: " + p["metadata_sha256"]
        artifact_marker = "Artifact-ID: " + str(p["artifact_id"])
        source_marker = "Source-Run-ID: " + str(p["expected_source_run_id"])
        message = "chore(mobile): apply exact-head formatter artifact\n\n" + request_marker + "\n" + digest_marker + "\n" + metadata_marker + "\n" + artifact_marker + "\n" + source_marker
        git(["commit", "-m", message.split("\n")[0], "-m", request_marker, "-m", digest_marker, "-m", metadata_marker, "-m", artifact_marker, "-m", source_marker], cwd=worktree)
        new_sha = git(["rev-parse", "HEAD"], cwd=worktree)

        latest = client.get(pull_path)
        latest_head = latest.get("head") if isinstance(latest, dict) else {}
        if latest.get("state") != "open" or latest.get("merged") is True or latest_head.get("sha") != p["expected_head_sha"] or latest_head.get("ref") != branch:
            raise TaskError("PR head changed immediately before push; refusing to write")
        git(["push", "origin", "HEAD:refs/heads/" + branch], cwd=worktree, timeout=240)

    ref_path = repo + "/git/ref/heads/" + urllib.parse.quote(branch, safe="/")
    _verify_ci_patch_readback(client, pull_path, ref_path, branch, p["expected_head_sha"], new_sha)

    checks: list[dict[str, Any]] = []
    terminal = False
    for attempt in range(60):
        checks = client.paginate(repo + "/commits/" + new_sha + "/check-runs?per_page=100")
        if checks and all(item.get("status") == "completed" for item in checks):
            terminal = True
            break
        if attempt < 59:
            time.sleep(5)
    check_summary = [{
        "name": item.get("name"), "status": item.get("status"),
        "conclusion": item.get("conclusion"), "url": item.get("html_url"),
    } for item in checks]
    failed = [item for item in checks if item.get("status") == "completed"
              and item.get("conclusion") not in {"success", "neutral", "skipped"}]
    if terminal and failed:
        status = "partial"
    elif terminal:
        status = "ok"
    else:
        status = "partial"
    return _result(op, status, {
        "pull_number": pull_number, "branch": branch,
        "previous_head_sha": p["expected_head_sha"], "head_sha": new_sha,
        "artifact_id": p["artifact_id"], "artifact_run_id": p["artifact_run_id"],
        "source_run_id": p["expected_source_run_id"], "patch_sha256": p["patch_sha256"],
        "metadata_sha256": p["metadata_sha256"], "changed_paths": paths,
        "change_count": len(paths), "patch_applied": True, "non_force_push": True,
        "default_branch_untouched": True, "readback_verified": True,
        "checks_terminal": terminal, "checks": check_summary,
        "patch_artifact": patch_source, "metadata_artifact": metadata_source,
    })

def _environment_config_sha256(environment: dict[str, Any]) -> str:
    visible = {
        "name": environment.get("name"),
        "protection_rules": environment.get("protection_rules") or [],
        "deployment_branch_policy": environment.get("deployment_branch_policy"),
        "can_admins_bypass": environment.get("can_admins_bypass"),
    }
    return hashlib.sha256(json.dumps(visible,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode("utf-8")).hexdigest()


def _environment_branch_policies(
    client: "GitHubClient", repo: str, name: str, environment: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    # GitHub exposes the deployment-branch-policies endpoint only when custom
    # branch policies are enabled. An Environment with no deployment policy
    # (or protected_branches=true) has a valid empty custom-policy inventory;
    # do not turn that state into a misleading 404.
    if environment is not None:
        policy=environment.get("deployment_branch_policy")
        if policy is None:
            return []
        if not isinstance(policy,dict) or type(policy.get("custom_branch_policies")) is not bool:
            raise TaskError("Environment deployment branch policy is malformed; refusing to infer an empty policy set")
        if policy["custom_branch_policies"] is False:
            return []
    path=repo+"/environments/"+urllib.parse.quote(name,safe="")+"/deployment-branch-policies"
    policies=client.paginate(path)
    if not isinstance(policies,list):
        raise TaskError("deployment branch policy read-back did not return a complete policy list")
    normalized=[]
    for item in policies:
        if not isinstance(item,dict) or type(item.get("id")) is not int or item["id"]<=0 or not isinstance(item.get("name"),str):
            raise TaskError("deployment branch policy read-back contains an invalid record")
        normalized.append({"id":item["id"],"name":item["name"]})
    return normalized


def _environment_matches_request(environment: dict[str, Any], params: dict[str, Any]) -> bool:
    if environment.get("name") != params["environment_name"]:
        return False
    if environment.get("deployment_branch_policy") != params["deployment_branch_policy"]:
        return False
    if environment.get("can_admins_bypass") is not params["can_admins_bypass"]:
        return False
    rules=environment.get("protection_rules") or []
    wait_timer=next((rule.get("wait_timer",0) for rule in rules if rule.get("type")=="wait_timer"),0)
    reviewer_rule=next((rule for rule in rules if rule.get("type")=="required_reviewers"),None)
    actual_reviewers=[]
    if reviewer_rule:
        for item in reviewer_rule.get("reviewers") or []:
            reviewer=item.get("reviewer") or {}
            actual_reviewers.append({"type":item.get("type"),"id":reviewer.get("id")})
    expected_reviewers=sorted(params["reviewers"],key=lambda item:(item["type"],item["id"]))
    actual_reviewers=sorted(actual_reviewers,key=lambda item:(item.get("type") or "",item.get("id") or 0))
    actual_prevent_self_review=bool(reviewer_rule and reviewer_rule.get("prevent_self_review",False))
    return (
        wait_timer == params["wait_timer"]
        and actual_prevent_self_review is params["prevent_self_review"]
        and actual_reviewers == expected_reviewers
    )


def _reconcile_environment_branch_policies(
    client: "GitHubClient", repo: str, name: str, desired_names: list[dict[str, str]]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    base=repo+"/environments/"+urllib.parse.quote(name,safe="")+"/deployment-branch-policies"
    submitted: list[dict[str, str]] = []
    current=_environment_branch_policies(client,repo,name)
    current_names={item["name"] for item in current}
    desired={item["name"] for item in desired_names}
    # Add before deleting so a failed addition never leaves the Environment with a wider policy.
    for pattern in sorted((item for item in desired_names if item["name"] not in current_names),key=lambda item:item["name"]):
        client.request("POST",base,{"name":pattern["name"],"type":pattern["type"]})
        submitted.append({"name":pattern["name"],"type":pattern["type"]})
    current=_environment_branch_policies(client,repo,name)
    current_names={item["name"] for item in current}
    if not desired.issubset(current_names):
        raise TaskError("deployment branch policy additions were not confirmed by read-back")
    for item in current:
        if item["name"] not in desired:
            client.request("DELETE",base+"/"+str(item["id"]))
    verified=_environment_branch_policies(client,repo,name)
    if {item["name"] for item in verified} != desired:
        raise TaskError("deployment branch policies differ from the requested exact set after reconciliation")
    return verified, submitted


def _assert_environment_unreferenced(client: "GitHubClient", repo: str, default_branch: str, environment_name: str) -> str:
    if not isinstance(default_branch,str) or not default_branch:
        raise TaskError("target repository default branch is unavailable; refusing environment deletion")
    ref_path=repo+"/git/ref/heads/"+urllib.parse.quote(default_branch,safe="/")
    ref=client.get(ref_path)
    commit_sha=((ref or {}).get("object") or {}).get("sha")
    if not isinstance(commit_sha,str) or not re.fullmatch(r"[0-9a-f]{40}",commit_sha):
        raise TaskError("could not resolve the exact default-branch commit for environment reference scan")
    tree=client.get(repo+"/git/trees/"+commit_sha+"?recursive=1")
    if not isinstance(tree,dict) or tree.get("truncated") is True or not isinstance(tree.get("tree"),list):
        raise TaskError("repository tree scan was incomplete; refusing environment deletion")
    candidates=[entry for entry in tree["tree"] if entry.get("type")=="blob" and isinstance(entry.get("path"),str)
        and (entry["path"].startswith(".github/workflows/") or entry["path"].startswith("templates/"))
        and entry["path"].lower().endswith((".yml",".yaml"))]
    if len(candidates)>200:
        raise TaskError("workflow/template scan exceeds 200 files; refusing environment deletion")
    total_bytes=0
    for entry in candidates:
        if not isinstance(entry.get("sha"),str) or not re.fullmatch(r"[0-9a-f]{40}",entry["sha"]):
            raise TaskError("workflow/template tree entry has an invalid blob SHA; refusing environment deletion")
        blob=client.get(repo+"/git/blobs/"+entry["sha"])
        if not isinstance(blob,dict) or blob.get("encoding")!="base64" or not isinstance(blob.get("content"),str):
            raise TaskError("workflow/template blob could not be inspected; refusing environment deletion")
        try:
            content=base64.b64decode(blob["content"],validate=False).decode("utf-8")
        except (ValueError,UnicodeDecodeError) as exc:
            raise TaskError("workflow/template source is not inspectable UTF-8; refusing environment deletion") from exc
        total_bytes+=len(content.encode("utf-8"))
        if total_bytes>5_000_000:
            raise TaskError("workflow/template scan exceeds 5 MB; refusing environment deletion")
        if environment_name in content:
            raise TaskError("environment name is still referenced by workflow/template file "+entry["path"]+"; refusing deletion")
    return commit_sha


def _read_text_file_at_commit(client: GitHubClient, repo: str, path: str, commit_sha: str) -> str:
    commit = client.get(repo + "/commits/" + _segment(commit_sha, "commit SHA"))
    if not isinstance(commit, dict) or commit.get("sha") != commit_sha:
        raise TaskError("release source commit does not resolve to the exact requested SHA")
    encoded = client.get(repo + "/contents/" + urllib.parse.quote(path, safe="/") + "?ref=" + commit_sha)
    if not isinstance(encoded, dict) or encoded.get("encoding") != "base64" or not isinstance(encoded.get("content"), str):
        raise TaskError(f"{path} at the exact release commit is missing or not base64 encoded")
    try:
        # GitHub may wrap Contents API Base64 payloads with CR/LF transport line breaks.
        # Remove only those characters; keep strict Base64 and UTF-8 validation.
        encoded_content = encoded["content"].replace("\r", "").replace("\n", "")
        raw = base64.b64decode(encoded_content, validate=True)
        return raw.decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise TaskError(f"{path} at the exact release commit is not valid UTF-8 content") from exc


def _version_marker_at_commit(client: GitHubClient, repo: str, commit_sha: str, version_file: str = "VERSION") -> str:
    version = _read_text_file_at_commit(client, repo, version_file, commit_sha).strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", version):
        raise TaskError("VERSION at the exact release commit is not a valid semantic version marker")
    return version


def _get_with_transient_404_retry(
    client: GitHubClient, path: str, *, attempts: int = 5, delay_seconds: int = 1
) -> dict[str, Any]:
    """Poll a just-created GitHub resource for bounded read-after-write visibility."""
    for attempt in range(attempts):
        try:
            value = client.get(path)
        except GitHubAPIError as exc:
            if exc.status != 404 or attempt == attempts - 1:
                raise
            time.sleep(delay_seconds)
            continue
        if not isinstance(value, dict):
            raise TaskError("GitHub read-back returned an invalid object")
        return value
    raise TaskError("GitHub resource did not become visible after bounded read-after-write polling")


def _resolve_tag_commit(client: GitHubClient, repo: str, tag_name: str) -> str:
    ref_path = _git_reference_path(repo, "tags", tag_name)
    tag_ref = client.get(ref_path)
    obj = tag_ref.get("object") if isinstance(tag_ref, dict) else None
    if not isinstance(obj, dict) or not isinstance(obj.get("sha"), str):
        raise TaskError("existing tag ref does not contain a valid object")
    if obj.get("type") == "tag":
        tag_object = client.get(repo + "/git/tags/" + _segment(obj["sha"], "tag object SHA"))
        obj = tag_object.get("object") if isinstance(tag_object, dict) else None
    if not isinstance(obj, dict) or obj.get("type") != "commit" or not isinstance(obj.get("sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", obj["sha"]):
        raise TaskError("release tag must resolve to one full commit SHA")
    commit = client.get(repo + "/commits/" + obj["sha"])
    if not isinstance(commit, dict) or commit.get("sha") != obj["sha"]:
        raise TaskError("release tag peeled commit failed exact SHA read-back")
    return obj["sha"]


def _release_tag_suffix_at_commit(client: GitHubClient, repo: str, commit_sha: str, params: dict[str, Any]) -> str:
    version_code_file = params.get("version_code_file")
    if not version_code_file:
        return params.get("tag_suffix", "")
    value = _read_text_file_at_commit(client, repo, version_code_file, commit_sha).strip()
    if not re.fullmatch(r"[1-9][0-9]{0,9}", value) or int(value) > 2_100_000_000:
        raise TaskError("release versionCode marker must be a positive Android versionCode")
    expected_suffix = "-code." + value
    if params.get("tag_suffix", expected_suffix) != expected_suffix:
        raise TaskError("release tag suffix does not match the exact versionCode marker")
    return expected_suffix


def _changelog_heading_at_commit(client: GitHubClient, repo: str, commit_sha: str, version: str, changelog_file: str = "CHANGELOG.md") -> str:
    changelog = _read_text_file_at_commit(client, repo, changelog_file, commit_sha)
    pattern = re.compile(r"(?m)^## \[" + re.escape(version) + r"\](?:\s+.*)?$")
    matches = pattern.findall(changelog)
    if len(matches) != 1:
        raise TaskError("CHANGELOG.md must contain exactly one section for the release VERSION")
    return matches[0]


def _release_bundle_artifact_files(client: GitHubClient, request: GatewayRequest, token: str) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Download one exact successful artifact once and verify every declared asset."""
    p = request.params
    repo = _repo_path(request)
    run_id = p["artifact_run_id"]
    run = client.get(f"{repo}/actions/runs/{run_id}")
    if not isinstance(run, dict):
        raise TaskError("release artifact workflow run metadata is malformed")
    run_repo = (run.get("repository") or {}).get("full_name") if isinstance(run, dict) else None
    if str(run_repo or "").casefold() != request.repository.casefold():
        raise TaskError("release artifact workflow run does not belong to the exact target repository")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise TaskError("release artifact workflow run must be completed successfully")
    workflow_evidence = _verify_release_bundle_workflow_binding(client, repo, run, p)
    artifacts = client.paginate(f"{repo}/actions/runs/{run_id}/artifacts")
    matches = [item for item in artifacts if item.get("name") == p["artifact_name"]]
    if len(matches) != 1:
        raise TaskError("artifact name must resolve to exactly one artifact in the exact workflow run")
    artifact = matches[0]
    if artifact.get("expired") is not False:
        raise TaskError("release artifact is expired or its expiry state is unknown")
    if type(artifact.get("size_in_bytes")) is not int or not 0 < artifact["size_in_bytes"] <= 100_000_000:
        raise TaskError("release artifact archive exceeds the 100 MB compressed-size limit")
    with tempfile.TemporaryDirectory(prefix="gateway-release-bundle-") as directory:
        root = Path(directory).resolve()
        env = os.environ.copy()
        env["GH_TOKEN"] = token
        env["GH_PROMPT_DISABLED"] = "1"
        command = ["gh", "run", "download", str(run_id), "--repo", request.repository,
                   "--name", p["artifact_name"], "--dir", str(root)]
        try:
            subprocess.run(command, check=True, env=env, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=180)
        except (OSError, subprocess.SubprocessError) as exc:
            raise TaskError("the exact release workflow artifact could not be downloaded") from exc
        files: dict[str, bytes] = {}
        total_size = 0
        for item in p["assets"]:
            relative = PurePosixPath(item["artifact_path"])
            if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
                raise TaskError("release asset path is not a safe relative POSIX path")
            candidate = root.joinpath(*relative.parts)
            current = root
            for part in relative.parts:
                current = current / part
                if current.is_symlink():
                    raise TaskError("release artifact paths containing symlinks are not accepted")
            resolved = candidate.resolve()
            try:
                resolved.relative_to(root)
            except ValueError as exc:
                raise TaskError("release artifact path escapes the extraction directory") from exc
            if not resolved.is_file():
                raise TaskError("a declared release asset is missing from the exact artifact")
            size = resolved.stat().st_size
            total_size += size
            if size <= 0 or size > 100_000_000 or total_size > 200_000_000:
                raise TaskError("release bundle assets exceed their per-file or aggregate size limit")
            raw = resolved.read_bytes()
            if hashlib.sha256(raw).hexdigest() != item["sha256"]:
                raise TaskError("release asset SHA-256 does not match the declared manifest")
            files[item["name"]] = raw
    return files, {
        "artifact_id": artifact.get("id"),
        "artifact_name": artifact.get("name"),
        "workflow_run_id": run_id,
        "source_sha": p["target_sha"],
        **workflow_evidence,
        "asset_count": len(files),
        "total_size": total_size,
    }


def _verify_release_bundle_workflow_binding(client: GitHubClient, repo: str, run: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """Bind the workflow definition to the current default branch separately from the source tag."""
    binding = params.get("workflow_binding")
    if binding is None:
        if run.get("head_sha") != params["target_sha"]:
            raise TaskError("release artifact workflow run head SHA must equal the immutable release tag target")
        return {"workflow_sha": run.get("head_sha"), "workflow_path": run.get("path"),
                "workflow_branch": run.get("head_branch")}
    if run.get("head_sha") != binding["sha"]:
        raise TaskError("release artifact workflow run head SHA does not match workflow_binding.sha")
    if run.get("event") != "workflow_dispatch":
        raise TaskError("a split workflow/source release must use a workflow_dispatch run")
    if run.get("path") != binding["path"]:
        raise TaskError("release artifact workflow path does not match workflow_binding.path")
    repository = client.get(repo)
    default_branch = repository.get("default_branch") if isinstance(repository, dict) else None
    if not isinstance(default_branch, str) or not default_branch:
        raise TaskError("target repository default branch could not be verified")
    if run.get("head_branch") != default_branch:
        raise TaskError("release workflow must run from the exact current default branch")
    branch = client.get(repo + "/branches/" + urllib.parse.quote(default_branch, safe=""))
    default_sha = (branch.get("commit") or {}).get("sha") if isinstance(branch, dict) else None
    if not isinstance(default_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", default_sha):
        raise TaskError("live default branch head SHA could not be verified")
    comparison = client.get(repo + "/compare/" + binding["sha"] + "..." + default_sha)
    if (not isinstance(comparison, dict) or comparison.get("status") not in {"ahead", "identical"}
            or comparison.get("behind_by") != 0):
        raise TaskError("workflow SHA must remain reachable from the live default branch")
    return {"workflow_sha": run.get("head_sha"), "workflow_path": run.get("path"),
            "workflow_branch": run.get("head_branch"), "default_branch_sha": default_sha}


def _json_field_value(document: dict[str, Any], field_path: str) -> Any:
    """Read one contract-validated dotted JSON field path without dynamic evaluation."""
    current: Any = document
    for segment in field_path.split("."):
        if not isinstance(current, dict) or segment not in current:
            raise TaskError("release provenance JSON is missing a declared field")
        current = current[segment]
    return current


def _verify_release_bundle_provenance(files: dict[str, bytes], params: dict[str, Any],
                                      repository: str, version: str, version_code: str) -> None:
    """Verify both artifact provenance documents bind the exact run and immutable release source."""
    binding = params.get("workflow_binding")
    if binding is None:
        return

    def load_document(config: dict[str, Any], label: str) -> dict[str, Any]:
        raw = files.get(config["asset_name"])
        if not isinstance(raw, bytes):
            raise TaskError(f"release {label} asset is missing from the verified artifact")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TaskError(f"release {label} asset is not valid UTF-8 JSON") from exc
        if not isinstance(document, dict) or document.get("schemaVersion") != config["schema_version"]:
            raise TaskError(f"release {label} schema version does not match the declared contract")
        return document

    expected = {
        "source_sha": params["target_sha"],
        "workflow_run_id": str(params["artifact_run_id"]),
        "release_tag": params["tag_name"],
    }
    provenance_config = binding["provenance"]
    provenance = load_document(provenance_config, "provenance")
    for field, key in (("source_sha_field", "source_sha"),
                       ("workflow_run_id_field", "workflow_run_id"),
                       ("release_tag_field", "release_tag")):
        if str(_json_field_value(provenance, provenance_config[field])).casefold() != expected[key].casefold():
            raise TaskError(f"release provenance {key} does not match the exact target request")

    manifest_config = binding["manifest"]
    manifest = load_document(manifest_config, "manifest")
    for field, key in (("source_sha_field", "source_sha"),
                       ("workflow_run_id_field", "workflow_run_id"),
                       ("release_tag_field", "release_tag")):
        if str(_json_field_value(manifest, manifest_config[field])).casefold() != expected[key].casefold():
            raise TaskError(f"release manifest {key} does not match the exact target request")
    if str(_json_field_value(manifest, manifest_config["repository_field"])).casefold() != repository.casefold():
        raise TaskError("release manifest repository does not match the exact target repository")
    if str(_json_field_value(manifest, manifest_config["version_field"])) != version:
        raise TaskError("release manifest version does not match the exact source version marker")
    if str(_json_field_value(manifest, manifest_config["version_code_field"])) != version_code:
        raise TaskError("release manifest versionCode does not match the exact source versionCode marker")


def _publish_release_bundle(client: GitHubClient, request: GatewayRequest, token: str) -> dict[str, Any]:
    """Create/resume, verify, and publish a complete immutable release bundle."""
    p = request.params
    repo = _repo_path(request)
    tag_commit = _resolve_tag_commit(client, repo, p["tag_name"])
    if tag_commit != p["target_sha"]:
        raise TaskError("release tag does not resolve to the exact requested target SHA")
    version = _version_marker_at_commit(client, repo, tag_commit, p.get("version_file", "VERSION"))
    expected_prerelease = "-" in version
    tag_prefix = p.get("tag_prefix", "v")
    tag_suffix = _release_tag_suffix_at_commit(client, repo, tag_commit, p)
    if p["tag_name"] != tag_prefix + version + tag_suffix:
        raise TaskError("release tag must exactly match the configured version marker and tag template")
    changelog_heading = _changelog_heading_at_commit(client, repo, tag_commit, version, p.get("changelog_file", "CHANGELOG.md"))
    if changelog_heading not in p["body"]:
        raise TaskError("release notes must include the exact matching CHANGELOG.md section heading")
    files, artifact_source = _release_bundle_artifact_files(client, request, token)
    if p.get("workflow_binding") is not None:
        version_code = _read_text_file_at_commit(client, repo, p["version_code_file"], tag_commit).strip()
        _verify_release_bundle_provenance(files, p, request.repository, version, version_code)
    existing = [item for item in client.paginate(repo + "/releases") if item.get("tag_name") == p["tag_name"]]
    if len(existing) > 1:
        raise TaskError("multiple Releases already reference the requested tag")
    if existing:
        release = existing[0]
        if (release.get("name") != p["tag_name"] or release.get("body") != p["body"]
                or release.get("prerelease") is not expected_prerelease
                 ):
            raise TaskError("an existing Release for this tag has conflicting immutable metadata")
        release_id = release.get("id")
        if type(release_id) is not int or release_id <= 0:
            raise TaskError("existing Release has no valid numeric ID")
    else:
        created, _ = client.request("POST", repo + "/releases", {
            "tag_name": p["tag_name"], "name": p["tag_name"], "draft": True,
            "prerelease": expected_prerelease, "body": p["body"], "target_commitish": tag_commit,
        })
        if not isinstance(created, dict) or type(created.get("id")) is not int or created["id"] <= 0:
            raise TaskError("draft Release creation did not return a valid Release ID")
        release_id = created["id"]
    release_path = repo + "/releases/" + str(release_id)
    release = client.get(release_path)
    if (release.get("id") != release_id or release.get("tag_name") != p["tag_name"]
            or release.get("name") != p["tag_name"] or release.get("body") != p["body"]
            or release.get("prerelease") is not expected_prerelease):
        raise TaskError("draft Release failed exact metadata read-after-write verification")
    declared = {item["name"]: item for item in p["assets"]}
    remote_assets = {item.get("name"): item for item in (release.get("assets") or [])}
    if set(remote_assets) - set(declared):
        raise TaskError("Release contains undeclared assets; refusing to publish an ambiguous bundle")
    for item in p["assets"]:
        raw = files[item["name"]]
        remote = remote_assets.get(item["name"])
        if remote is not None:
            expected_digest = "sha256:" + item["sha256"]
            if remote.get("size") != len(raw) or remote.get("digest") not in {expected_digest, item["sha256"]}:
                raise TaskError("an existing Release asset conflicts with the exact artifact manifest")
            continue
        if release.get("draft") is not True:
            raise TaskError("published Release is missing a declared asset; refusing mutation")
        query = urllib.parse.urlencode({"name": item["name"]})
        client.request("POST", f"/repos/{request.repository}/releases/{release_id}/assets?{query}",
                       host=UPLOAD_API, content_type=item["content_type"], raw=raw)
        release = client.get(release_path)
        uploaded = next((asset for asset in (release.get("assets") or [])
                         if asset.get("name") == item["name"]), None)
        if (not uploaded or uploaded.get("size") != len(raw)
                or uploaded.get("digest") not in {"sha256:" + item["sha256"], item["sha256"]}):
            raise TaskError("uploaded Release asset failed exact size and SHA-256 read-after-write verification")
        remote_assets[item["name"]] = uploaded
    release = client.get(release_path)
    remote_assets = {item.get("name"): item for item in (release.get("assets") or [])}
    if set(remote_assets) != set(declared):
        raise TaskError("final Release asset inventory does not exactly match the declared manifest")
    asset_results = []
    for name, item in declared.items():
        remote = remote_assets[name]
        if remote.get("size") != len(files[name]) or remote.get("digest") not in {"sha256:" + item["sha256"], item["sha256"]}:
            raise TaskError("final Release asset digest verification failed")
        asset_results.append({"name": name, "size": remote["size"], "sha256": item["sha256"],
                              "asset_id": remote.get("id"), "remote_digest_verified": True})
    if release.get("draft") is True:
        client.request("PATCH", release_path, {"draft": False})
    elif release.get("draft") is not False:
        raise TaskError("Release draft state must be an explicit boolean")
    final = client.get(release_path)
    if (final.get("id") != release_id or final.get("tag_name") != p["tag_name"]
            or final.get("name") != p["tag_name"] or final.get("body") != p["body"]
            or final.get("prerelease") is not expected_prerelease or final.get("draft") is not False):
        raise TaskError("published Release failed exact final metadata read-back")
    if _resolve_tag_commit(client, repo, p["tag_name"]) != tag_commit:
        raise TaskError("release tag target changed during bundle publication")
    return _result("rest.releases.publish_bundle", "ok", {
        "release_id": release_id, "html_url": final.get("html_url"),
        "tag_name": p["tag_name"], "target_sha": tag_commit, "version": version,
        "prerelease": expected_prerelease, "draft": False, "verified": True,
        "assets": asset_results, "artifact": artifact_source,
        "idempotency_key": p["idempotency_key"],
    })


def _release_workflow_artifact_inventory(
    client: GitHubClient, request: GatewayRequest, token: str, workflow_id: int,
    tag_name: str, target_sha: str, artifact_name: str, timeout_seconds: int,
    retry_predecessor: dict[str, Any] | None = None,
) -> tuple[int, dict[str, bytes], list[dict[str, str]], dict[str, Any]]:
    """Dispatch or reconcile the exact tag-bound workflow, then inventory its named artifact."""
    repo = _repo_path(request)
    workflows = client.paginate(repo + "/actions/workflows")
    matches = [item for item in workflows if item.get("path") == request.params["workflow_path"]
               and item.get("state") == "active"]
    if len(matches) != 1 or matches[0].get("id") != workflow_id:
        raise TaskError("release workflow identity is not unique and active")
    endpoint = f"{repo}/actions/workflows/{workflow_id}/runs?branch={urllib.parse.quote(tag_name, safe='')}&per_page=100"
    started_at = time.monotonic()
    deadline = started_at + timeout_seconds
    expected_run_path = request.params["workflow_path"]

    def exact_run() -> dict[str, Any] | None:
        runs = client.paginate(endpoint)
        if retry_predecessor is not None and any(
            not isinstance(item, dict)
            or item.get("head_branch") != tag_name
            or item.get("head_sha") != target_sha
            or item.get("workflow_id") != workflow_id
            for item in runs
        ):
            raise TaskError("unexpected workflow run for the immutable release tag appeared after reconciliation")
        candidates = [
            item for item in runs
            if item.get("head_branch") == tag_name and item.get("head_sha") == target_sha
            and item.get("workflow_id") == workflow_id
        ]
        exact_dispatches = []
        tag_pushes = []
        other_dispatches = []
        unexpected_events = []
        for candidate in candidates:
            if str(candidate.get("path") or "").split("@", 1)[0] != expected_run_path:
                raise TaskError("release workflow run does not match the exact active workflow path")
            event = candidate.get("event")
            if event == "workflow_dispatch":
                correlation = candidate.get("display_title") or candidate.get("name") or ""
                if isinstance(correlation, str) and request.request_id in correlation:
                    exact_dispatches.append(candidate)
                else:
                    other_dispatches.append(candidate)
                continue
            if event == "push":
                tag_pushes.append(candidate)
            else:
                unexpected_events.append(candidate)

        if retry_predecessor is not None:
            failed_run_id = retry_predecessor.get("failed_run_id")
            if type(failed_run_id) is not int or len(tag_pushes) != 1 or tag_pushes[0].get("id") != failed_run_id:
                raise TaskError("retry may ignore only the exact predecessor tag-push run")
            if other_dispatches or unexpected_events:
                raise TaskError("unexpected historical release workflow runs make retry ambiguous")
            predecessor_run = client.get(f"{repo}/actions/runs/{failed_run_id}")
            reuse_successful_artifact = retry_predecessor.get("reuse_successful_artifact") is True
            if (
                not isinstance(predecessor_run, dict)
                or predecessor_run.get("id") != failed_run_id
                or predecessor_run.get("workflow_id") != workflow_id
                or predecessor_run.get("path") != expected_run_path
                or predecessor_run.get("event") != "push"
                or predecessor_run.get("status") != "completed"
                or predecessor_run.get("head_branch") != tag_name
                or predecessor_run.get("head_sha") != target_sha
                or predecessor_run.get("run_attempt") != 1
            ):
                raise TaskError("predecessor tag-push run no longer matches its verified receipt")
            predecessor_artifacts = client.paginate(f"{repo}/actions/runs/{failed_run_id}/artifacts")
            if reuse_successful_artifact:
                expected_artifact_id = retry_predecessor.get("artifact_id")
                expected_artifact_size = retry_predecessor.get("artifact_size_in_bytes")
                if (
                    predecessor_run.get("conclusion") != "success"
                    or not isinstance(predecessor_artifacts, list)
                    or len(predecessor_artifacts) != 1
                    or type(expected_artifact_id) is not int or expected_artifact_id <= 0
                    or type(expected_artifact_size) is not int or expected_artifact_size <= 0
                ):
                    raise TaskError("successful predecessor run or reusable artifact inventory is not exact")
                artifact = predecessor_artifacts[0]
                if (
                    not isinstance(artifact, dict)
                    or artifact.get("id") != expected_artifact_id
                    or artifact.get("name") != request.params.get("artifact_name")
                    or artifact.get("expired") is not False
                    or artifact.get("size_in_bytes") != expected_artifact_size
                ):
                    raise TaskError("predecessor successful-run artifact changed after reconciliation")
                return predecessor_run
            if predecessor_run.get("conclusion") not in {"failure", "cancelled"}:
                raise TaskError("predecessor tag-push run is not the verified failed or cancelled run")
            expected_artifact_count = retry_predecessor.get("artifact_count")
            if not isinstance(predecessor_artifacts, list) or len(predecessor_artifacts) != expected_artifact_count:
                raise TaskError("predecessor failed-run artifact inventory changed after reconciliation")
            for artifact in predecessor_artifacts:
                if (
                    not isinstance(artifact, dict)
                    or type(artifact.get("id")) is not int or artifact.get("id") <= 0
                    or artifact.get("name") != request.params.get("artifact_name")
                    or artifact.get("expired") is not True
                    or type(artifact.get("size_in_bytes")) is not int
                    or artifact.get("size_in_bytes") <= 0
                ):
                    raise TaskError("predecessor failed-run artifact is not the exact expired distribution artifact")
        if len(exact_dispatches) > 1:
            raise TaskError("multiple release workflow runs match the exact Gateway request, tag, and source SHA")
        if exact_dispatches:
            return exact_dispatches[0]
        if retry_predecessor is not None:
            return None
        if len(tag_pushes) > 1:
            raise TaskError("multiple tag-push workflow runs match the exact tag and source SHA")
        return tag_pushes[0] if tag_pushes else None

    # Allow a tag-push event to win when the hosting platform emits one for the ref creation.
    # GitHub API ref creation does not reliably emit that event, so dispatch the same workflow
    # on the immutable tag when no exact push run appears during this short grace window.
    grace_deadline = min(deadline, started_at + min(30, max(10, timeout_seconds // 20)))
    selected_run: dict[str, Any] | None = None
    if retry_predecessor is not None:
        selected_run = exact_run()
    else:
        while time.monotonic() < grace_deadline:
            selected_run = exact_run()
            if selected_run:
                break
            time.sleep(5)

    dispatched = False
    dispatch_outcome_ambiguous = False
    dispatch_run_id: int | None = None
    dispatch_html_url: str | None = None

    def exact_dispatch_run(candidate: Any, expected_run_id: int, expected_html_url: str) -> bool | None:
        """Return True for exact identity, False for a conflict, or None for incomplete API metadata."""
        if not isinstance(candidate, dict):
            return None
        expected_fields = (
            ("id", expected_run_id),
            ("workflow_id", workflow_id),
            ("event", "workflow_dispatch"),
            ("head_branch", tag_name),
            ("head_sha", target_sha),
            ("html_url", expected_html_url),
        )
        for field, expected in expected_fields:
            observed = candidate.get(field)
            if observed in (None, ""):
                return None
            if observed != expected:
                return False
        observed_path = candidate.get("path")
        if not isinstance(observed_path, str) or not observed_path:
            return None
        if observed_path.split("@", 1)[0] != expected_run_path:
            return False
        repository_info = candidate.get("repository")
        if not isinstance(repository_info, dict) or not repository_info.get("full_name"):
            return None
        if str(repository_info["full_name"]).casefold() != request.repository.casefold():
            return False
        correlation = candidate.get("display_title") or candidate.get("name")
        if not isinstance(correlation, str) or not correlation:
            return None
        if request.request_id not in correlation:
            return False
        return True

    if selected_run is None:
        tag_input = request.params.get("tag_input", "tag")
        dispatch_payload = {
            "ref": tag_name,
            "inputs": {
                "gateway_request_id": request.request_id,
                tag_input: tag_name,
            },
            "return_run_details": True,
        }
        try:
            dispatch_response, _ = client.request(
                "POST",
                f"{repo}/actions/workflows/{workflow_id}/dispatches",
                dispatch_payload,
                api_version="2026-03-10",
            )
            dispatched = True
            if isinstance(dispatch_response, dict) and "workflow_run_id" in dispatch_response:
                candidate_id = dispatch_response.get("workflow_run_id")
                run_url = dispatch_response.get("run_url")
                html_url = dispatch_response.get("html_url")
                expected_run_url = (
                    f"https://api.github.com/repos/{request.repository}/actions/runs/{candidate_id}"
                )
                expected_html_url = f"https://github.com/{request.repository}/actions/runs/{candidate_id}"
                if (
                    type(candidate_id) is not int or candidate_id <= 0
                    or run_url != expected_run_url or html_url != expected_html_url
                ):
                    raise TaskError(
                        "release workflow dispatch returned incomplete or mismatched exact run details; no second dispatch was attempted"
                    )
                dispatch_run_id = candidate_id
                dispatch_html_url = html_url
                for attempt in range(5):
                    try:
                        candidate = client.get(f"{repo}/actions/runs/{dispatch_run_id}")
                    except GitHubAPIError as read_error:
                        if read_error.status == 404:
                            if attempt < 4:
                                time.sleep(1)
                                continue
                            break
                        raise TaskError(
                            "release workflow dispatch was accepted but exact run read-back failed; no second dispatch was attempted"
                        ) from read_error
                    except Exception as read_error:
                        raise TaskError(
                            "release workflow dispatch was accepted but exact run read-back failed; no second dispatch was attempted"
                        ) from read_error
                    identity_state = exact_dispatch_run(candidate, dispatch_run_id, dispatch_html_url)
                    if identity_state is False:
                        raise TaskError(
                            "release workflow dispatch returned conflicting exact-run identity; no second dispatch was attempted"
                        )
                    if identity_state is True:
                        selected_run = candidate
                        break
                    if attempt < 4:
                        time.sleep(1)
                if selected_run is None:
                    raise TaskError(
                        "release workflow dispatch was accepted but exact-run metadata remained incomplete after five bounded reads; no second dispatch was attempted"
                    )
        except GitHubAPIError as dispatch_error:
            if dispatch_error.status not in {409, 422} and dispatch_error.status is not None and dispatch_error.status < 500:
                raise
            dispatch_outcome_ambiguous = True
            # A dispatch response can be ambiguous. Read for the exact correlated run;
            # never issue a second dispatch after an ambiguous response.
            for attempt in range(6):
                selected_run = exact_run()
                if selected_run is not None:
                    break
                if attempt < 5:
                    time.sleep(5)
            if selected_run is None:
                raise TaskError("workflow dispatch outcome is ambiguous; no second dispatch was attempted") from dispatch_error

    while time.monotonic() < deadline:
        if selected_run is None or selected_run.get("status") != "completed":
            if dispatch_run_id is not None and dispatch_html_url is not None:
                try:
                    candidate = client.get(f"{repo}/actions/runs/{dispatch_run_id}")
                except GitHubAPIError as read_error:
                    if read_error.status != 404:
                        raise TaskError("exact release workflow run polling failed; no second dispatch was attempted") from read_error
                    candidate = None
                except Exception as read_error:
                    raise TaskError("exact release workflow run polling failed; no second dispatch was attempted") from read_error
                if candidate is not None:
                    identity_state = exact_dispatch_run(candidate, dispatch_run_id, dispatch_html_url)
                    if identity_state is False:
                        raise TaskError("exact release workflow run identity conflicted during polling")
                    selected_run = candidate if identity_state is True else None
            else:
                candidate = exact_run()
                if candidate is not None:
                    selected_run = candidate
        if selected_run:
            if selected_run.get("status") == "completed":
                if selected_run.get("conclusion") != "success":
                    raise TaskError("exact tag-bound release distribution workflow failed")
                break
            if selected_run.get("status") not in {"queued", "in_progress"}:
                raise TaskError("exact tag-bound release workflow has an unknown state")
        time.sleep(5)

    if not selected_run or selected_run.get("status") != "completed" or selected_run.get("conclusion") != "success":
        raise TaskError("exact tag-bound release distribution workflow did not complete successfully before timeout")
    run_id = selected_run.get("id")
    if type(run_id) is not int or run_id <= 0:
        raise TaskError("successful release workflow run has no valid numeric ID")
    run = None
    for attempt in range(5):
        try:
            candidate = client.get(f"{repo}/actions/runs/{run_id}")
        except GitHubAPIError as read_error:
            if read_error.status == 404 and attempt < 4:
                time.sleep(1)
                continue
            raise TaskError("completed release workflow run could not be read by its exact ID") from read_error
        if not isinstance(candidate, dict):
            if attempt < 4:
                time.sleep(1)
                continue
            raise TaskError("completed release workflow run metadata remained incomplete after five bounded reads")
        required_fields = ("id", "workflow_id", "event", "head_branch", "head_sha", "path",
                           "run_attempt", "status", "conclusion")
        if any(candidate.get(field) in (None, "") for field in required_fields):
            if attempt < 4:
                time.sleep(1)
                continue
            raise TaskError("completed release workflow run metadata remained incomplete after five bounded reads")
        if (candidate.get("id") != run_id or candidate.get("head_sha") != target_sha
                or candidate.get("head_branch") != tag_name or candidate.get("workflow_id") != workflow_id
                or candidate.get("event") not in {"push", "workflow_dispatch"}
                or candidate.get("run_attempt") != 1
                or str(candidate.get("path") or "").split("@", 1)[0] != expected_run_path):
            raise TaskError("release workflow run failed exact tag, source, workflow, or event identity read-back")
        if candidate.get("event") == "workflow_dispatch":
            identity_state = exact_dispatch_run(
                candidate, run_id, f"https://github.com/{request.repository}/actions/runs/{run_id}"
            )
            if identity_state is False:
                raise TaskError("completed release workflow dispatch run is not correlated to the exact Gateway request")
            if identity_state is None:
                if attempt < 4:
                    time.sleep(1)
                    continue
                raise TaskError("completed release workflow dispatch correlation metadata remained incomplete after five bounded reads")
        else:
            repository_info = candidate.get("repository")
            if isinstance(repository_info, dict) and repository_info.get("full_name") and str(repository_info["full_name"]).casefold() != request.repository.casefold():
                raise TaskError("completed tag-push release workflow run belongs to a different repository")
            html_url = candidate.get("html_url")
            expected_html_url = f"https://github.com/{request.repository}/actions/runs/{run_id}"
            if html_url not in (None, "") and html_url != expected_html_url:
                raise TaskError("completed tag-push release workflow run has a conflicting canonical URL")
        if candidate.get("status") != "completed":
            if candidate.get("status") in {"queued", "in_progress"} and attempt < 4:
                time.sleep(1)
                continue
            raise TaskError("release workflow run did not reach a completed state")
        if candidate.get("conclusion") != "success":
            raise TaskError("exact tag-bound release distribution workflow did not succeed")
        run = candidate
        break
    if run is None:
        raise TaskError("completed release workflow run could not be verified after five bounded reads")
    artifacts = client.paginate(f"{repo}/actions/runs/{run_id}/artifacts")
    matches = [item for item in artifacts if item.get("name") == artifact_name]
    if len(matches) != 1 or matches[0].get("expired") is not False:
        raise TaskError("release workflow must produce exactly one unexpired artifact with the declared name")
    artifact = matches[0]
    if type(artifact.get("size_in_bytes")) is not int or not 0 < artifact["size_in_bytes"] <= 100_000_000:
        raise TaskError("release workflow artifact exceeds the 100 MB compressed-size limit")
    with tempfile.TemporaryDirectory(prefix="gateway-release-workflow-") as directory:
        root = Path(directory).resolve()
        env = os.environ.copy()
        env["GH_TOKEN"] = token
        env["GH_PROMPT_DISABLED"] = "1"
        try:
            subprocess.run(["gh", "run", "download", str(run_id), "--repo", request.repository,
                            "--name", artifact_name, "--dir", str(root)],
                           check=True, env=env, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=180)
        except (OSError, subprocess.SubprocessError) as exc:
            raise TaskError("the exact release workflow artifact could not be downloaded") from exc
        paths = sorted(root.rglob("*"))
        files: dict[str, bytes] = {}
        assets: list[dict[str, str]] = []
        total_size = 0
        for path in paths:
            if path.is_symlink():
                raise TaskError("release workflow artifact contains a symlink")
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            name = path.name
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name) or name in files:
                raise TaskError("release workflow artifact contains unsafe or duplicate asset names")
            size = path.stat().st_size
            total_size += size
            if size <= 0 or size > 100_000_000 or total_size > 200_000_000:
                raise TaskError("release workflow assets exceed per-file or aggregate size limits")
            raw = path.read_bytes()
            files[name] = raw
            suffix = path.suffix.lower()
            content_type = {"SHA256SUMS": "text/plain"}.get(name, {
                ".zip": "application/zip", ".gz": "application/gzip",
                ".json": "application/json", ".txt": "text/plain",
                ".tar": "application/x-tar", ".sha256": "text/plain",
            }.get(suffix, "application/octet-stream"))
            assets.append({"name": name, "content_type": content_type,
                           "artifact_path": relative, "sha256": hashlib.sha256(raw).hexdigest()})
        if not 1 <= len(assets) <= 20:
            raise TaskError("release workflow artifact must contain between 1 and 20 regular files")
    return run_id, files, assets, {
        "workflow_id": workflow_id, "workflow_path": request.params["workflow_path"],
        "workflow_run_id": run_id, "artifact_id": artifact.get("id"),
        "artifact_name": artifact_name, "source_sha": target_sha,
        "event": run.get("event"), "dispatch_requested": dispatched,
        "dispatch_outcome_ambiguous": dispatch_outcome_ambiguous,
        "tag_input": request.params.get("tag_input", "tag"),
        "retry_of_issue_number": request.params.get("retry_of_issue_number"),
        "ignored_failed_tag_push_run_id": retry_predecessor.get("failed_run_id") if retry_predecessor else None,
        "reused_successful_tag_push_run": bool(retry_predecessor and retry_predecessor.get("reuse_successful_artifact") is True),
        "idempotency_claim_reused": retry_predecessor is not None,
        "asset_count": len(assets), "total_size": total_size,
    }



def _load_release_retry_predecessor(
    gateway_token: str | None,
    request: GatewayRequest,
    source_issue_number: int | None,
) -> dict[str, Any]:
    params = request.params
    retry_issue_number = params.get("retry_of_issue_number")
    if (
        type(source_issue_number) is not int or source_issue_number <= 0
        or type(retry_issue_number) is not int or retry_issue_number <= 0
        or retry_issue_number == source_issue_number
    ):
        raise TaskError("release retry requires distinct positive current and predecessor Issue numbers")
    gateway_repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not isinstance(gateway_repository, str) or gateway_repository.count("/") != 1 or not gateway_token:
        raise TaskError("release retry requires a Gateway Issue read token and repository identity")
    gateway_client = GitHubClient(gateway_token)
    try:
        predecessor_issue = gateway_client.get(f"/repos/{gateway_repository}/issues/{retry_issue_number}")
        predecessor_comments = gateway_client.paginate(
            f"/repos/{gateway_repository}/issues/{retry_issue_number}/comments?per_page=100"
        )
    except Exception as exc:
        raise TaskError("release retry predecessor Issue and receipts could not be read") from exc
    if not isinstance(predecessor_comments, list) or len(predecessor_comments) >= 100:
        raise TaskError("release retry predecessor comment inventory is incomplete")
    idempotency_key = params.get("idempotency_key") or release_workflow_idempotency_key(
        request.repository, params
    )
    try:
        return verify_release_retry_predecessor(
            predecessor_issue,
            predecessor_comments,
            expected_issue_number=retry_issue_number,
            expected_repository=request.repository,
            expected_idempotency_key=idempotency_key,
        )
    except ReleaseRetryValidationError as exc:
        raise TaskError("release retry predecessor receipt is not authorized for this exact semantic request") from exc


def _publish_release_from_workflow(client: GitHubClient, request: GatewayRequest, token: str, retry_predecessor: dict[str, Any] | None = None) -> dict[str, Any]:
    """One-request end-to-end release: validate all read-only prerequisites before tag mutation."""
    p = request.params
    repo = _repo_path(request)

    semantic_key = p.get("idempotency_key") or release_workflow_idempotency_key(request.repository, p)
    retry_issue_number = p.get("retry_of_issue_number")
    if retry_issue_number is not None:
        if (
            retry_predecessor is None
            or type(retry_issue_number) is not int
            or retry_predecessor.get("issue_number") != retry_issue_number
            or retry_predecessor.get("idempotency_key") != semantic_key
            or retry_predecessor.get("tag_name") != p.get("tag_name")
            or retry_predecessor.get("target_sha") != p.get("target_sha")
            or retry_predecessor.get("workflow_path") != p.get("workflow_path")
        ):
            raise TaskError("release retry predecessor receipt does not match the exact semantic release request")
    elif retry_predecessor is not None:
        raise TaskError("release retry evidence was supplied without retry_of_issue_number")

    # A release or draft for this tag makes any further publication ambiguous.
    existing_releases = client.paginate(repo + "/releases?per_page=100")
    if any(item.get("tag_name") == p["tag_name"] for item in existing_releases):
        raise TaskError("a draft or published release already exists for the immutable release tag")

    # Complete every deterministic, read-only preflight before creating an immutable tag.
    version = _version_marker_at_commit(client, repo, p['target_sha'], p.get('version_file', 'VERSION'))
    tag_suffix = _release_tag_suffix_at_commit(client, repo, p['target_sha'], p)
    if p['tag_name'] != p.get('tag_prefix', 'v') + version + tag_suffix:
        raise TaskError('release tag must exactly match the configured version marker and tag template')
    changelog_heading = _changelog_heading_at_commit(client, repo, p['target_sha'], version, p.get('changelog_file', 'CHANGELOG.md'))
    if changelog_heading not in p['body']:
        raise TaskError('release notes must include the exact matching CHANGELOG.md section heading')
    workflows = client.paginate(repo + '/actions/workflows')
    matching_workflows = [item for item in workflows if item.get('path') == p['workflow_path']
                          and item.get('state') == 'active']
    if len(matching_workflows) != 1 or type(matching_workflows[0].get('id')) is not int:
        raise TaskError('exact release workflow must exist once and be active')
    workflow_id = matching_workflows[0]['id']
    if retry_predecessor is not None and workflow_id != retry_predecessor.get("workflow_id"):
        raise TaskError("active release workflow ID no longer matches the predecessor reconciliation receipt")
    timeout_seconds = p.get('poll_timeout_seconds', 600)
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 3600:
        raise TaskError('release workflow poll timeout must be between 1 and 3600 seconds')

    # Read and validate an existing annotated tag before deciding whether a create-only ref is needed.
    tag_ref = repo + '/git/ref/tags/' + urllib.parse.quote(p['tag_name'], safe='')
    tag_created = False
    try:
        existing_ref = client.get(tag_ref)
    except GitHubAPIError as error:
        if error.status != 404:
            raise
        existing_ref = None
    if retry_predecessor is not None and existing_ref is None:
        raise TaskError("authorized release retry requires the exact existing immutable tag; it will never retag")
    if existing_ref is not None:
        if not isinstance(existing_ref, dict):
            raise TaskError('existing release tag ref metadata is malformed')
        tag_ref_object = existing_ref.get("object") if isinstance(existing_ref.get("object"), dict) else {}
        object_sha = tag_ref_object.get("sha")
        if tag_ref_object.get("type") != "tag" or not isinstance(object_sha, str):
            raise TaskError("release tag must be an annotated tag")
        if retry_predecessor is not None and object_sha != retry_predecessor.get("tag_ref_sha"):
            raise TaskError("existing tag object SHA does not match the predecessor reconciliation receipt")
        annotated_tag = client.get(f"{repo}/git/tags/{object_sha}")
        tag_target = annotated_tag.get("object") if isinstance(annotated_tag, dict) and isinstance(annotated_tag.get("object"), dict) else {}
        if (
            not isinstance(annotated_tag, dict)
            or annotated_tag.get("tag") != p["tag_name"]
            or annotated_tag.get("message") != p["tag_message"]
            or tag_target.get("type") != "commit"
            or tag_target.get("sha") != p["target_sha"]
        ):
            raise TaskError("existing annotated release tag metadata or target does not match the request")
    else:
        tag_object, _ = client.request('POST', repo + '/git/tags', {
            'tag': p['tag_name'], 'message': p['tag_message'],
            'object': p['target_sha'], 'type': 'commit',
        })
        object_sha = tag_object.get('sha') if isinstance(tag_object, dict) else None
        if not isinstance(object_sha, str) or not re.fullmatch(r'[0-9a-f]{40}', object_sha):
            raise TaskError('annotated release tag creation returned no valid tag object SHA')
        try:
            client.request('POST', repo + '/git/refs', {'ref': 'refs/tags/' + p['tag_name'], 'sha': object_sha})
            tag_created = True
        except GitHubAPIError as create_error:
            if create_error.status not in {409, 422}:
                raise
            if _resolve_tag_commit(client, repo, p['tag_name']) != p['target_sha']:
                raise TaskError('release tag ref creation conflicted with a different tag target') from create_error
        created_ref = _get_with_transient_404_retry(client, tag_ref)
        created_object = created_ref.get("object") if isinstance(created_ref.get("object"), dict) else {}
        if created_ref.get("ref") != "refs/tags/" + p["tag_name"] or created_object.get("type") != "tag" or created_object.get("sha") != object_sha:
            raise TaskError("created annotated tag ref did not read back exactly")
        annotated_tag = _get_with_transient_404_retry(client, f"{repo}/git/tags/{object_sha}")
        created_target = annotated_tag.get("object") if isinstance(annotated_tag, dict) and isinstance(annotated_tag.get("object"), dict) else {}
        if (
            annotated_tag.get("tag") != p["tag_name"]
            or annotated_tag.get("message") != p["tag_message"]
            or created_target.get("type") != "commit"
            or created_target.get("sha") != p["target_sha"]
        ):
            raise TaskError("created annotated tag metadata or target did not read back exactly")

    run_id, files, assets, workflow_source = _release_workflow_artifact_inventory(
        client, request, token, workflow_id, p['tag_name'], p['target_sha'],
        p['artifact_name'], timeout_seconds, retry_predecessor=retry_predecessor,
    )
    bundle_params = {
        'tag_name': p['tag_name'], 'target_sha': p['target_sha'], 'body': p['body'],
        'artifact_run_id': run_id, 'artifact_name': p['artifact_name'], 'assets': assets,
        'version_file': p.get('version_file', 'VERSION'), 'changelog_file': p.get('changelog_file', 'CHANGELOG.md'),
        'tag_prefix': p.get('tag_prefix', 'v'), 'tag_suffix': tag_suffix,
        'version_code_file': p.get('version_code_file'),
    }
    bundle_params['idempotency_key'] = release_bundle_idempotency_key(request.repository, bundle_params)
    bundle_request = SimpleNamespace(repository=request.repository, params=bundle_params)
    bundle_result = _publish_release_bundle(client, bundle_request, token)
    return _result('rest.releases.publish_from_workflow', 'ok', {
        'tag_created': tag_created, 'tag_name': p['tag_name'], 'target_sha': p['target_sha'],
        'workflow': workflow_source, 'release': bundle_result.get('data', {}),
        'idempotency_key': semantic_key,
        'retry_of_issue_number': retry_issue_number,
    })



def _actions_policy_applies_to_workflow(policy: dict[str, Any], workflow_path: str) -> bool:
    """Fail closed when an existing policy's workflow scope is broad or malformed."""
    conditions = policy.get("conditions")
    if not isinstance(conditions, dict):
        return True
    workflow_condition = conditions.get("workflow_path")
    if workflow_condition is None:
        return True
    if not isinstance(workflow_condition, dict):
        return True
    include = workflow_condition.get("include", [])
    exclude = workflow_condition.get("exclude", [])
    if (not isinstance(include, list) or not isinstance(exclude, list)
            or any(not isinstance(pattern, str) or not pattern for pattern in include + exclude)
            or ("~ALL" in include and len(include) != 1)
            or "~ALL" in exclude):
        return True
    included = not include or "~ALL" in include or any(
        fnmatch.fnmatchcase(workflow_path, pattern) for pattern in include
    )
    excluded = any(fnmatch.fnmatchcase(workflow_path, pattern) for pattern in exclude)
    return included and not excluded


def _actions_policy_preflight(
    existing_policies: list[dict[str, Any]],
    desired_body: dict[str, Any],
    *,
    current_policy_id: int | None = None,
) -> None:
    """Reject duplicate names and path overlaps, including inherited policies."""
    if not isinstance(existing_policies, list):
        raise TaskError("Actions policy inventory is incomplete; refusing policy mutation")
    desired_paths = desired_body["conditions"]["workflow_path"]["include"]
    for existing in existing_policies:
        if not isinstance(existing, dict) or type(existing.get("id")) is not int:
            raise TaskError("Actions policy inventory contains an incomplete policy; refusing mutation")
        if existing["id"] == current_policy_id:
            continue
        if existing.get("name") == desired_body["name"]:
            raise TaskError("An Actions policy with this name already exists; refusing a duplicate policy")
        overlapping_paths = [
            path for path in desired_paths
            if _actions_policy_applies_to_workflow(existing, path)
        ]
        if overlapping_paths:
            source_type = existing.get("source_type")
            if source_type != "Repository":
                raise TaskError(
                    "A higher-level Actions policy overlaps the target workflow; repository policy cannot override it"
                )
            raise TaskError(
                "An existing repository Actions policy overlaps the target workflow; update that policy instead of creating an ambiguous duplicate"
            )


def _actions_policy_preserves_existing(current: dict[str, Any], desired_body: dict[str, Any]) -> None:
    """Allow additive policy rules only; never remove existing events or actors."""
    for field in ("name", "enforcement"):
        if current.get(field) != desired_body.get(field):
            raise TaskError(f"Actions policy update must preserve the existing {field}")
    desired_conditions = desired_body.get("conditions")
    if desired_conditions != {} and current.get("conditions") != desired_conditions:
        raise TaskError("Actions policy update must preserve the existing conditions")
    current_rules = current.get("rules")
    desired_rules = desired_body.get("rules")
    if not isinstance(current_rules, list) or not isinstance(desired_rules, list):
        raise TaskError("Actions policy update requires complete existing and desired rule lists")
    def index_rules(rules: list[Any]) -> dict[str, dict[str, Any]]:
        indexed: dict[str, dict[str, Any]] = {}
        for rule in rules:
            if not isinstance(rule, dict) or not isinstance(rule.get("type"), str) or rule["type"] in indexed:
                raise TaskError("Actions policy update requires well-formed unique rule types")
            indexed[rule["type"]] = rule
        return indexed
    current_by_type = index_rules(current_rules)
    desired_by_type = index_rules(desired_rules)
    for rule_type, current_rule in current_by_type.items():
        desired_rule = desired_by_type.get(rule_type)
        if desired_rule is None:
            raise TaskError("Actions policy update cannot remove an existing rule")
        current_parameters = current_rule.get("parameters")
        desired_parameters = desired_rule.get("parameters")
        if not isinstance(current_parameters, dict) or not isinstance(desired_parameters, dict):
            raise TaskError("Actions policy update requires complete rule parameters")
        if rule_type == "restrict_action_events":
            current_events = current_parameters.get("allowed_events")
            desired_events = desired_parameters.get("allowed_events")
            if (not isinstance(current_events, list) or not isinstance(desired_events, list)
                    or any(not isinstance(event, str) for event in current_events + desired_events)
                    or not set(current_events).issubset(set(desired_events))):
                raise TaskError("Actions policy update cannot remove existing events")
        elif rule_type == "restrict_actions_actors":
            current_actors = current_parameters.get("allowed_actors")
            desired_actors = desired_parameters.get("allowed_actors")
            if not isinstance(current_actors, list) or not isinstance(desired_actors, list):
                raise TaskError("Actions policy actor rule is incomplete")
            def actor_identities(actors: list[Any]) -> set[tuple[str, int]]:
                identities: set[tuple[str, int]] = set()
                for actor in actors:
                    if (not isinstance(actor, dict) or not isinstance(actor.get("type"), str)
                            or type(actor.get("id")) is not int or actor["id"] <= 0):
                        raise TaskError("Actions policy actor allowlists must contain valid actor identities")
                    identities.add((actor["type"], actor["id"]))
                return identities
            if not actor_identities(current_actors).issubset(actor_identities(desired_actors)):
                raise TaskError("Actions policy update cannot remove existing actors")
        elif current_rule != desired_rule:
            raise TaskError("Actions policy update cannot rewrite an existing rule")


def _create_evidence_release(client: GitHubClient, request: GatewayRequest, target_info: dict[str, Any]) -> dict[str, Any]:
    """Publish a T02 evidence Release bound to the exact workflow run and annotated tag."""
    p = request.params
    repo = _repo_path(request)
    role = p["role"]
    workflow_paths = {
        "preflight": ".github/workflows/t02-image.yml",
        "measured": ".github/workflows/t02-image.yml",
        "claim": ".github/workflows/t02-end-to-end-ci-rehearsal.yml",
    }
    if role not in workflow_paths:
        raise TaskError("evidence Release role must be preflight, measured, or claim")
    workflow_path = p["workflow_path"]
    if workflow_path != workflow_paths[role]:
        raise TaskError("evidence Release role does not match the exact registered T02 workflow path")
    tag_name = _segment(p["tag_name"], "tag name")
    target_sha = p["target_sha"]
    if not isinstance(target_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", target_sha):
        raise TaskError("evidence Release target_sha must be a full lowercase commit SHA")
    run_id = p["workflow_run_id"]
    attempt = p["workflow_run_attempt"]
    if type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0:
        raise TaskError("evidence Release workflow run identity must contain positive integer ID and attempt")
    preregistration_sha = p.get("preregistration_sha256")
    if role in {"preflight", "measured"}:
        expected_tag_name = f"t02-ci-{run_id}-{attempt}-{role}"
        if tag_name != expected_tag_name or preregistration_sha is not None:
            raise TaskError("preflight/measured evidence tag must bind the exact image run ID and attempt")
    else:
        if (
            not isinstance(preregistration_sha, str)
            or not re.fullmatch(r"[0-9a-f]{64}", preregistration_sha)
            or tag_name != f"t02-cohort-claim-{preregistration_sha}"
        ):
            raise TaskError("claim evidence tag must bind the exact frozen preregistration SHA-256")
    body = p["body"]
    required_lines = {
        "gateway-evidence-release:v1",
        "t02-gateway-precreated:v1",
        f"role:{role}",
        f"tag_name:{tag_name}",
        f"source_sha:{target_sha}",
        f"workflow_run_id:{run_id}",
        f"workflow_run_attempt:{attempt}",
    }
    if role == "claim":
        required_lines.add(f"preregistration_sha256:{preregistration_sha}")
    if not isinstance(body, str) or not required_lines.issubset(set(body.splitlines())):
        raise TaskError("evidence Release body is missing an exact required marker or run-binding field")

    default_branch = target_info.get("default_branch")
    if not isinstance(default_branch, str) or not default_branch:
        raise TaskError("target default branch is unavailable for evidence Release ancestry checks")
    workflows = client.paginate(repo + "/actions/workflows")
    matching_workflows = [
        item for item in workflows
        if isinstance(item, dict) and item.get("path") == workflow_path and item.get("state") == "active"
    ]
    if len(matching_workflows) != 1 or type(matching_workflows[0].get("id")) is not int:
        raise TaskError("exact evidence workflow must exist once and be active")
    workflow_id = matching_workflows[0]["id"]
    run = client.get(repo + f"/actions/runs/{run_id}")
    run_path = str(run.get("path") or "").split("@", 1)[0] if isinstance(run, dict) else ""
    expected_event = "workflow_run" if role == "claim" else "workflow_dispatch"
    run_status = run.get("status") if isinstance(run, dict) else None
    run_conclusion = run.get("conclusion") if isinstance(run, dict) else None
    status_is_valid = (
        (role == "claim" and run_status == "in_progress" and run_conclusion is None)
        or (
            role in {"preflight", "measured"}
            and run_status in {"queued", "in_progress"}
            and run_conclusion is None
        )
        or (
            role in {"preflight", "measured"}
            and run_status == "completed"
            and run_conclusion == "success"
        )
    )
    if (
        not isinstance(run, dict)
        or run.get("id") != run_id
        or run.get("workflow_id") != workflow_id
        or run_path != workflow_path
        or run.get("event") != expected_event
        or run.get("head_branch") != default_branch
        or run.get("run_attempt") != attempt
        or not status_is_valid
    ):
        raise TaskError("exact target workflow run is not active with the requested path, event, branch, ID, and attempt")
    run_head_sha = run.get("head_sha")
    if not isinstance(run_head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", run_head_sha):
        raise TaskError("evidence workflow run omitted a valid head SHA")
    if role != "claim" and run_head_sha != target_sha:
        raise TaskError("preflight/measured evidence target SHA must equal the exact image workflow head SHA")

    default_ref = client.get(repo + "/git/ref/heads/" + urllib.parse.quote(default_branch, safe=""))
    default_object = default_ref.get("object") if isinstance(default_ref, dict) else None
    default_sha = default_object.get("sha") if isinstance(default_object, dict) else None
    if not isinstance(default_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", default_sha):
        raise TaskError("live default branch ref did not resolve to a valid commit SHA")
    for candidate_sha in {target_sha, run_head_sha}:
        comparison = client.get(repo + f"/compare/{candidate_sha}...{default_sha}")
        if not isinstance(comparison, dict) or comparison.get("behind_by") != 0:
            raise TaskError("evidence Release target and workflow source must be reachable from the live default branch")

    encoded_tag = urllib.parse.quote(tag_name, safe="")
    tag_ref = client.get(repo + "/git/ref/tags/" + encoded_tag)
    tag_ref_object = tag_ref.get("object") if isinstance(tag_ref, dict) else None
    tag_object_sha = tag_ref_object.get("sha") if isinstance(tag_ref_object, dict) else None
    if (
        not isinstance(tag_ref, dict)
        or tag_ref.get("ref") != "refs/tags/" + tag_name
        or not isinstance(tag_ref_object, dict)
        or tag_ref_object.get("type") != "tag"
        or not isinstance(tag_object_sha, str)
        or not re.fullmatch(r"[0-9a-f]{40}", tag_object_sha)
    ):
        raise TaskError("evidence Release requires an existing annotated tag ref")
    annotated_tag = client.get(repo + "/git/tags/" + tag_object_sha)
    annotated_target = annotated_tag.get("object") if isinstance(annotated_tag, dict) else None
    if (
        not isinstance(annotated_tag, dict)
        or annotated_tag.get("tag") != tag_name
        or not isinstance(annotated_target, dict)
        or annotated_target.get("type") != "commit"
        or annotated_target.get("sha") != target_sha
    ):
        raise TaskError("annotated evidence tag does not resolve to the exact requested target SHA")

    existing = [
        item for item in client.paginate(repo + "/releases?per_page=100")
        if isinstance(item, dict) and item.get("tag_name") == tag_name
    ]
    if len(existing) > 1:
        raise TaskError("multiple Releases already reference the evidence tag")
    if role in {"preflight", "measured"} and run_status == "completed" and not existing:
        raise TaskError(
            "a completed image workflow may only reconcile an exact existing evidence Release; "
            "new evidence Releases must be created while the run is active"
        )
    if existing:
        release = existing[0]
        release_id = release.get("id")
        if (
            type(release_id) is not int or release_id <= 0
            or release.get("name") != tag_name
            or not isinstance(release.get("body"), str)
            or not release.get("body", "").startswith(body)
            or not required_lines.issubset(set(release.get("body", "").splitlines()))
            or release.get("draft") is not False
            or release.get("prerelease") is not False
            or not release.get("published_at")
            or not isinstance(release.get("assets", []), list)
        ):
            raise TaskError("an existing Release for the evidence tag has conflicting immutable metadata")
        created = False
    else:
        release, _ = client.request("POST", repo + "/releases", {
            "tag_name": tag_name,
            "name": tag_name,
            "draft": False,
            "prerelease": False,
            "body": body,
            "target_commitish": target_sha,
        })
        release_id = release.get("id") if isinstance(release, dict) else None
        if type(release_id) is not int or release_id <= 0:
            raise TaskError("evidence Release creation did not return a valid Release ID")
        created = True

    readback = client.get(repo + "/releases/" + str(release_id))
    if (
        not isinstance(readback, dict)
        or readback.get("id") != release_id
        or readback.get("tag_name") != tag_name
        or readback.get("name") != tag_name
        or not isinstance(readback.get("body"), str)
        or not readback.get("body", "").startswith(body)
        or not required_lines.issubset(set(readback.get("body", "").splitlines()))
        or readback.get("draft") is not False
        or readback.get("prerelease") is not False
        or not readback.get("published_at")
        or not isinstance(readback.get("assets", []), list)
    ):
        raise TaskError("evidence Release failed exact final metadata read-back")
    if _resolve_tag_commit(client, repo, tag_name) != target_sha:
        raise TaskError("evidence Release tag target changed during publication")
    return _result("rest.releases.create_evidence", "ok", {
        "release_id": release_id,
        "html_url": readback.get("html_url"),
        "tag_name": tag_name,
        "tag_object_sha": tag_object_sha,
        "target_sha": target_sha,
        "role": role,
        "workflow_path": workflow_path,
        "workflow_id": workflow_id,
        "workflow_run_id": run_id,
        "workflow_run_attempt": attempt,
        "created": created,
        "draft": False,
        "prerelease": False,
        "verified": True,
        "idempotency_key": p["idempotency_key"],
    })


def execute(request: GatewayRequest, token: str, *, client: GitHubClient | None = None, source_issue_number: int | None = None, actor_id: int | None = None, actor_login: str | None = None, gateway_token: str | None = None, target_app_id: int | None = None, target_installation_id: int | None = None, owner_standing_authorization: dict[str, Any] | None = None) -> dict[str, Any]:
    client = client or GitHubClient(token)
    p = request.params
    repo = _repo_path(request)
    op = request.operation
    target_info = client.get(repo)
    if not isinstance(target_info,dict) or str(target_info.get("full_name", "")).lower() != request.repository.lower():
        raise TaskError("App token does not resolve to the requested target repository")

    repository_id = target_info.get("id")
    if type(repository_id) is int and repository_id > 0:
        client.expected_repository_id = repository_id

    if op == "rest.installation.repositories.list":
        if type(actor_id) is not int or actor_id <= 0 or not isinstance(actor_login, str):
            raise TaskError("authenticated Gateway actor identity is unavailable")
        if p["owner_id"] != actor_id or p["owner_login"].casefold() != actor_login.casefold():
            raise TaskError("requested personal owner does not match the authenticated Gateway Issue actor")
        if request.repository.split("/", 1)[0].casefold() != actor_login.casefold():
            raise TaskError("target repository owner does not match the authenticated personal account")
        if type(target_installation_id) is not int or target_installation_id <= 0:
            raise TaskError("App installation identity from the protected token action is unavailable")
        target_owner = target_info.get("owner") if isinstance(target_info.get("owner"), dict) else {}
        if (
            target_info.get("visibility") != "public"
            or target_info.get("private") is not False
            or target_owner.get("id") != actor_id
            or str(target_owner.get("login", "")).casefold() != actor_login.casefold()
            or type(repository_id) is not int or repository_id <= 0
        ):
            raise TaskError("exact target repository is not a verified public repository owned by the authenticated actor")
        app_jwt = os.environ.get("GATEWAY_APP_JWT", "")
        if not app_jwt:
            raise TaskError("short-lived Gateway App JWT is required to inspect installation permission scopes")
        app_jwt_client = GitHubClient(app_jwt)
        app_jwt_client.credential_kind = "app_jwt"
        installation_info = app_jwt_client.get(
            f"/app/installations/{target_installation_id}"
        )
        if (
            not isinstance(installation_info, dict)
            or type(installation_info.get("id")) is not int
            or installation_info.get("id") != target_installation_id
        ):
            raise TaskError("authenticated App installation identity does not match the protected target installation")
        installation_permissions_raw = installation_info.get("permissions")
        installation_permission_fields = (
            "metadata", "contents", "pull_requests", "issues", "actions", "administration"
        )
        if (
            not isinstance(installation_permissions_raw, dict)
            or installation_permissions_raw.get("metadata") != "read"
            or any(
                value not in {"read", "write"}
                for value in installation_permissions_raw.values()
            )
        ):
            raise TaskError("authenticated App installation permission evidence is missing or malformed")
        installation_permissions = {
            field: installation_permissions_raw.get(field, "none")
            for field in installation_permission_fields
        }
        inventory, page_count = client.paginate_installation_repositories()
        target_entries = [
            item for item in inventory
            if item.get("id") == repository_id
            and str(item.get("full_name", "")).casefold() == request.repository.casefold()
            and item.get("visibility") == "public"
            and item.get("private") is False
        ]
        if len(target_entries) != 1:
            raise TaskError("exact public target repository was not uniquely verified in the same App installation inventory")
        public_repositories: list[dict[str, Any]] = []
        for item in inventory:
            owner = item.get("owner") if isinstance(item.get("owner"), dict) else {}
            if owner.get("id") != actor_id or str(owner.get("login", "")).casefold() != actor_login.casefold():
                continue
            if item.get("visibility") in {"private", "internal"} or item.get("private") is True:
                continue
            if item.get("visibility") != "public" or item.get("private") is not False:
                raise TaskError("owner repository visibility is unknown; refusing to publish an incomplete inventory")
            full_name = item.get("full_name")
            if not isinstance(full_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", full_name):
                raise TaskError("public owner repository locator is malformed")
            if full_name.split("/", 1)[0].casefold() != actor_login.casefold():
                raise TaskError("public owner repository locator does not match the authenticated actor")
            default_branch = item.get("default_branch")
            archived = item.get("archived")
            disabled = item.get("disabled")
            if default_branch is not None and (not isinstance(default_branch, str) or not default_branch):
                raise TaskError("public owner repository default branch is malformed")
            if type(archived) is not bool or type(disabled) is not bool:
                raise TaskError("public owner repository lifecycle state is not explicit")
            public_repositories.append({
                "id": item["id"],
                "full_name": full_name,
                "owner": {"id": actor_id, "login": actor_login},
                "visibility": "public",
                "private": False,
                "default_branch": default_branch,
                "archived": archived,
                "disabled": disabled,
            })
        public_repositories.sort(key=lambda item: item["id"])
        from datetime import datetime, timezone
        return _result(op, "ok", {
            "owner": {"github_user_id": actor_id, "login": actor_login},
            "source": {
                "provider": "github",
                "discovery_method": "gateway_app_installation",
                "installation_id": str(target_installation_id),
                "connection_id": f"github-app-installation:{target_installation_id}",
            },
            "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "observation_id": p["observation_id"],
            "installation_permissions": installation_permissions,
            "complete": True,
            "pagination_exhausted": True,
            "pages": page_count,
            "repositories": public_repositories,
        })

    if op == "bootstrap.adoption":
        if type(repository_id) is not int or repository_id <= 0:
            raise TaskError("App token did not resolve a stable target repository ID")
        if p.get("operation") == "repository_admin_audit":
            from .bootstrap_repository_admin import execute as execute_bootstrap_repository_admin_audit
            return execute_bootstrap_repository_admin_audit(
                request,
                client=client,
                target_info=target_info,
                repository_id=repository_id,
                target_app_id=target_app_id,
                target_installation_id=target_installation_id,
                gateway_sha=os.environ.get("GITHUB_SHA"),
            )
        if p.get("operation") == "repository_admin_record":
            from .bootstrap_repository_admin_record import execute as execute_bootstrap_repository_admin_record
            return execute_bootstrap_repository_admin_record(
                request,
                client=client,
                gateway_token=gateway_token,
                target_info=target_info,
                repository_id=repository_id,
                actor_id=actor_id,
            )
        if p.get("operation") == "apply":
            from .bootstrap_repository_admin_apply import verify_initiating_admin
            try:
                verify_initiating_admin(
                    client,
                    repository=request.repository,
                    repository_id=repository_id,
                    actor_id=actor_id,
                    actor_login=actor_login,
                )
            except Exception:
                return _result(
                    "bootstrap.adoption",
                    "error",
                    {
                        "adoption_status": "BLOCKED_REQUESTER_NOT_ADMIN",
                        "target_repository": request.repository,
                        "target_repository_id": repository_id,
                        "writes_performed": bool(client.mutation_succeeded),
                        "no_writes": not bool(client.mutation_succeeded),
                    },
                    errors=[{"code": "REQUESTER_NOT_EFFECTIVE_ADMIN"}],
                    mutation_evidence=list(client.mutation_evidence),
                )

        if p.get("operation") in {"template_update_preview", "template_update_apply"}:
            from .bootstrap_template_update import execute as execute_bootstrap_template_update
            return execute_bootstrap_template_update(
                request,
                target_app_token=token,
                child_app_token=os.environ.get("GATEWAY_CHILD_APP_TOKEN"),
                gateway_token=gateway_token,
                target_app_id=target_app_id,
                target_installation_id=target_installation_id,
                target_repository_id=repository_id,
            )
        from .bootstrap_adoption import execute as execute_bootstrap_adoption
        return execute_bootstrap_adoption(
            request,
            target_app_token=token,
            child_app_token=os.environ.get("GATEWAY_CHILD_APP_TOKEN"),
            gateway_token=gateway_token,
            target_app_id=target_app_id,
            target_installation_id=target_installation_id,
            target_repository_id=repository_id,
        )

    if op == "bootstrap.self_adoption":
        from .bootstrap_self_adoption import execute as execute_bootstrap_self_adoption
        if type(repository_id) is not int or repository_id <= 0:
            raise TaskError("App token did not resolve a stable target repository ID")
        return execute_bootstrap_self_adoption(
            request,
            target_app_token=token,
            gateway_token=gateway_token,
            target_app_id=target_app_id,
            target_installation_id=target_installation_id,
            target_repository_id=repository_id,
        )

    if op == "gateway.instance.qualify":
        from .instance import discover_gateway_instance
        qualification = discover_gateway_instance(
            p["instance_config"],
            request.repository,
            gateway_token=gateway_token,
            target_app_token=token,
            required_permissions=p["required_permissions"],
            target_app_id=target_app_id,
            target_installation_id=target_installation_id,
        )
        status = "ok" if qualification.get("qualified") is True else "error"
        return _result(op, status, {"qualification": qualification})

    if op == "rest.pull_requests.apply_artifact_patch":
        return _apply_ci_patch_artifact(client, request, token, actor_id=actor_id, actor_login=actor_login)

    if op == "rest.pull_requests.update_branch":
        pull_number = p["pull_number"]
        expected_head_sha = p["expected_head_sha"]
        pull_path = f"{repo}/pulls/{pull_number}"
        pull = client.get(pull_path)
        if not isinstance(pull, dict) or type(pull.get("number")) is not int or pull.get("number") != pull_number:
            raise TaskError("pull request lookup returned an invalid resource")
        head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
        base = pull.get("base") if isinstance(pull.get("base"), dict) else {}
        head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
        if pull.get("state") != "open" or pull.get("merged") is True:
            raise TaskError("pull request branch update requires an open, unmerged pull request")
        if str(head_repo.get("full_name", "")).casefold() != request.repository.casefold():
            raise TaskError("pull request head must be in the exact target repository; fork-head updates require a separately scoped App installation")
        current_head_sha = head.get("sha")
        base_ref = base.get("ref")
        if not isinstance(current_head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", current_head_sha):
            raise TaskError("pull request head SHA is unavailable")
        if not isinstance(base_ref, str) or not base_ref or len(base_ref) > 255:
            raise TaskError("pull request base branch ref is unavailable")
        if current_head_sha != expected_head_sha:
            return _result(op, "error", {
                "pull_number": pull_number, "expected_head_sha": expected_head_sha,
                "actual_head_sha": current_head_sha,
                "errors": [{"code": "STALE_HEAD", "message": "Pull request head changed after inspection; rerun preflight."}],
            })
        # pull.base.sha may be the PR's original base/merge-base snapshot, not
        # the current tip of the named base branch. Resolve the live ref before
        # deciding that an update is unnecessary.
        base_ref_path = urllib.parse.quote(base_ref, safe="/")
        live_base_ref = client.get(repo + "/git/ref/heads/" + base_ref_path)
        live_base_object = live_base_ref.get("object") if isinstance(live_base_ref, dict) else None
        base_sha = live_base_object.get("sha") if isinstance(live_base_object, dict) else None
        if not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha):
            raise TaskError("GitHub did not resolve the live pull request base branch SHA")
        comparison = client.get(repo + "/compare/" + base_sha + "..." + current_head_sha)
        if not isinstance(comparison, dict) or type(comparison.get("behind_by")) is not int:
            raise TaskError("GitHub compare response did not establish the pull request's behind count")
        if comparison["behind_by"] == 0:
            return _result(op, "ok", {
                "pull_number": pull_number, "updated": False, "already_up_to_date": True,
                "head_sha": current_head_sha, "base_sha": base_sha, "verified": True,
            })
        policy_error = None
        try:
            commit_policy = _update_branch_commit_policy(
                client, repo, base_ref, pull,
                actor_id=365439602, actor_login="mojtaba-repository-automation[bot]",
            )
        except TaskError as exc:
            policy_error = str(exc)
            bootstrap_candidate = _detect_untrusted_gateway_bootstrap_contract(
                client, repo, pull, expected_head_sha,
            )
            if bootstrap_candidate is None:
                raise
            commit_policy = {
                "policy_present": True,
                "policy_path": "COMMIT_IDENTITY.md",
                "policy_ref": base_ref,
                "actor_id": 365439602,
                "actor_login": "mojtaba-repository-automation[bot]",
                "allowed": False,
                "reason": "bootstrap_requires_trusted_base_support",
            }
        else:
            bootstrap_candidate = None
            if not commit_policy.get("allowed") or not commit_policy.get("policy_present"):
                bootstrap_candidate = _detect_untrusted_gateway_bootstrap_contract(
                    client, repo, pull, expected_head_sha,
                )
        if bootstrap_candidate is not None:
            commit_policy["bootstrap_contract_candidate"] = bootstrap_candidate
            commit_policy["allowed"] = False
            commit_policy["reason"] = "bootstrap_requires_trusted_base_support"
            if policy_error:
                commit_policy["base_policy_error"] = policy_error
        if not commit_policy["allowed"]:
            bootstrap_required = commit_policy.get("reason") == "bootstrap_requires_trusted_base_support"
            return _result(op, "error", {
                "pull_number": pull_number, "expected_head_sha": expected_head_sha,
                "observed_commit_actor": {
                    "id": commit_policy["actor_id"], "login": commit_policy["actor_login"],
                },
                "target_commit_identity_policy": {
                    key: value for key, value in commit_policy.items()
                    if key not in {"actor_id", "actor_login", "allowed", "reason"}
                },
                "errors": [{
                    "code": "BOOTSTRAP_REQUIRES_TRUSTED_BASE_SUPPORT" if bootstrap_required
                            else "COMMIT_IDENTITY_POLICY_REJECTED",
                    "message": (
                        "The PR head introduces the Gateway GH-020 commit-identity contract, "
                        "but the live base validator does not yet enforce it. Updating this "
                        "branch would create a Gateway-authored commit that the trusted base "
                        "validator may reject. No mutation was performed; merge the reviewed "
                        "trusted-base validator first, then retry GH-020 against the new base."
                        if bootstrap_required else
                        "GitHub's update-branch commit author is not explicitly allowed by the target COMMIT_IDENTITY.md policy and PR authorization label. Reconcile the branch through a maintainer-authored PR; Gateway will not weaken the target policy or impersonate the maintainer."
                    ),
                }],
            })
        commit_policy_evidence = {
            "observed_commit_actor": {
                "id": commit_policy["actor_id"], "login": commit_policy["actor_login"],
            },
            "target_commit_identity_policy": {
                key: value for key, value in commit_policy.items()
                if key not in {"actor_id", "actor_login", "allowed", "reason"}
            },
        }
        try:
            accepted, _ = client.request("PUT", pull_path + "/update-branch",
                                         {"expected_head_sha": expected_head_sha}, retryable=False)
        except GitHubAPIError as exc:
            if exc.status == 422:
                # Preserve only GitHub's structured validation metadata. The
                # upstream body can contain arbitrary values, so never echo it
                # wholesale into the public Gateway result.
                diagnostics: dict[str, Any] = {"http_status": exc.status}
                raw_detail = str(exc).partition(": ")[2]
                try:
                    upstream = json.loads(raw_detail)
                except (TypeError, ValueError):
                    upstream = {}
                if isinstance(upstream, dict):
                    upstream_message = upstream.get("message")
                    if isinstance(upstream_message, str):
                        diagnostics["github_message"] = " ".join(upstream_message.split())[:200]
                    upstream_errors = upstream.get("errors")
                    if isinstance(upstream_errors, list):
                        safe_errors = []
                        for item in upstream_errors[:5]:
                            if not isinstance(item, dict):
                                continue
                            safe_item = {
                                key: " ".join(value.split())[:100]
                                for key in ("resource", "field", "code")
                                if isinstance((value := item.get(key)), str)
                            }
                            if safe_item:
                                safe_errors.append(safe_item)
                        if safe_errors:
                            diagnostics["github_errors"] = safe_errors
                return _result(op, "error", {
                    "pull_number": pull_number, "expected_head_sha": expected_head_sha,
                    **commit_policy_evidence, **diagnostics,
                    "errors": [{"code": "UPDATE_REJECTED", "message": "GitHub rejected the update. Inspect github_message/github_errors, then rerun preflight; no automatic replay is performed."}],
                })
            if exc.status == 403:
                diagnostics: dict[str, Any] = {"http_status": exc.status}
                if exc.safe_message:
                    diagnostics["github_message"] = exc.safe_message
                if exc.request_id:
                    diagnostics["github_request_id"] = exc.request_id
                accepted_permissions = " ".join(
                    exc.headers.get("x-accepted-github-permissions", "").split()
                )[:160]
                if accepted_permissions:
                    diagnostics["accepted_permissions"] = accepted_permissions
                return _result(op, "error", {
                    "pull_number": pull_number,
                    **commit_policy_evidence, **diagnostics,
                    "errors": [{
                        "code": "FORBIDDEN",
                        "message": "GitHub denied the update. Inspect github_message, github_request_id, and accepted_permissions; no automatic replay is performed."
                    }],
                })
            raise
        if not isinstance(accepted, dict) or accepted.get("message") != "Updating pull request branch.":
            raise TaskError("GitHub did not return the expected asynchronous update-branch acceptance response")
        # HTTP 202 is only queue acceptance. Poll the exact PR and compare its
        # current base/head until the branch is demonstrably no longer behind.
        for _ in range(15):
            time.sleep(2)
            refreshed = client.get(pull_path)
            if not isinstance(refreshed, dict):
                raise TaskError("pull request read-back became invalid during branch update")
            refreshed_head = refreshed.get("head") if isinstance(refreshed.get("head"), dict) else {}
            refreshed_base = refreshed.get("base") if isinstance(refreshed.get("base"), dict) else {}
            refreshed_repo = refreshed_head.get("repo") if isinstance(refreshed_head.get("repo"), dict) else {}
            new_head_sha = refreshed_head.get("sha")
            refreshed_base_ref = refreshed_base.get("ref")
            if refreshed.get("state") != "open" or refreshed.get("merged") is True:
                return _result(op, "partial", {
                    "pull_number": pull_number, "accepted": True, "verified": False,
                    **commit_policy_evidence,
                    "reason": "pull_request_state_changed_during_update",
                }, warning="GitHub accepted the update, but the PR is no longer open and unmerged.")
            if str(refreshed_repo.get("full_name", "")).casefold() != request.repository.casefold():
                raise TaskError("pull request head repository changed during update")
            if not isinstance(refreshed_base_ref, str) or not refreshed_base_ref or len(refreshed_base_ref) > 255:
                raise TaskError("pull request base branch ref became unavailable during update")
            if isinstance(new_head_sha, str) and re.fullmatch(r"[0-9a-f]{40}", new_head_sha):
                refreshed_ref_path = urllib.parse.quote(refreshed_base_ref, safe="/")
                live_ref = client.get(repo + "/git/ref/heads/" + refreshed_ref_path)
                live_object = live_ref.get("object") if isinstance(live_ref, dict) else None
                new_base_sha = live_object.get("sha") if isinstance(live_object, dict) else None
                if not isinstance(new_base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", new_base_sha):
                    raise TaskError("GitHub did not resolve the live base branch SHA during update verification")
                after = client.get(repo + "/compare/" + new_base_sha + "..." + new_head_sha)
                if (isinstance(after, dict) and type(after.get("behind_by")) is int
                        and after["behind_by"] == 0 and new_head_sha != expected_head_sha):
                    return _result(op, "ok", {
                        "pull_number": pull_number, "updated": True, "verified": True,
                    **commit_policy_evidence,
                        "previous_head_sha": expected_head_sha, "head_sha": new_head_sha,
                        "base_sha": new_base_sha, "behind_by": 0,
                    })
        return _result(op, "partial", {
            "pull_number": pull_number, "accepted": True, "verified": False,
                    **commit_policy_evidence,
            "previous_head_sha": expected_head_sha,
        }, warning="GitHub accepted the branch update, but bounded read-back did not prove completion. Inspect the PR before retrying.")

    if op == "workflow.dispatch":
        workflow = _segment(p["workflow"], "workflow")
        ref = p["ref"]
        request_input = p.get("request_id_input", "gateway_request_id")
        if not isinstance(request_input, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", request_input):
            raise TaskError("invalid request_id_input")
        wf = client.get(f"{repo}/actions/workflows/{workflow}")
        if not isinstance(wf, dict) or wf.get("state") != "active":
            raise TaskError("workflow is missing or disabled")
        workflow_id = wf.get("id")
        workflow_path = wf.get("path")
        if type(workflow_id) is not int or workflow_id <= 0 or not isinstance(workflow_path, str) or not workflow_path.startswith(".github/workflows/"):
            raise TaskError("workflow identity is incomplete; refusing target correlation")
        # GitHub's workflow_dispatch endpoint accepts a branch or tag name,
        # not a raw commit SHA. Resolve that named ref through the small Git
        # References API response so exact run correlation still binds the
        # selected branch/tag to its immutable commit SHA.
        resolved_sha = ""
        for namespace in ("heads", "tags"):
            try:
                reference = client.get(_git_reference_path(repo, namespace, ref))
            except GitHubAPIError as exc:
                if exc.status == 404:
                    continue
                raise
            git_object = reference.get("object") if isinstance(reference, dict) else None
            for _ in range(5):
                if not isinstance(git_object, dict):
                    break
                object_type = git_object.get("type")
                object_sha = git_object.get("sha")
                if object_type == "commit" and isinstance(object_sha, str) and re.fullmatch(r"[0-9a-f]{40}", object_sha):
                    resolved_sha = object_sha
                    break
                if object_type != "tag" or not isinstance(object_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", object_sha):
                    break
                annotated_tag = client.get(repo + "/git/tags/" + object_sha)
                git_object = annotated_tag.get("object") if isinstance(annotated_tag, dict) else None
            if resolved_sha:
                break
        if not resolved_sha:
            raise TaskError("workflow ref did not resolve to a commit")
        # GitHub requires workflow_dispatch definitions to exist on the default branch.
        # The requested ref selects the execution context (GITHUB_REF/GITHUB_SHA), not
        # the workflow definition used to validate the dispatch contract.
        repository_metadata = client.get(repo)
        default_branch = repository_metadata.get("default_branch") if isinstance(repository_metadata, dict) else None
        if not isinstance(default_branch, str) or not default_branch:
            raise TaskError("repository default branch is unavailable; refusing workflow dispatch")
        workflow_file = client.get(repo + "/contents/" + urllib.parse.quote(workflow_path,safe="/") + "?ref=" + urllib.parse.quote(default_branch,safe=""))
        if not isinstance(workflow_file,dict) or not isinstance(workflow_file.get("content"),str):
            raise TaskError("default-branch workflow definition could not be read")
        yaml_text = base64.b64decode(workflow_file["content"]).decode("utf-8")
        if not _run_name_contains_request_input(yaml_text, request_input):
            raise TaskError("workflow must include the injected request ID in run-name for exact run correlation")
        selector_keys = (
            "source_issue_number_input", "actor_id_input",
            "actor_login_input", "installation_id_input",
        )
        reserved_inputs = [request_input]
        for selector in selector_keys:
            if selector not in p:
                continue
            input_name = p[selector]
            if not isinstance(input_name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", input_name):
                raise TaskError(f"invalid {selector}")
            if input_name in reserved_inputs:
                raise TaskError("Gateway-injected workflow input selectors must be unique")
            reserved_inputs.append(input_name)
        if "installation_id_input" in p and not all(
            selector in p for selector in (
                "source_issue_number_input", "actor_id_input", "actor_login_input"
            )
        ):
            raise TaskError("installation_id_input requires authenticated source Issue and actor selectors")
        if len(reserved_inputs) > 1:
            missing_inputs = [name for name in reserved_inputs if not _workflow_declares_dispatch_input(yaml_text, name)]
            if missing_inputs:
                raise TaskError(f"workflow does not declare Gateway-injected dispatch inputs: {missing_inputs}")
        # Atomic request claims cover old request IDs; only the newest bounded page is needed for correlation.
        runs_path = f"{repo}/actions/workflows/{workflow}/runs?event=workflow_dispatch&per_page=20"
        previous_runs = _workflow_runs_page(client, runs_path)
        current_run_id = str(os.environ.get("GATEWAY_CURRENT_RUN_ID") or os.environ.get("GITHUB_RUN_ID", "") or "")
        previous_matches = [
            run for run in previous_runs
            if str(run.get("id", "")) != current_run_id
            and request.request_id in str(run.get("display_title") or run.get("name") or "")
        ]
        if previous_matches:
            exact_matches = [
                run for run in previous_matches
                if run.get("workflow_id") == workflow_id
                and run.get("path", "").split("@", 1)[0] == workflow_path
                and str(((run.get("repository") or {}).get("full_name")) or "").casefold() == request.repository.casefold()
                and run.get("head_sha") == resolved_sha
                and (re.fullmatch(r"[0-9a-f]{40}", ref) or run.get("head_branch") == ref)
            ]
            if len(exact_matches) != 1:
                return _result(op, "result_unconfirmed", {
                    "request_id": request.request_id,
                    "workflow_id": workflow_id,
                    "workflow_path": workflow_path,
                    "target_ref": ref,
                    "matching_run_count": len(exact_matches),
                    "retry_authorized": False,
                }, warning="A prior run contains this request ID but cannot be uniquely verified against the exact workflow/ref identity. Do not redispatch; reconcile the exact target run read-only.")
            previous = exact_matches[0]
            previous_id = previous.get("id")
            previous_url = previous.get("html_url")
            expected_previous_url = f"https://github.com/{request.repository}/actions/runs/{previous_id}"
            if (type(previous_id) is not int or previous_id <= 0 or previous_url != expected_previous_url
                    or not isinstance(previous.get("head_branch"), str) or not previous.get("head_branch")):
                return _result(op, "result_unconfirmed", {
                    "request_id": request.request_id,
                    "workflow_id": workflow_id,
                    "workflow_path": workflow_path,
                    "target_ref": ref,
                    "retry_authorized": False,
                }, warning="A prior run contains this request ID but its exact run identity is incomplete. Do not redispatch; reconcile the exact target run read-only.")
            previous_status = previous.get("status")
            previous_conclusion = previous.get("conclusion")
            previous_data = {
                "request_id": request.request_id,
                "repository": request.repository,
                "workflow_id": workflow_id,
                "workflow_path": workflow_path,
                "target_ref": ref,
                "run_id": previous_id,
                "run_url": previous_url,
                "head_sha": previous.get("head_sha"),
                "head_branch": previous.get("head_branch"),
                "status": previous_status,
                "conclusion": previous_conclusion,
            }
            if previous_status in {"queued", "in_progress", "waiting", "requested", "pending"}:
                return _result(op, "already_dispatched", previous_data,
                    warning="The exact prior target workflow run is still active; no second dispatch was attempted.")
            if previous_status == "completed" and previous_conclusion == "success":
                return _result(op, "already_dispatched", previous_data,
                    warning="The exact prior target workflow run completed successfully; no second dispatch was attempted.")
            if previous_status == "completed" and previous_conclusion in {"failure", "cancelled", "timed_out", "action_required", "stale"}:
                return _result(op, "error", previous_data,
                    warning="The exact prior target workflow run reached a non-success terminal conclusion. Read back target state and create a fresh request only when retry safety is established.")
            return _result(op, "dispatched_unmatched", previous_data,
                warning="The exact prior target workflow run has an unknown or incomplete state. Do not redispatch until the outcome is verified.")
        # GitHub's REST workflow-dispatch endpoint requires string-valued inputs.
        # Keep the request's typed JSON values for idempotency; convert only at this API boundary.
        inputs = {
            key: ("true" if value is True else "false" if value is False else str(value) if type(value) in {int, float} else value)
            for key, value in p["inputs"].items()
        }
        reserved_names = [request_input] + [
            p[name] for name in (
                "source_issue_number_input", "actor_id_input",
                "actor_login_input", "installation_id_input",
            ) if name in p
        ]
        if any(name in inputs for name in reserved_names):
            raise TaskError("Gateway-injected workflow inputs are reserved and cannot be supplied by the caller")
        inputs[request_input] = request.request_id
        if "source_issue_number_input" in p:
            if (type(source_issue_number) is not int or source_issue_number <= 0
                    or type(actor_id) is not int or actor_id <= 0
                    or not isinstance(actor_login, str) or not re.fullmatch(r"[A-Za-z0-9-]+", actor_login)):
                raise TaskError("authenticated Gateway source Issue context is unavailable")
            inputs[p["source_issue_number_input"]] = str(source_issue_number)
            inputs[p["actor_id_input"]] = str(actor_id)
            inputs[p["actor_login_input"]] = actor_login
        if "installation_id_input" in p:
            if type(target_installation_id) is not int or target_installation_id <= 0:
                raise TaskError("authenticated target App installation identity is unavailable")
            inputs[p["installation_id_input"]] = str(target_installation_id)
        dispatch_response, _ = client.request(
            "POST",
            f"{repo}/actions/workflows/{workflow}/dispatches",
            {"ref": ref, "inputs": inputs, "return_run_details": True},
            api_version="2026-03-10",
        )
        # Newer GitHub REST API versions can return the exact run ID from the
        # dispatch response. Prefer that authoritative correlation over waiting
        # for run-name to become visible while a run is still queued.
        if isinstance(dispatch_response, dict) and "workflow_run_id" in dispatch_response:
            run_id = dispatch_response.get("workflow_run_id")
            run_url = dispatch_response.get("run_url")
            html_url = dispatch_response.get("html_url")
            expected_run_url = f"https://api.github.com/repos/{request.repository}/actions/runs/{run_id}"
            expected_html_url = f"https://github.com/{request.repository}/actions/runs/{run_id}"
            if (
                type(run_id) is not int
                or run_id <= 0
                or run_url != expected_run_url
                or html_url != expected_html_url
            ):
                return _result(op, "result_unconfirmed", {
                    "request_id": request.request_id,
                    "workflow_id": workflow_id,
                    "workflow_path": workflow_path,
                    "target_ref": ref,
                    "run_id": run_id if type(run_id) is int and run_id > 0 else None,
                    "retry_authorized": False,
                }, warning="GitHub accepted the workflow dispatch but returned incomplete or mismatched run details. Do not redispatch; reconcile the target run read-only.")
            run = None
            readback_error = None
            readback_attempts = 0
            for attempt in range(5):
                readback_attempts = attempt + 1
                try:
                    run = client.get(f"{repo}/actions/runs/{run_id}")
                    break
                except GitHubAPIError as exc:
                    readback_error = exc
                    # GitHub can acknowledge workflow_dispatch before the new
                    # run resource is visible. Retry only an exact-run 404;
                    # never redispatch and never turn a missing run into success.
                    if exc.status == 404 and attempt < 4:
                        time.sleep(1)
                        continue
                    break
                except Exception as exc:
                    readback_error = exc
                    break
            if not isinstance(run, dict):
                return _result(op, "result_unconfirmed", {
                    "request_id": request.request_id,
                    "repository": request.repository,
                    "workflow_id": workflow_id,
                    "workflow_path": workflow_path,
                    "target_ref": ref,
                    "run_id": run_id,
                    "run_url": html_url,
                    "readback_attempts": readback_attempts,
                    "readback_http_status": getattr(readback_error, "status", None),
                    "retry_authorized": False,
                }, warning="GitHub accepted the workflow dispatch and returned a run ID, but exact run read-back remained unavailable after bounded polling. Do not redispatch; reconcile the target run read-only.")
            run_repository = str(((run.get("repository") or {}).get("full_name")) or "")
            run_path = str(run.get("path") or "").split("@", 1)[0]
            run_branch = run.get("head_branch")
            exact_run = (
                run.get("id") == run_id
                and run.get("workflow_id") == workflow_id
                and run_path == workflow_path
                and run_repository.casefold() == request.repository.casefold()
                and run.get("event") == "workflow_dispatch"
                and run.get("head_sha") == resolved_sha
                and isinstance(run_branch, str)
                and bool(run_branch)
                and (re.fullmatch(r"[0-9a-f]{40}", ref) or run_branch == ref)
                and run.get("html_url") == html_url
            )
            if not exact_run:
                return _result(op, "result_unconfirmed", {
                    "request_id": request.request_id,
                    "repository": request.repository,
                    "workflow_id": workflow_id,
                    "workflow_path": workflow_path,
                    "target_ref": ref,
                    "run_id": run_id,
                    "run_url": html_url,
                    "head_sha": run.get("head_sha") if isinstance(run, dict) else None,
                    "head_branch": run_branch,
                    "retry_authorized": False,
                }, warning="GitHub returned a run ID, but exact workflow/ref read-back did not match. Do not redispatch; reconcile the target run read-only.")
            return _result(op, "dispatched", {
                "request_id": request.request_id,
                "repository": request.repository,
                "workflow_id": workflow_id,
                "workflow_path": workflow_path,
                "target_ref": ref,
                "run_id": run_id,
                "run_url": html_url,
                "head_sha": run.get("head_sha"),
                "head_branch": run_branch,
                "status": run.get("status"),
                "conclusion": run.get("conclusion"),
                "correlation_source": "workflow_dispatch_response",
                "readback_attempts": readback_attempts,
            })

        # Compatibility fallback for GitHub API versions that do not return
        # run details. Dispatch acceptance is not execution success; correlate a
        # single exact run identity and never replay the POST.
        for _ in range(15):
            time.sleep(2)
            runs = _workflow_runs_page(client, runs_path)
            candidates = [r for r in runs if str(r.get("id", "")) != current_run_id and
                          r.get("head_sha") == resolved_sha and
                          r.get("workflow_id") == workflow_id and
                          str(((r.get("repository") or {}).get("full_name")) or "").casefold() == request.repository.casefold() and
                          r.get("path", "").split("@", 1)[0] == workflow_path and
                          request.request_id in str(r.get("display_title") or r.get("name") or "")]
            if len(candidates) == 1:
                run = candidates[0]
                run_id = run.get("id")
                run_url = run.get("html_url")
                expected_url = f"https://github.com/{request.repository}/actions/runs/{run_id}"
                if (type(run_id) is int and run_id > 0 and run_url == expected_url
                        and isinstance(run.get("head_branch"), str) and bool(run.get("head_branch"))
                        and run.get("head_sha") == resolved_sha
                        and (re.fullmatch(r"[0-9a-f]{40}", ref) or run.get("head_branch") == ref)):
                    return _result(op, "dispatched", {
                        "repository": request.repository, "workflow_id": workflow_id,
                        "workflow_path": workflow_path, "target_ref": ref, "run_id": run_id, "run_url": run_url,
                        "head_sha": run.get("head_sha"), "head_branch": run.get("head_branch"),
                        "status": run.get("status"), "conclusion": run.get("conclusion"),
                        "correlation_source": "run_name_fallback",
                    })
            if len(candidates) > 1:
                break
        return _result(op, "result_unconfirmed", {
            "repository": request.repository, "workflow_id": workflow_id,
            "workflow_path": workflow_path, "ref": ref, "head_sha": resolved_sha,
            "outcome": "dispatch_accepted_unmatched", "retry_authorized": False},
            warning="Dispatch was accepted, but no unique exact target workflow run could be correlated. Do not redispatch; reconcile the exact target run read-only.")

    if op == "workflow.run.delete_orphaned":
        run_id = p["run_id"]
        expected_branch = p["expected_head_branch"]
        expected_sha = p["expected_head_sha"]
        source_pr_number = p["source_pull_request_number"]
        run_path = f"{repo}/actions/runs/{run_id}"
        pr_path = f"{repo}/pulls/{source_pr_number}"
        branch_path = f"{repo}/git/ref/heads/{expected_branch}"

        def read_exact_run():
            run = client.get(run_path)
            if not isinstance(run, dict):
                raise TaskError("workflow run response is invalid")
            run_repository = ((run.get("repository") or {}).get("full_name") or request.repository)
            if (
                run.get("id") != run_id
                or run_repository.casefold() != request.repository.casefold()
                or run.get("event") not in {"pull_request", "pull_request_target"}
                or run.get("status") != "queued"
                or run.get("conclusion") is not None
                or run.get("head_branch") != expected_branch
                or run.get("head_sha") != expected_sha
            ):
                raise TaskError(
                    "orphaned workflow run identity/status preflight failed; no deletion was attempted",
                    stage="preflight", code="ORPHANED_RUN_IDENTITY_MISMATCH",
                )
            return run

        def read_closed_source_pr():
            pr = client.get(pr_path)
            if not isinstance(pr, dict):
                raise TaskError("source pull request response is invalid")
            head = pr.get("head") or {}
            base = pr.get("base") or {}
            head_repo = (head.get("repo") or {}).get("full_name")
            base_repo = (base.get("repo") or {}).get("full_name")
            if (
                pr.get("number") != source_pr_number
                or pr.get("state") != "closed"
                or pr.get("merged") is not False
                or pr.get("merged_at") is not None
                or head.get("ref") != expected_branch
                or head.get("sha") != expected_sha
                or not isinstance(head_repo, str)
                or head_repo.casefold() != request.repository.casefold()
                or not isinstance(base_repo, str)
                or base_repo.casefold() != request.repository.casefold()
            ):
                raise TaskError(
                    "source pull request is not the exact closed, unmerged PR for this run; no deletion was attempted",
                    stage="preflight", code="ORPHANED_RUN_SOURCE_PR_MISMATCH",
                )
            return pr

        def require_absent_head_ref():
            try:
                ref = client.get(branch_path)
            except GitHubAPIError as exc:
                if exc.status == 404:
                    return
                raise
            if ref is not None:
                raise TaskError(
                    "source head branch still exists; orphaned workflow run deletion is not permitted",
                    stage="preflight", code="ORPHANED_RUN_HEAD_REF_PRESENT",
                )

        read_exact_run()
        read_closed_source_pr()
        require_absent_head_ref()
        jobs = client.paginate(f"{repo}/actions/runs/{run_id}/jobs")
        if jobs:
            raise TaskError(
                "workflow run has assigned jobs; orphaned workflow run deletion is not permitted",
                stage="preflight", code="ORPHANED_RUN_HAS_JOBS",
            )

        # Repeat every mutable identity/safety check immediately before deletion.
        read_exact_run()
        read_closed_source_pr()
        require_absent_head_ref()
        jobs = client.paginate(f"{repo}/actions/runs/{run_id}/jobs")
        if jobs:
            raise TaskError(
                "workflow run acquired jobs during deletion preflight; no deletion was attempted",
                stage="preflight", code="ORPHANED_RUN_HAS_JOBS",
            )

        client.request("DELETE", run_path)
        try:
            remaining = client.get(run_path)
        except GitHubAPIError as exc:
            if exc.status != 404:
                raise
            remaining = None
        if remaining is not None:
            return _result(op, "result_unconfirmed", {
                "repository": request.repository,
                "run_id": run_id,
                "source_pull_request_number": source_pr_number,
                "head_branch": expected_branch,
                "head_sha": expected_sha,
                "deleted": False,
                "verified_absent": False,
                "retry_authorized": False,
            }, warning="GitHub accepted the delete request, but the exact workflow run still exists. Do not retry; reconcile this run read-only.")
        return _result(op, "ok", {
            "repository": request.repository,
            "run_id": run_id,
            "source_pull_request_number": source_pr_number,
            "head_branch": expected_branch,
            "head_sha": expected_sha,
            "source_pr_closed_unmerged": True,
            "head_ref_absent_before_delete": True,
            "assigned_job_count": 0,
            "deleted": True,
            "verified_absent": True,
            "outcome": "deleted_and_verified_absent",
        })

    if op in {"workflow.run.get", "workflow.run.cancel"}:
        run_id = p["run_id"]
        run_path=f"{repo}/actions/runs/{run_id}"
        run = client.get(run_path)
        if not isinstance(run, dict):
            raise TaskError("workflow run response is invalid")
        if op.endswith(".cancel") and run.get("status") != "completed":
            try:
                client.request("POST", run_path + "/cancel")
            except GitHubAPIError as exc:
                if exc.status != 409:
                    raise
                # GitHub can leave a workflow run orphaned in queued state before it
                # ever receives a job. The normal cancel endpoint then returns 409.
                # Force-cancel is permitted only after an exact fresh read-back proves
                # that this same run is still queued and has no jobs to interrupt.
                run = client.get(run_path)
                if not isinstance(run, dict):
                    raise TaskError("workflow run response became invalid during cancellation preflight")
                if run.get("status") != "queued":
                    raise
                jobs_before_force_cancel = client.paginate(f"{repo}/actions/runs/{run_id}/jobs")
                if jobs_before_force_cancel:
                    raise
                client.request("POST", run_path + "/force-cancel")
            for _ in range(15):
                time.sleep(2)
                run=client.get(run_path)
                if not isinstance(run,dict):
                    raise TaskError("workflow run response became invalid during cancellation")
                if run.get("status") == "completed":
                    break
        jobs = client.paginate(f"{repo}/actions/runs/{run_id}/jobs")
        run_repository=((run.get("repository") or {}).get("full_name") or request.repository)
        workflow_path=str(run.get("path") or "").split("@",1)[0]
        data={"repository": run_repository, "run_id": run_id,
            "workflow_id": run.get("workflow_id"), "workflow_path": workflow_path,
            "target_ref": run.get("head_branch"), "status": run.get("status"),
            "conclusion": run.get("conclusion"), "head_sha": run.get("head_sha"),
            "head_branch": run.get("head_branch"), "run_url": run.get("html_url"),
            "html_url": run.get("html_url"),
            "jobs": [{"name":j.get("name"),"status":j.get("status"),"conclusion":j.get("conclusion")} for j in jobs]}
        if op.endswith(".cancel"):
            data["cancelled"] = run.get("status") == "completed" and run.get("conclusion") == "cancelled"
            if run.get("status") != "completed":
                data["outcome"] = "cancellation_pending"
                data["retry_authorized"] = False
                return _result(op,"result_unconfirmed",data,
                    warning="GitHub accepted the cancellation request, but the run has not reached a terminal state yet. Do not retry; reconcile this exact run read-only.")
            if data["cancelled"]:
                data["outcome"] = "cancelled"
            if not data["cancelled"] and run.get("conclusion") != "cancelled":
                data["outcome"] = "already_terminal"
                return _result(op,"ok",data,
                    warning="The workflow run completed without a cancelled conclusion.")
        if op.endswith(".cancel") and data["cancelled"]:
            return _result(op, "cancelled", data)
        return _result(op, "ok", data)

    if op in {"repository.process_pause.get", "repository.process_pause.set"}:
        variable_name = "NEW_WORK_PAUSED"
        variable_path = repo + "/actions/variables/" + variable_name

        if op == "repository.process_pause.get":
            try:
                variable = client.get(variable_path)
            except GitHubAPIError as exc:
                if exc.status != 404:
                    raise
                return _result(op, "ok", {
                    "variable_name": variable_name,
                    "exists": False,
                    "paused": False,
                    "verified": True,
                })
            if (
                not isinstance(variable, dict)
                or variable.get("name") != variable_name
                or variable.get("value") not in {"true", "false"}
            ):
                raise TaskError("NEW_WORK_PAUSED is not a canonical boolean repository variable")
            return _result(op, "ok", {
                "variable_name": variable_name,
                "exists": True,
                "paused": variable["value"] == "true",
                "verified": True,
            })

        desired = p["value"]
        if type(desired) is not bool:
            raise TaskError("process pause value must be a boolean")
        desired_value = "true" if desired else "false"
        created = False
        changed = False
        try:
            current = client.get(variable_path)
        except GitHubAPIError as exc:
            if exc.status != 404:
                raise
            try:
                client.request("POST", repo + "/actions/variables", {
                    "name": variable_name,
                    "value": desired_value,
                })
                created = True
                changed = True
            except GitHubAPIError as create_exc:
                if create_exc.status not in {409, 422}:
                    raise
                # A concurrent create may win after the initial 404. Re-read
                # the fixed variable before deciding whether a PATCH is needed.
                current = client.get(variable_path)
                if (
                    not isinstance(current, dict)
                    or current.get("name") != variable_name
                    or current.get("value") not in {"true", "false"}
                ):
                    raise TaskError("NEW_WORK_PAUSED create conflict could not be reconciled safely")
                if current["value"] != desired_value:
                    client.request("PATCH", variable_path, {
                        "name": variable_name,
                        "value": desired_value,
                    })
                    changed = True
        else:
            if (
                not isinstance(current, dict)
                or current.get("name") != variable_name
                or current.get("value") not in {"true", "false"}
            ):
                raise TaskError("NEW_WORK_PAUSED is not a canonical boolean repository variable")
            if current["value"] != desired_value:
                client.request("PATCH", variable_path, {
                    "name": variable_name,
                    "value": desired_value,
                })
                changed = True

        readback = client.get(variable_path)
        if (
            not isinstance(readback, dict)
            or readback.get("name") != variable_name
            or readback.get("value") != desired_value
        ):
            raise TaskError("NEW_WORK_PAUSED did not match the requested value after read-back")
        return _result(op, "ok", {
            "variable_name": variable_name,
            "exists": True,
            "paused": desired,
            "created": created,
            "changed": changed,
            "verified": True,
        })

    if op == "rest.request":
        method = p["method"]
        resource_path = repo + p["path"]
        query = p.get("query", {})
        if query:
            resource_path += "?" + urllib.parse.urlencode(query, doseq=True)
        branch_policy_evidence = None
        if (
            method == "POST"
            and p["path"] == "/git/refs"
            and is_target_branch_policy_repository(request.repository)
        ):
            branch_name = p["body"]["ref"][len("refs/heads/"):]
            try:
                branch_policy_evidence = verify_target_branch_policy_source(
                    request.repository,
                    branch_name,
                    p.get("expected_policy_blob_sha"),
                    request_json=client.get,
                )
            except BranchPolicyError as exc:
                raise TaskError(
                    str(exc),
                    stage="target_policy_verification",
                    field="params.expected_policy_blob_sha",
                    code="BRANCH_POLICY_SOURCE_UNVERIFIED",
                ) from exc
        try:
            if p["path"] == "/actions/policies" and method == "GET":
                if query:
                    raise TaskError("Actions policy inventory always includes inherited policies; caller-controlled query parameters are not supported")
                data = client.paginate(resource_path + "?has_parents=true", api_version=ACTIONS_POLICIES_API_VERSION)
                return _result(op, "ok", {"method": method, "path": p["path"], "data": data})
            if re.fullmatch(r"/actions/policies/[1-9][0-9]*", p["path"]):
                if method == "GET":
                    if query:
                        raise TaskError("Actions policy reads do not accept caller-controlled query parameters")
                    data = client.get(resource_path, api_version=ACTIONS_POLICIES_API_VERSION)
                    if not isinstance(data, dict) or type(data.get("id")) is not int:
                        raise TaskError("Actions policy read-back is incomplete or invalid")
                    policy_digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
                    return _result(op, "ok", {"method": method, "path": p["path"], "data": data,
                                              "policy_sha256": policy_digest})
                if method == "PUT":
                    if query:
                        raise TaskError("Actions policy updates do not accept caller-controlled query parameters")
                    current = client.get(resource_path, api_version=ACTIONS_POLICIES_API_VERSION)
                    if (not isinstance(current, dict) or type(current.get("id")) is not int
                            or current.get("source_type") != "Repository"):
                        raise TaskError("Actions policy is inherited, not repository-owned, or incomplete; refusing to update it")
                    current_digest = hashlib.sha256(json.dumps(current, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
                    if p.get("expected_policy_sha256") != current_digest:
                        raise TaskError("Actions policy changed since inspection; refusing stale update")
                    existing_policies = client.paginate(repo + "/actions/policies?has_parents=true", api_version=ACTIONS_POLICIES_API_VERSION)
                    if not any(item.get("id") == current["id"] and item.get("source_type") == "Repository" for item in existing_policies):
                        raise TaskError("Actions policy inventory did not confirm the repository-owned policy; refusing update")
                    preflight_body = dict(p["body"])
                    if preflight_body.get("conditions") == {}:
                        if not isinstance(current.get("conditions"), dict):
                            raise TaskError("Actions policy current workflow scope is incomplete; refusing preserve-scope update")
                        preflight_body["conditions"] = current["conditions"]
                    _actions_policy_preflight(existing_policies, preflight_body, current_policy_id=current["id"])
                    _actions_policy_preserves_existing(current, p["body"])
                    response, _ = client.request("PUT", resource_path, p["body"], api_version=ACTIONS_POLICIES_API_VERSION)
                    readback = client.get(resource_path, api_version=ACTIONS_POLICIES_API_VERSION)
                    expected_conditions = (
                        current.get("conditions") if p["body"].get("conditions") == {}
                        else p["body"].get("conditions")
                    )
                    if (not isinstance(readback, dict) or readback.get("source_type") != "Repository"
                            or any(readback.get(key) != p["body"][key] for key in ("name", "enforcement", "rules"))
                            or readback.get("conditions") != expected_conditions):
                        raise TaskError("Actions policy read-back did not preserve the requested repository-owned policy")
                    verified_fields = ["name", "enforcement", "conditions", "rules"]
                    client.record_semantic_verification(resource_path, resource_path, verified_fields, readback)
                    return _result(op, "ok", {"method": method, "path": p["path"], "response": response,
                                             "readback": readback, "verified_fields": verified_fields,
                                             "expected_policy_sha256": current_digest,
                                             "policy_sha256": hashlib.sha256(json.dumps(readback, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest(),
                                             "verified": True})
            if p["path"] == "/actions/policies" and method == "POST":
                if query:
                    raise TaskError("Actions policy creation does not accept caller-controlled query parameters")
                existing_policies = client.paginate(repo + "/actions/policies?has_parents=true", api_version=ACTIONS_POLICIES_API_VERSION)
                _actions_policy_preflight(existing_policies, p["body"])
                response, _ = client.request("POST", resource_path, p["body"], api_version=ACTIONS_POLICIES_API_VERSION)
                policy_id = response.get("id") if isinstance(response, dict) else None
                if type(policy_id) is not int or policy_id <= 0:
                    raise TaskError("Actions policy create response omitted a valid policy ID")
                readback_path = repo + "/actions/policies/" + str(policy_id)
                readback = client.get(readback_path, api_version=ACTIONS_POLICIES_API_VERSION)
                if (not isinstance(readback, dict) or readback.get("source_type") != "Repository"
                        or any(readback.get(key) != p["body"][key] for key in ("name", "enforcement", "conditions", "rules"))):
                    raise TaskError("created Actions policy read-back did not match the requested repository-owned policy")
                verified_fields = ["id", "name", "enforcement", "conditions", "rules"]
                client.record_semantic_verification(resource_path, readback_path, verified_fields, readback)
                return _result(op, "ok", {"method": method, "path": p["path"], "response": response,
                                         "readback": readback, "verified_fields": verified_fields,
                                         "policy_sha256": hashlib.sha256(json.dumps(readback, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest(),
                                         "verified": True})
            if p["path"] == "/actions/permissions/workflow":
                if method == "GET":
                    data = client.get(resource_path)
                    if (not isinstance(data, dict)
                            or data.get("default_workflow_permissions") not in {"read", "write"}
                            or type(data.get("can_approve_pull_request_reviews")) is not bool):
                        raise TaskError("workflow permissions response is incomplete or invalid")
                    return _result(op, "ok", {"method": method, "path": p["path"], "data": data})
                current = client.get(resource_path)
                if (not isinstance(current, dict)
                        or current.get("default_workflow_permissions") not in {"read", "write"}
                        or type(current.get("can_approve_pull_request_reviews")) is not bool):
                    raise TaskError("workflow permissions preflight is incomplete; refusing to overwrite settings")
                desired = p["body"]["can_approve_pull_request_reviews"]
                payload = {
                    "default_workflow_permissions": current["default_workflow_permissions"],
                    "can_approve_pull_request_reviews": desired,
                }
                try:
                    response, _ = client.request("PUT", resource_path, payload)
                except GitHubAPIError as exc:
                    if exc.status == 422:
                        return _result(op, "error", {
                            "method": method, "path": p["path"],
                            "errors": [{
                                "message": "GitHub rejected the workflow approval setting because it conflicts with a repository or organization policy or validation rule",
                                "code": "POLICY_CONFLICT",
                            }],
                        })
                    raise
                readback = client.get(resource_path)
                if (not isinstance(readback, dict)
                        or readback.get("default_workflow_permissions") != current["default_workflow_permissions"]
                        or readback.get("can_approve_pull_request_reviews") is not desired):
                    raise TaskError("workflow approval permission read-back did not match the requested change")
                return _result(op, "ok", {
                    "method": method, "path": p["path"], "response": response,
                    "readback": readback, "preserved_fields": ["default_workflow_permissions"],
                    "verified": True,
                })
            if method == "GET" and request.spec.collection:
                data = client.paginate(resource_path)
                return _result(op, "ok", {"method": method, "path": p["path"], "data": data})
            request_api_version = "2026-03-10" if method == "PUT" and p["path"] == "/pages" else None
            response, _ = client.request(method, resource_path, p.get("body"), api_version=request_api_version)
        except GitHubAPIError as exc:
            if exc.status in {403, 429}:
                code = "RATE_LIMITED" if exc.rate_limited else "FORBIDDEN"
                message = ("GitHub rate limit reached; request was not retried"
                           if exc.rate_limited else
                           "GitHub denied this REST operation; verify the endpoint permission and App installation grant")
                return _result(op, "error", {
                    "method": method,
                    "path": p["path"],
                    "errors": [{"message": message, "code": code}],
                    "rate_limit": {
                        key: value for key, value in {
                            "retry_after": exc.retry_after,
                            "remaining": exc.rate_limit_remaining,
                            "reset": exc.rate_limit_reset,
                        }.items() if value is not None
                    },
                })
            raise
        if method == "GET":
            collaborator_match = re.fullmatch(r"/collaborators/([A-Za-z0-9_.-]+)/permission", p["path"])
            if collaborator_match:
                expected_login = collaborator_match.group(1)
                if not isinstance(response, dict) or not isinstance(response.get("user"), dict):
                    raise TaskError("collaborator permission response is incomplete; refusing to infer a role")
                user = response["user"]
                permission = response.get("permission")
                login = user.get("login")
                user_id = user.get("id")
                if (not isinstance(permission, str) or permission not in {"admin", "maintain", "write", "triage", "read", "none"}
                        or not isinstance(login, str) or login.casefold() != expected_login.casefold()
                        or type(user_id) is not int or user_id <= 0):
                    raise TaskError("collaborator permission response does not match the requested user")
                data = {"permission": permission, "user": {"login": login, "id": user_id}}
                if isinstance(response.get("role_name"), str):
                    data["role_name"] = response["role_name"]
                return _result(op, "ok", {"method": method, "path": p["path"], "data": data})
            return _result(op, "ok", {"method": method, "path": p["path"], "data": response})
        if method == "POST":
            if p["path"] == "/labels" and isinstance(response, dict) and response.get("name"):
                readback_path = repo + "/labels/" + _segment(response["name"], "label name")
            elif p["path"] == "/issues" and isinstance(response, dict) and response.get("number"):
                readback_path = repo + "/issues/" + str(int(response["number"]))
            elif p["path"] == "/releases" and isinstance(response, dict) and response.get("id"):
                readback_path = repo + "/releases/" + str(int(response["id"]))
            elif p["path"] == "/git/refs" and isinstance(response, dict) and isinstance(response.get("ref"), str):
                created_ref = response["ref"]
                if not created_ref.startswith("refs/heads/"):
                    raise TaskError("generic REST ref creation returned a non-branch ref")
                readback_path = repo + "/git/ref/" + created_ref[len("refs/"):]
            elif p["path"] == "/pages":
                readback_path = repo + "/pages"
            else:
                raise TaskError("generic REST create response has no safe read-back identity")
            readback = client.get(readback_path)
        elif method in {"PATCH", "PUT"}:
            readback_path = repo + p["path"]
            if method == "PUT" and p["path"].startswith("/contents/") and isinstance(p.get("body"), dict):
                branch_name = p["body"].get("branch")
                if isinstance(branch_name, str) and branch_name:
                    readback_path += "?" + urllib.parse.urlencode({"ref": branch_name})
            readback = client.get(readback_path)
        else:
            readback_path = repo + p["path"]
            try:
                client.get(readback_path)
            except GitHubAPIError as exc:
                if exc.status == 404:
                    readback = {"deleted": True}
                else:
                    raise
            else:
                raise TaskError("generic REST resource still exists after deletion")
        if p["path"] == "/pages" and method in {"POST", "PUT"}:
            expected_body = p.get("body") or {}
            expected_build_type = expected_body.get("build_type")
            if not isinstance(readback, dict) or readback.get("build_type") != expected_build_type:
                raise TaskError("Pages site read-back did not confirm requested build_type")
            if "cname" in expected_body and readback.get("cname") != expected_body["cname"]:
                raise TaskError("Pages site read-back did not confirm requested cname")
            if "https_enforced" in expected_body and readback.get("https_enforced") is not expected_body["https_enforced"]:
                raise TaskError("Pages site read-back did not confirm requested https_enforced state")
        verified_fields = _verify_generic_rest_readback(method, p["path"], p.get("body"), readback)
        if method == "DELETE":
            verified_fields = ["deleted"]
        client.record_semantic_verification(repo + p["path"], readback_path, verified_fields, readback)
        result_data = {
            "method": method,
            "path": p["path"],
            "response": response,
            "readback": readback,
            "verified_fields": verified_fields,
            "verified": True,
        }
        if branch_policy_evidence is not None:
            result_data["branch_policy_evidence"] = branch_policy_evidence
        return _result(op, "ok", result_data)

    if op.startswith("rest.labels."):
        if op.endswith(".list"):
            return _result(op, "ok", client.paginate(repo + "/labels"))
        name = _segment(p["name"], "label name")
        if op.endswith(".create"):
            body = {"name": p["name"], "color": p["color"], "description": p.get("description", "")}
            result, _ = client.request("POST", repo + "/labels", body)
        elif op.endswith(".update"):
            body = {k:p[k] for k in ("new_name","color","description") if k in p}
            result, _ = client.request("PATCH", repo + "/labels/" + name, body)
        else:
            client.request("DELETE", repo + "/labels/" + name)
            try:
                client.get(repo + "/labels/" + name)
            except GitHubAPIError as exc:
                if exc.status == 404:
                    return _result(op, "ok", {"name": p["name"], "deleted": True})
                raise
            raise TaskError("label still exists after deletion")
        readback = client.get(repo + "/labels/" + _segment(p.get("new_name",p["name"]), "label name"))
        return _result(op, "ok", readback)

    if op == "rest.refs.delete":
        ref = p["ref"]
        if not ref.startswith("heads/") or ref == "heads/":
            raise TaskError("only one named branch ref may be deleted")
        branch = ref[len("heads/"):]
        replacement_pr_number = p.get("replacement_pr_number")
        replacement_pr_branch = p.get("replacement_pr_branch")
        replacement_pr_head_sha = p.get("replacement_pr_head_sha")
        if replacement_pr_number is not None:
            evidence = p.get("lifecycle_evidence")
            if (
                type(replacement_pr_number) is not int or replacement_pr_number <= 0
                or p.get("lifecycle_disposition") != "DELETE"
                or not isinstance(evidence, str)
                or f"PR #{replacement_pr_number}" not in evidence
            ):
                raise TaskError(
                    "replacement_pr_number must be positive, used with DELETE, and named in lifecycle_evidence",
                    stage="branch_content_guard",
                    field="params.replacement_pr_number",
                    code="REPLACEMENT_PR_EVIDENCE_MISMATCH",
                )
        if replacement_pr_branch is not None or replacement_pr_head_sha is not None:
            if (
                replacement_pr_number is None
                or not isinstance(replacement_pr_branch, str)
                or not re.fullmatch(r"(?!/)(?!.*//)(?!.*\.\.)(?!.*(?:^|/)\.)(?!.*(?:^|/)[^/]*\.lock(?:/|$))(?!.*@\{)(?!.*[/.]$)[A-Za-z0-9][A-Za-z0-9._/-]{0,239}", replacement_pr_branch)
                or replacement_pr_branch == branch
                or not isinstance(replacement_pr_head_sha, str)
                or not re.fullmatch(r"[0-9a-f]{40}", replacement_pr_head_sha)
                or not isinstance(p.get("lifecycle_evidence"), str)
                or replacement_pr_branch not in p["lifecycle_evidence"]
                or replacement_pr_head_sha not in p["lifecycle_evidence"]
            ):
                raise TaskError(
                    "open replacement PR proof requires the exact replacement_pr_number, replacement_pr_branch, and replacement_pr_head_sha in lifecycle_evidence",
                    stage="branch_content_guard",
                    field="params.replacement_pr_head_sha",
                    code="REPLACEMENT_PR_EVIDENCE_MISMATCH",
                )
        branch_q = urllib.parse.quote(branch, safe="/")
        repository = _call_with_stage(client, "repository_metadata", client.get, repo)
        default_branch = repository.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch or branch == default_branch:
            raise TaskError("default branch cannot be deleted")
        authorized_default_branch = p.get("batch_authorization_default_branch")
        if authorized_default_branch is not None and default_branch != authorized_default_branch:
            raise TaskError("live default-branch name differs from the batch authorization; refresh the authorization before deletion")
        current = _call_with_stage(client, "branch_ref_lookup", client.get,
            repo + "/git/ref/heads/" + urllib.parse.quote(branch, safe="/"))
        expected_sha = p["expected_sha"].lower()
        current_object = current.get("object") if isinstance(current, dict) else None
        observed_sha = current_object.get("sha") if isinstance(current_object, dict) else None
        observed_sha_value = (
            observed_sha
            if isinstance(observed_sha, str) and re.fullmatch(r"[0-9a-f]{40}", observed_sha)
            else "<missing-or-invalid>"
        )
        if observed_sha_value != expected_sha:
            raise TaskError(
                f"branch SHA differs for ref {ref}: expected {expected_sha}, observed {observed_sha_value}; "
                "inspect the current ref and submit a fresh request with its exact SHA.",
                stage="branch_ref_precondition", field="params.expected_sha", code="STALE_BRANCH_SHA",
            )
        default_current = _call_with_stage(client, "default_branch_ref_lookup", client.get,
            repo + "/git/ref/heads/" + urllib.parse.quote(default_branch, safe="/"))
        expected_default_sha = p["expected_default_branch_sha"]
        if default_current.get("object", {}).get("sha") != expected_default_sha:
            raise TaskError("default branch SHA changed after lifecycle review; refresh the default-branch inventory and submit a fresh request with the current SHA.", stage="branch_ref_precondition", field="params.expected_default_branch_sha", code="STALE_DEFAULT_BRANCH_SHA")
        branch_metadata = _call_with_stage(client, "branch_protection_lookup", client.get,
            repo + "/branches/" + branch_q)
        if not isinstance(branch_metadata, dict) or type(branch_metadata.get("protected")) is not bool:
            raise TaskError("branch protection metadata is unavailable; refusing deletion")
        if branch_metadata["protected"]:
            raise TaskError("protected branch cannot be deleted")
        branch_inventory = _call_with_stage(client, "complete_branch_inventory", client.paginate,
            repo + "/branches?per_page=100")
        matching_branches = [item for item in branch_inventory if item.get("name") == branch]
        if len(matching_branches) != 1 or (matching_branches[0].get("commit") or {}).get("sha") != expected_sha:
            raise TaskError("complete branch inventory does not contain exactly one matching branch at expected_sha")
        comparison_mode = "merge_base"
        tree_lookup_count = 0
        changed_paths = []
        compare_path = (
            repo + "/compare/" + urllib.parse.quote(default_branch, safe="/")
            + "..." + urllib.parse.quote(branch, safe="/")
        )
        try:
            compare = _call_with_stage(
                client, "branch_unique_commit_comparison", client.get, compare_path
            )
        except (GitHubAPIError, GitHubResponseTooLarge) as exc:
            if isinstance(exc, GitHubAPIError):
                if exc.status != 404:
                    raise
            elif exc.method != "GET" or exc.path != compare_path:
                # Only the exact compare GET may switch to tree-only inspection.
                raise
            # A 404 can mean there is no common ancestor. An oversized compare
            # response means GitHub's full changed-file payload exceeded our cap.
            # In either case, never infer uniqueness from incomplete compare data:
            # prove branch content from bounded Git trees against the exact default.
            comparison_mode = "tree_only"
            ahead_by = None
            behind_by = None
            history_only = None
            try:
                branch_commit = _call_with_stage(
                    client, "branch_tree_only_commit_lookup", client.get, repo + "/git/commits/" + expected_sha
                )
                branch_tree_sha = (branch_commit.get("tree") or {}).get("sha") if isinstance(branch_commit, dict) else None
                if (
                    not isinstance(branch_commit, dict) or branch_commit.get("sha") != expected_sha
                    or not isinstance(branch_tree_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", branch_tree_sha)
                ):
                    raise TaskError("unrelated-history branch commit/tree identity is incomplete; refusing deletion")
                branch_tree = _call_with_stage(
                    client, "branch_tree_only_inventory", client.get,
                    repo + "/git/trees/" + branch_tree_sha + "?recursive=1",
                )
                tree_lookup_count += 1
                raw_branch_entries = branch_tree.get("tree") if isinstance(branch_tree, dict) else None
                if (
                    not isinstance(branch_tree, dict) or branch_tree.get("truncated") is not False
                    or not isinstance(raw_branch_entries, list)
                    or len(raw_branch_entries) > MAX_BRANCH_DELETE_CHANGED_PATHS * 2
                ):
                    raise TaskError("unrelated-history branch tree inventory is incomplete, truncated, or oversized; refusing deletion")
                seen_branch_paths = set()
                for entry in raw_branch_entries:
                    if not isinstance(entry, dict):
                        raise TaskError("unrelated-history branch tree contains a malformed entry; refusing deletion")
                    path = entry.get("path")
                    kind = entry.get("type")
                    mode = entry.get("mode")
                    object_sha = entry.get("sha")
                    if (
                        not isinstance(path, str) or not path or path.startswith("/") or "\\" in path
                        or len(path.split("/")) > MAX_BRANCH_DELETE_PATH_DEPTH
                        or any(part in {"", ".", ".."} for part in path.split("/"))
                        or path in seen_branch_paths
                        or kind not in {"blob", "tree", "commit"}
                        or not isinstance(mode, str) or mode not in {"100644", "100755", "120000", "040000", "160000"}
                        or not isinstance(object_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", object_sha)
                    ):
                        raise TaskError("unrelated-history branch tree contains an invalid or duplicate entry; refusing deletion")
                    seen_branch_paths.add(path)
                    if kind != "tree":
                        changed_paths.append(path)
                if len(changed_paths) >= MAX_BRANCH_DELETE_CHANGED_PATHS:
                    raise TaskError("unrelated-history branch tree exceeds the bounded path window; refusing deletion")
            except (TaskError, GitHubAPIError) as tree_error:
                detail = tree_error.safe_message if isinstance(tree_error, GitHubAPIError) else str(tree_error)
                raise TaskError(
                    "bounded tree-only branch inspection could not establish complete lifecycle evidence: "
                    + detail,
                    stage="branch_unique_commit_comparison",
                    code="LIFECYCLE_EVIDENCE_INCOMPLETE",
                ) from tree_error
        else:
            ahead_by = compare.get("ahead_by")
            behind_by = compare.get("behind_by")
            compared_commits = compare.get("commits")
            changed_files = compare.get("files")
            if (
                type(ahead_by) is not int or type(behind_by) is not int
                or not isinstance(compared_commits, list) or not isinstance(changed_files, list)
                or ahead_by > 250 or len(compared_commits) != ahead_by or len(changed_files) >= 300
            ):
                raise TaskError("branch comparison is incomplete or exceeds GitHub's bounded comparison window; refusing deletion")
            history_only = ahead_by > 0
            for item in changed_files:
                if not isinstance(item, dict):
                    raise TaskError("branch comparison contains a malformed changed-file record; refusing deletion")
                candidate_paths = [item.get("filename")]
                previous_filename = item.get("previous_filename")
                if previous_filename is not None:
                    candidate_paths.append(previous_filename)
                for path in candidate_paths:
                    if not isinstance(path, str) or not path or path in changed_paths:
                        raise TaskError("branch comparison contains an invalid or duplicate changed path; refusing deletion")
                    changed_paths.append(path)
            if len(changed_paths) >= MAX_BRANCH_DELETE_CHANGED_PATHS:
                raise TaskError("branch comparison changed-path inventory exceeds the bounded path window; refusing deletion")
            if not history_only and changed_paths:
                raise TaskError("branch comparison reports changes without unique commits; refusing deletion")
        archive_tag_proof = None
        archive_tag_used = False
        unique_paths_discarded = []
        archive_tag = p.get("archive_tag")
        archive_tag_sha = p.get("expected_archive_tag_sha")
        if archive_tag is not None or archive_tag_sha is not None:
            if not isinstance(archive_tag, str) or not isinstance(archive_tag_sha, str):
                raise TaskError("archive tag proof requires both archive_tag and expected_archive_tag_sha",
                    stage="archive_tag_guard", field="params.archive_tag", code="ARCHIVE_TAG_PROOF_INVALID")
            archive_tag_refs = _call_with_stage(client, "archive_tag_ref_lookup", client.paginate,
                repo + "/git/matching-refs/tags/archive/")
            tag_ref = next(
                (item for item in archive_tag_refs
                 if item.get("ref") == "refs/tags/" + archive_tag),
                None,
            )
            tag_ref_object = tag_ref.get("object") if isinstance(tag_ref, dict) else None
            if (
                not isinstance(tag_ref_object, dict)
                or tag_ref_object.get("type") != "tag"
                or tag_ref_object.get("sha") != archive_tag_sha
            ):
                raise TaskError("archive tag must resolve to the expected annotated tag object SHA",
                    stage="archive_tag_guard", field="params.expected_archive_tag_sha", code="ARCHIVE_TAG_PROOF_INVALID")
            tag_object = _call_with_stage(client, "archive_tag_object_lookup", client.get,
                repo + "/git/tags/" + archive_tag_sha)
            tag_target = tag_object.get("object") if isinstance(tag_object, dict) else None
            annotation = tag_object.get("message") if isinstance(tag_object, dict) else None
            annotation_lines = {line.strip() for line in annotation.splitlines()} if isinstance(annotation, str) else set()
            required_annotation = {
                "Ref: refs/heads/" + branch,
                "Commit: " + expected_sha,
                "Disposition: archive",
                "Release: false",
            }
            if (
                not isinstance(tag_object, dict)
                or tag_object.get("tag") != archive_tag
                or not isinstance(tag_target, dict)
                or tag_target.get("type") != "commit"
                or tag_target.get("sha") != expected_sha
                or not required_annotation.issubset(annotation_lines)
                or "Disposition: release" in annotation_lines
                or "Release: true" in annotation_lines
            ):
                raise TaskError("annotated archive tag must name the exact branch ref and expected commit SHA and explicitly declare archive, not release",
                    stage="archive_tag_guard", field="params.archive_tag", code="ARCHIVE_TAG_PROOF_INVALID")
            archive_tag_proof = {
                "tag": archive_tag,
                "tag_object_sha": archive_tag_sha,
                "target_commit_sha": expected_sha,
            }

        merged_pr_proof = None
        replacement_pr_transfer_proof: dict[str, Any] | None = None
        if changed_paths and (history_only or comparison_mode == "tree_only"):
            def merged_pr_content_proof() -> dict[str, Any] | None:
                # A branch commit can be fully merged by PR even after the default branch
                # later edits the same file. Blob equality against today's tree is not a
                # reliable substitute for merged-commit ancestry.
                associated_prs = _call_with_stage(
                    client, "merged_pr_commit_pull_request_inventory", client.paginate,
                    repo + "/commits/" + expected_sha + "/pulls?per_page=100",
                )
                if not isinstance(associated_prs, list) or len(associated_prs) > 100:
                    raise TaskError("merged pull-request association inventory is incomplete or oversized; refusing deletion")
                for pr in associated_prs:
                    if not isinstance(pr, dict):
                        raise TaskError("merged pull-request association inventory contains a malformed record; refusing deletion")
                    base = pr.get("base") if isinstance(pr.get("base"), dict) else {}
                    head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
                    merge_sha = pr.get("merge_commit_sha")
                    pr_number = pr.get("number")
                    if (
                        not pr.get("merged_at")
                        or base.get("ref") != default_branch
                        or type(pr_number) is not int or pr_number <= 0
                        or not isinstance(merge_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", merge_sha)
                        or not isinstance(head.get("sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", head["sha"])
                    ):
                        continue
                    reachability = _call_with_stage(
                        client, "merged_pull_request_default_branch_reachability", client.get,
                        repo + "/compare/" + merge_sha + "..." + urllib.parse.quote(default_branch, safe="/"),
                    )
                    merge_base = reachability.get("merge_base_commit") if isinstance(reachability, dict) else None
                    if (
                        not isinstance(reachability, dict)
                        or type(reachability.get("ahead_by")) is not int
                        or reachability.get("behind_by") != 0
                        or not isinstance(merge_base, dict)
                        or merge_base.get("sha") != merge_sha
                    ):
                        continue
                    return {
                        "pull_request_number": pr_number,
                        "pull_request_head_sha": head["sha"],
                        "merge_commit_sha": merge_sha,
                    }
                return None

            def path_entry(
                commit_sha: str,
                path: str,
                stage: str,
                commit_tree_cache: dict[str, str],
                tree_cache: dict[str, dict[str, tuple[str, str, str]]],
            ) -> tuple[str, str, str] | None:
                nonlocal tree_lookup_count
                parts = path.split("/")
                if (
                    not parts or len(parts) > MAX_BRANCH_DELETE_PATH_DEPTH
                    or any(not part or part in {".", ".."} for part in parts)
                ):
                    raise TaskError("branch comparison path is invalid or too deep; refusing deletion")
                tree_sha = commit_tree_cache.get(commit_sha)
                if tree_sha is None:
                    commit = _call_with_stage(
                        client, stage + "_commit", client.get, repo + "/git/commits/" + commit_sha
                    )
                    tree_sha = (commit.get("tree") or {}).get("sha") if isinstance(commit, dict) else None
                    if not isinstance(tree_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", tree_sha):
                        raise TaskError("branch commit tree identity is incomplete; refusing deletion")
                    commit_tree_cache[commit_sha] = tree_sha
                for index, part in enumerate(parts):
                    entries = tree_cache.get(tree_sha)
                    if entries is None:
                        tree = _call_with_stage(
                            client, stage + "_tree", client.get, repo + "/git/trees/" + tree_sha
                        )
                        raw_entries = tree.get("tree") if isinstance(tree, dict) else None
                        if not isinstance(tree, dict) or tree.get("truncated") is not False or not isinstance(raw_entries, list):
                            raise TaskError("nonrecursive path tree inventory is incomplete or truncated; refusing deletion")
                        tree_lookup_count += 1
                        if tree_lookup_count > MAX_BRANCH_DELETE_TREE_LOOKUPS:
                            raise TaskError("branch path tree inspection exceeds the bounded tree-lookup safety budget; refusing deletion")
                        entries = {}
                        for entry in raw_entries:
                            if not isinstance(entry, dict):
                                raise TaskError("nonrecursive tree entry is malformed; refusing deletion")
                            name = entry.get("path")
                            kind = entry.get("type")
                            mode = entry.get("mode")
                            object_sha = entry.get("sha")
                            if (
                                not isinstance(name, str) or not name or "/" in name or name in entries
                                or kind not in {"blob", "tree", "commit"}
                                or not isinstance(mode, str)
                                or not isinstance(object_sha, str)
                                or not re.fullmatch(r"[0-9a-f]{40}", object_sha)
                            ):
                                raise TaskError("nonrecursive tree contains an invalid or duplicate entry; refusing deletion")
                            entries[name] = (kind, mode, object_sha)
                        tree_cache[tree_sha] = entries
                    entry = entries.get(part)
                    if entry is None:
                        return None
                    if index == len(parts) - 1:
                        return entry
                    if entry[0] != "tree":
                        return None
                    tree_sha = entry[2]
                return None

            def verified_path_entry(
                commit_sha: str,
                path: str,
                stage: str,
                commit_tree_cache: dict[str, str],
                tree_cache: dict[str, dict[str, tuple[str, str, str]]],
            ) -> tuple[str, str, str] | None:
                try:
                    return path_entry(commit_sha, path, stage, commit_tree_cache, tree_cache)
                except (TaskError, GitHubAPIError) as tree_error:
                    if comparison_mode != "tree_only":
                        raise
                    detail = tree_error.safe_message if isinstance(tree_error, GitHubAPIError) else str(tree_error)
                    raise TaskError(
                        "bounded tree-only path inspection could not establish complete lifecycle evidence: "
                        + detail,
                        stage="branch_unique_commit_comparison",
                        code="LIFECYCLE_EVIDENCE_INCOMPLETE",
                    ) from tree_error

            def branch_content_is_preserved(
                branch_entry: tuple[str, str, str] | None,
                default_entry: tuple[str, str, str] | None,
                path: str,
            ) -> bool:
                if (
                    branch_entry is None or default_entry is None
                    or branch_entry[0] != "blob" or default_entry[0] != "blob"
                    or branch_entry[1] != default_entry[1]
                ):
                    return False
                contents: list[bytes] = []
                for entry, stage in ((branch_entry, "branch_blob_content"), (default_entry, "default_blob_content")):
                    blob = _call_with_stage(client, stage, client.get, repo + "/git/blobs/" + entry[2])
                    if (
                        not isinstance(blob, dict) or blob.get("sha") != entry[2]
                        or blob.get("encoding") != "base64" or not isinstance(blob.get("content"), str)
                    ):
                        raise TaskError(
                            "branch lifecycle blob content is incomplete or does not match its tree identity",
                            stage="branch_unique_commit_comparison",
                            code="LIFECYCLE_EVIDENCE_INCOMPLETE",
                        )
                    try:
                        decoded = _decode_github_blob_content(blob["content"])
                    except (ValueError, base64.binascii.Error) as exc:
                        raise TaskError(
                            "branch lifecycle blob content is not valid base64",
                            stage="branch_unique_commit_comparison",
                            code="LIFECYCLE_EVIDENCE_INCOMPLETE",
                        ) from exc
                    contents.append(decoded)
                return _is_ordered_line_subset(contents[0], contents[1])

            default_commit_tree_cache: dict[str, str] = {}
            branch_commit_tree_cache: dict[str, str] = {}
            default_tree_cache: dict[str, dict[str, tuple[str, str, str]]] = {}
            branch_tree_cache: dict[str, dict[str, tuple[str, str, str]]] = {}

            def replacement_pr_content_proof(pr_number: int) -> dict[str, Any] | None:
                pr = _call_with_stage(
                    client, "replacement_pr_lookup", client.get,
                    repo + "/pulls/" + str(pr_number),
                )
                base = pr.get("base") if isinstance(pr, dict) and isinstance(pr.get("base"), dict) else {}
                base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
                head = pr.get("head") if isinstance(pr, dict) and isinstance(pr.get("head"), dict) else {}
                head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
                merge_sha = pr.get("merge_commit_sha") if isinstance(pr, dict) else None
                if (
                    not isinstance(pr, dict)
                    or pr.get("number") != pr_number
                    or not pr.get("merged_at")
                    or pr.get("state") != "closed"
                    or base.get("ref") != default_branch
                    or base_repo.get("full_name") != repository.get("full_name")
                    or not isinstance(head.get("sha"), str)
                    or not re.fullmatch(r"[0-9a-f]{40}", head["sha"])
                    or not isinstance(merge_sha, str)
                    or not re.fullmatch(r"[0-9a-f]{40}", merge_sha)
                ):
                    return None
                reachability = _call_with_stage(
                    client, "replacement_pr_default_branch_reachability", client.get,
                    repo + "/compare/" + merge_sha + "..." + expected_default_sha + "?per_page=1",
                )
                merge_base = reachability.get("merge_base_commit") if isinstance(reachability, dict) else None
                if (
                    not isinstance(reachability, dict)
                    or type(reachability.get("ahead_by")) is not int
                    or reachability.get("behind_by") != 0
                    or not isinstance(merge_base, dict)
                    or merge_base.get("sha") != merge_sha
                ):
                    return None

                replacement_commit_tree_cache: dict[str, str] = {}
                replacement_tree_cache: dict[str, dict[str, tuple[str, str, str]]] = {}
                for changed_path in changed_paths:
                    branch_entry = verified_path_entry(
                        expected_sha, changed_path, "replacement_branch",
                        branch_commit_tree_cache, branch_tree_cache,
                    )
                    merged_entry = verified_path_entry(
                        merge_sha, changed_path, "replacement_merge",
                        replacement_commit_tree_cache, replacement_tree_cache,
                    )
                    if branch_entry != merged_entry:
                        return None
                return {
                    "pull_request_number": pr_number,
                    "pull_request_branch": head["ref"],
                    "pull_request_head_sha": head["sha"],
                    "merge_commit_sha": merge_sha,
                    "proof_type": "replacement_pr_tree_content",
                }

            def replacement_pr_open_transfer_proof(
                pr_number: int, expected_branch: str, expected_head_sha: str
            ) -> dict[str, Any] | None:
                pr = _call_with_stage(
                    client, "open_replacement_pr_lookup", client.get,
                    repo + "/pulls/" + str(pr_number),
                )
                base = pr.get("base") if isinstance(pr, dict) and isinstance(pr.get("base"), dict) else {}
                base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
                head = pr.get("head") if isinstance(pr, dict) and isinstance(pr.get("head"), dict) else {}
                head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
                if (
                    not isinstance(pr, dict)
                    or pr.get("number") != pr_number
                    or pr.get("state") != "open"
                    or pr.get("merged_at")
                    or base.get("ref") != default_branch
                    or base_repo.get("full_name") != repository.get("full_name")
                    or head.get("ref") != expected_branch
                    or head.get("sha") != expected_head_sha
                    or head_repo.get("full_name") != repository.get("full_name")
                ):
                    return None

                replacement_commit_tree_cache: dict[str, str] = {}
                replacement_tree_cache: dict[str, dict[str, tuple[str, str, str]]] = {}
                path_evidence: list[dict[str, str]] = []
                for changed_path in changed_paths:
                    branch_entry = verified_path_entry(
                        expected_sha, changed_path, "open_replacement_branch",
                        branch_commit_tree_cache, branch_tree_cache,
                    )
                    replacement_entry = verified_path_entry(
                        expected_head_sha, changed_path, "open_replacement_head",
                        replacement_commit_tree_cache, replacement_tree_cache,
                    )
                    if branch_entry is None or branch_entry != replacement_entry:
                        return None
                    path_evidence.append({
                        "path": changed_path,
                        "type": branch_entry[0],
                        "mode": branch_entry[1],
                        "branch_blob_sha": branch_entry[2],
                        "replacement_blob_sha": replacement_entry[2],
                    })
                return {
                    "pull_request_number": pr_number,
                    "pull_request_branch": expected_branch,
                    "pull_request_head_sha": expected_head_sha,
                    "merge_commit_sha": "",
                    "proof_type": "replacement_pr_open_transfer",
                    "path_evidence": path_evidence,
                }

            replacement_pr_proof_attempted = False
            for path in changed_paths:
                default_entry = verified_path_entry(
                    expected_default_sha, path, "default_branch",
                    default_commit_tree_cache, default_tree_cache,
                )
                branch_entry = verified_path_entry(
                    expected_sha, path, "branch",
                    branch_commit_tree_cache, branch_tree_cache,
                )
                if default_entry is None and branch_entry is None:
                    # Both complete, untruncated trees prove this path is absent on both sides.
                    # Verified absence is preserved absence; there is no content to discard.
                    continue
                if default_entry != branch_entry:
                    if archive_tag_proof is not None:
                        # The verified annotated tag preserves the exact branch commit.
                        # Do not download potentially oversized blob contents just to
                        # prove line-subset preservation when this recovery proof exists.
                        archive_tag_used = True
                    elif branch_content_is_preserved(branch_entry, default_entry, path):
                        # Without an archive proof, a file may differ at the blob level
                        # because the default branch added lines while retaining every
                        # branch line in order.
                        continue
                    elif p.get("lifecycle_disposition") == "DISCARD" and p.get("confirm_unique_content_discard") is True:
                        unique_paths_discarded.append(path)
                    else:
                        if merged_pr_proof is None:
                            merged_pr_proof = merged_pr_content_proof()
                        if (
                            merged_pr_proof is None
                            and replacement_pr_number is not None
                            and not replacement_pr_proof_attempted
                        ):
                            replacement_pr_proof_attempted = True
                            if replacement_pr_branch is not None and replacement_pr_head_sha is not None:
                                replacement_pr_transfer_proof = replacement_pr_open_transfer_proof(
                                    replacement_pr_number, replacement_pr_branch, replacement_pr_head_sha
                                )
                            if replacement_pr_transfer_proof is None:
                                merged_pr_proof = replacement_pr_content_proof(replacement_pr_number)
                        if merged_pr_proof is not None or replacement_pr_transfer_proof is not None:
                            # The exact branch content is either on the default branch
                            # through a merged PR or byte-identically transferred to an
                            # explicitly bound, still-open replacement PR.
                            break
                        raise TaskError("branch has unique tree content not preserved on the default branch; integrate wanted changes or explicitly choose DISCARD with confirm_unique_content_discard=true.", stage="branch_content_guard", field="params.lifecycle_evidence", code="BRANCH_CONTENT_NOT_PRESERVED")
        if p.get("lifecycle_disposition") == "DISCARD" and not unique_paths_discarded:
            raise TaskError("DISCARD disposition was supplied but no unique tree content was found; use DELETE instead.", stage="branch_content_guard", field="params.lifecycle_disposition", code="DISCARD_WITHOUT_UNIQUE_CONTENT")

        ruleset_summaries = _call_with_stage(client, "active_ruleset_inventory", client.paginate,
            repo + "/rulesets?includes_parents=true")
        full_ref = "refs/heads/" + branch
        for summary in ruleset_summaries:
            if summary.get("target") != "branch" or summary.get("enforcement") != "active":
                continue
            ruleset_id = summary.get("id")
            if type(ruleset_id) is not int or ruleset_id <= 0:
                raise TaskError("active ruleset identity is unavailable; refusing deletion")
            ruleset = _call_with_stage(client, "active_ruleset_detail", client.get, repo + "/rulesets/" + str(ruleset_id))
            if not isinstance(ruleset, dict) or not isinstance(ruleset.get("conditions"), dict):
                raise TaskError("active ruleset conditions are inaccessible; refusing deletion")
            ref_conditions = (ruleset.get("conditions") or {}).get("ref_name") or {}
            includes = ref_conditions.get("include") or []
            excludes = ref_conditions.get("exclude") or []
            def matches(pattern: str) -> bool:
                if pattern == "~ALL": return True
                if pattern == "~DEFAULT_BRANCH": return branch == default_branch
                return fnmatch.fnmatchcase(full_ref, pattern)
            if (not includes or any(matches(x) for x in includes)) and not any(matches(x) for x in excludes):
                raise TaskError("branch may be protected by an active repository ruleset")
        open_prs = _call_with_stage(client, "open_pull_request_inventory", client.paginate, repo + "/pulls?state=open&per_page=100")
        if any((pr.get("head") or {}).get("ref") == branch or (pr.get("base") or {}).get("ref") == branch for pr in open_prs):
            raise TaskError("branch is referenced by an open pull request")
        repo_parts = repo.strip("/").split("/")
        if len(repo_parts) != 3 or repo_parts[0] != "repos":
            raise TaskError("target repository identity is invalid; refusing branch deletion")
        repository_full_name = f"{repo_parts[1]}/{repo_parts[2]}"
        open_issues_by_number: dict[int, dict[str, Any]] = {}
        for search_term in (branch, expected_sha):
            query = (
                f'repo:{repository_full_name} is:issue is:open '
                f'in:title,body "{search_term}"'
            )
            search_path = (
                "/search/issues?q=" + urllib.parse.quote(query, safe="") + "&per_page=20"
            )
            search_result = _call_with_stage(
                client, "open_issue_dependency_inventory", client.get, search_path
            )
            if (
                not isinstance(search_result, dict)
                or not isinstance(search_result.get("items"), list)
                or type(search_result.get("total_count")) is not int
                or search_result.get("incomplete_results") is not False
                or search_result["total_count"] != len(search_result["items"])
            ):
                raise TaskError(
                    "open Issue dependency search is incomplete or truncated; refusing branch deletion",
                    stage="open_issue_dependency_inventory",
                    field="params.ref",
                    code="OPEN_ISSUE_DEPENDENCY_INVENTORY_INCOMPLETE",
                )
            for issue in search_result["items"]:
                if (
                    not isinstance(issue, dict)
                    or issue.get("repository_url") != API + repo
                    or type(issue.get("number")) is not int
                ):
                    raise TaskError(
                        "open Issue dependency search returned an unbound result; refusing branch deletion",
                        stage="open_issue_dependency_inventory",
                        field="params.ref",
                        code="OPEN_ISSUE_DEPENDENCY_INVENTORY_INVALID",
                    )
                open_issues_by_number[issue["number"]] = issue
        open_issues = list(open_issues_by_number.values())
        source_issue_raw = os.environ.get("GATEWAY_SOURCE_ISSUE_NUMBER", "")
        try:
            source_issue_number = int(source_issue_raw) if source_issue_raw else None
        except ValueError as exc:
            raise TaskError("source Issue identity is invalid; refusing branch deletion") from exc
        if source_issue_number is not None and source_issue_number <= 0:
            raise TaskError("source Issue identity is invalid; refusing branch deletion")
        def issue_references_branch_or_sha(issue: dict[str, Any]) -> bool:
            title = str(issue.get("title") or "")
            body = str(issue.get("body") or "")
            text = title + "\\n" + body
            # Match a complete ref token. A shorter branch must not match a
            # different branch that merely shares its prefix (for example,
            # "fix/foo" versus "fix/foo-rebased").
            branch_tokens = [branch, "heads/" + branch, "refs/heads/" + branch,
                             "tree/" + branch, "blob/" + branch]
            branch_match = any(
                re.search(
                    r"(?<![A-Za-z0-9._/-])" + re.escape(token) + r"(?![A-Za-z0-9._/-])",
                    text,
                )
                for token in branch_tokens[:1]
            ) or any(
                re.search(
                    r"(?<![A-Za-z0-9._-])" + re.escape(token) + r"(?![A-Za-z0-9._/-])",
                    text,
                )
                for token in branch_tokens[1:]
            )
            sha_match = re.search(
                r"(?<![0-9a-fA-F])" + re.escape(expected_sha) + r"(?![0-9a-fA-F])",
                text,
                re.IGNORECASE,
            )
            return branch_match or sha_match is not None

        ignored_state_index_issue_count = sum(
            1 for issue in open_issues
            if _is_machine_state_index_issue(issue) and issue_references_branch_or_sha(issue)
        )
        if any(
            issue_references_branch_or_sha(issue)
            for issue in open_issues
            if "pull_request" not in issue
            and issue.get("number") != source_issue_number
            and not _is_machine_state_index_issue(issue)
        ):
            raise TaskError("an open Issue other than this deletion request references the branch or SHA; lifecycle dependency must be resolved first")
        active_workflow_statuses = ("queued", "in_progress", "waiting", "pending", "requested")
        for workflow_status in active_workflow_statuses:
            active_run = _call_with_stage(
                client, "active_workflow_inventory_" + workflow_status,
                _active_branch_workflow_run, client, repo, branch, expected_sha, workflow_status,
            )
            if active_run is not None:
                raise TaskError(
                    f"branch has an active or pending workflow run on exact branch {branch} "
                    f"and expected SHA {expected_sha}; run_id={active_run.get('id')}; status={workflow_status}"
                )
        if p.get("lifecycle_disposition") not in {"DELETE", "DISCARD"}:
            raise TaskError("explicit DELETE/DISCARD lifecycle disposition is required")
        if owner_standing_authorization is None and p.get("confirm_no_linked_issue_work") is not True:
            raise TaskError("no-linked-work confirmation is required outside the owner standing authorization scope")
        if p.get("lifecycle_disposition") == "DISCARD":
            if owner_standing_authorization is None and p.get("confirm_unique_content_discard") is not True:
                raise TaskError("explicit unique-content discard confirmation is required outside the owner standing authorization scope")
            if owner_standing_authorization is not None and not any(word in str(p.get("lifecycle_evidence", "")).casefold() for word in ("obsolete", "superseded", "duplicated", "unwanted", "already integrated")):
                raise TaskError("owner-authorized DISCARD requires lifecycle evidence explaining why unique content is obsolete, superseded, duplicated, unwanted, or already integrated")
        # GitHub does not offer a conditional delete; revalidate both immutable preconditions immediately before mutation.
        latest_default = _call_with_stage(client, "pre_delete_default_branch_revalidation", client.get,
            repo + "/git/ref/heads/" + urllib.parse.quote(default_branch, safe="/"))
        if latest_default.get("object", {}).get("sha") != expected_default_sha:
            raise TaskError("default branch changed during lifecycle preflight; refusing deletion")
        latest = _call_with_stage(client, "pre_delete_ref_revalidation", client.get,
            repo + "/git/ref/heads/" + urllib.parse.quote(branch, safe="/"))
        if latest.get("object", {}).get("sha") != expected_sha:
            raise TaskError("branch SHA changed during preflight; refusing deletion")
        if replacement_pr_transfer_proof is not None:
            latest_transfer_proof = replacement_pr_open_transfer_proof(
                replacement_pr_number, replacement_pr_branch, replacement_pr_head_sha
            )
            if latest_transfer_proof != replacement_pr_transfer_proof:
                raise TaskError(
                    "replacement PR head or transferred path content changed during preflight; refusing deletion",
                    stage="branch_content_guard",
                    field="params.replacement_pr_head_sha",
                    code="STALE_REPLACEMENT_PR_HEAD",
                )
        _call_with_stage(client, "delete_ref", client.request, "DELETE", repo + "/git/refs/heads/" + urllib.parse.quote(branch, safe="/"))
        ref_path = repo + "/git/ref/heads/" + urllib.parse.quote(branch, safe="/")
        _verify_ref_absent(client, ref_path, "branch ref", "read_after_delete")
        return _result(op, "ok", {
            "deleted_ref": ref, "previous_sha": latest.get("object", {}).get("sha"),
            "expected_default_branch_sha": expected_default_sha, "default_branch": default_branch,
            "ignored_machine_state_index_issue_count": ignored_state_index_issue_count,
            "ahead_by": ahead_by, "behind_by": behind_by, "history_only": history_only,
            "comparison_mode": comparison_mode,
            "changed_paths_preserved": not archive_tag_used and not unique_paths_discarded,
            "merged_pr_content_preserved": merged_pr_proof is not None,
            "merged_pr_number": merged_pr_proof["pull_request_number"] if merged_pr_proof else None,
            "merged_pr_head_sha": merged_pr_proof["pull_request_head_sha"] if merged_pr_proof else "",
            "merged_pr_merge_commit_sha": merged_pr_proof["merge_commit_sha"] if merged_pr_proof else "",
            "replacement_pr_content_preserved": bool(merged_pr_proof and merged_pr_proof.get("proof_type") == "replacement_pr_tree_content") or replacement_pr_transfer_proof is not None,
            "replacement_pr_number": replacement_pr_transfer_proof["pull_request_number"] if replacement_pr_transfer_proof else (merged_pr_proof["pull_request_number"] if merged_pr_proof and merged_pr_proof.get("proof_type") == "replacement_pr_tree_content" else None),
            "replacement_pr_merge_commit_sha": merged_pr_proof["merge_commit_sha"] if merged_pr_proof and merged_pr_proof.get("proof_type") == "replacement_pr_tree_content" else "",
            "replacement_pr_branch": replacement_pr_transfer_proof["pull_request_branch"] if replacement_pr_transfer_proof else (merged_pr_proof.get("pull_request_branch", "") if merged_pr_proof and merged_pr_proof.get("proof_type") == "replacement_pr_tree_content" else ""),
            "replacement_pr_head_sha": replacement_pr_transfer_proof["pull_request_head_sha"] if replacement_pr_transfer_proof else (merged_pr_proof.get("pull_request_head_sha", "") if merged_pr_proof and merged_pr_proof.get("proof_type") == "replacement_pr_tree_content" else ""),
            "replacement_pr_path_evidence": replacement_pr_transfer_proof.get("path_evidence", []) if replacement_pr_transfer_proof else [],
            "transferred_to_open_pr": replacement_pr_transfer_proof is not None,
            "preserved_on_default_branch": not unique_paths_discarded and not archive_tag_used and replacement_pr_transfer_proof is None,
            "unique_content_discarded": bool(unique_paths_discarded),
            "discarded_unique_paths": unique_paths_discarded,
            "changed_path_count": len(changed_paths),
            "tree_inspection": "bounded_tree_only_and_path_scoped_nonrecursive" if comparison_mode == "tree_only" else "bounded_path_scoped_nonrecursive",
            "tree_lookup_count": tree_lookup_count,
            "archive_tag_verified": archive_tag_proof is not None, "archive_tag_used": archive_tag_used,
            "archive_tag": archive_tag_proof["tag"] if archive_tag_proof else "",
            "archive_tag_object_sha": archive_tag_proof["tag_object_sha"] if archive_tag_proof else "",
            "archive_target_commit_sha": archive_tag_proof["target_commit_sha"] if archive_tag_proof else "",
            "lifecycle_disposition": p.get("lifecycle_disposition"),
            "branch_inventory_complete": True, "open_issue_inventory_complete": True,
            "active_workflow_inventory_complete": True,
            "atomic_sha_guard": False, "expected_sha_guard": True,
            "owner_standing_authorization": owner_standing_authorization,
        })

    if op.startswith("rest.tags."):
        if op.endswith(".list"):
            return _result(op, "ok", client.paginate(repo + "/tags"))
        ref_path = _git_reference_path(repo, "tags", p["tag"])
        if op.endswith(".create"):
            try:
                client.get(ref_path)
                raise TaskError("tag already exists; tags are immutable by default")
            except GitHubAPIError as exc:
                if exc.status != 404:
                    raise
            commit = client.get(repo + "/commits/" + _segment(p["target_sha"], "target commit SHA"))
            if not isinstance(commit, dict) or commit.get("sha") != p["target_sha"]:
                raise TaskError("tag target does not resolve to the exact requested commit SHA")
            if p["tag"].startswith("v"):
                version = _version_marker_at_commit(client, repo, p["target_sha"])
                if p["tag"] != "v" + version:
                    raise TaskError("version tag must exactly equal v plus VERSION at the target commit")
            tag_obj = {"tag":p["tag"],"message":p["message"],"object":p["target_sha"],"type":"commit"}
            if "tagger_name" in p or "tagger_email" in p:
                if not p.get("tagger_name") or not p.get("tagger_email"):
                    raise TaskError("tagger_name and tagger_email must be supplied together")
                tag_obj["tagger"]={"name":p["tagger_name"],"email":p["tagger_email"],"date":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())}
            created, _ = client.request("POST", repo + "/git/tags", tag_obj)
            ref_created, _ = client.request("POST", repo + "/git/refs", {"ref":"refs/tags/"+p["tag"],"sha":created["sha"]})
            ref_readback = client.get(ref_path)
            if ref_readback.get("object", {}).get("sha") != created["sha"]:
                raise TaskError("created tag ref does not point to the new annotated tag object")
            tag_readback = client.get(repo + "/git/tags/" + _segment(created["sha"], "tag object SHA"))
            if tag_readback.get("object", {}).get("sha") != p["target_sha"]:
                raise TaskError("created annotated tag does not resolve to the requested commit")
            return _result(op, "ok", {"tag":p["tag"],"tag_object_sha":created["sha"],
                "target_sha":p["target_sha"],"ref":ref_created,"verified":True})
        current = client.get(ref_path)
        if current.get("object",{}).get("sha") != p["expected_sha"]:
            raise TaskError("tag ref SHA changed; refusing deletion")
        releases = client.paginate(repo + "/releases")
        if any(item.get("tag_name") == p["tag"] for item in releases):
            raise TaskError("tag is referenced by a GitHub Release and cannot be deleted")
        client.request("DELETE", _git_reference_path(repo, "tags", p["tag"], plural=True))
        _verify_ref_absent(client, ref_path, "tag ref")
        return _result(op, "ok", {"deleted_tag":p["tag"],"previous_sha":p["expected_sha"]})

    if op.startswith("rest.releases."):
        if op == "rest.releases.create_evidence":
            return _create_evidence_release(client, request, target_info)
        if op.endswith(".list"):
            return _result(op, "ok", client.paginate(repo + "/releases"))
        if op == "rest.releases.publish_bundle":
            return _publish_release_bundle(client, request, token)
        if op == "rest.releases.publish_from_workflow":
            retry_predecessor = None
            if p.get("retry_of_issue_number") is not None:
                retry_predecessor = _load_release_retry_predecessor(
                    gateway_token, request, source_issue_number
                )
            return _publish_release_from_workflow(
                client, request, token, retry_predecessor=retry_predecessor
            )
        if op.endswith(".create"):
            tag_name = _segment(p["tag_name"], "tag name")
            if p["name"] != tag_name:
                raise TaskError("release name must exactly equal tag_name")
            tag_commit = _resolve_tag_commit(client, repo, tag_name)
            version = _version_marker_at_commit(client, repo, tag_commit)
            expected_prerelease = "-" in version
            if p["prerelease"] is not expected_prerelease:
                raise TaskError("prerelease must match the prerelease status of VERSION at the tag target")
            if "target_commitish" in p and p["target_commitish"] != tag_commit:
                raise TaskError("target_commitish must equal the exact peeled tag commit SHA")
            changelog_heading = _changelog_heading_at_commit(client, repo, tag_commit, version)
            if changelog_heading not in p["body"]:
                raise TaskError("release notes must include the exact matching CHANGELOG.md section heading")
            existing=client.paginate(repo+"/releases")
            if any(x.get("tag_name")==tag_name for x in existing):
                raise TaskError("a release already exists for this tag")
            body = {"tag_name":tag_name,"name":tag_name,"draft":_check_bool(p,"draft",True),
                    "prerelease":expected_prerelease,"body":p["body"]}
            result,_=client.request("POST",repo+"/releases",body)
            if not isinstance(result, dict) or type(result.get("id")) is not int or result["id"] <= 0:
                raise TaskError("release creation response did not contain a valid release ID")
            readback=client.get(repo+"/releases/"+str(result["id"]))
            if (not isinstance(readback, dict) or readback.get("tag_name") != tag_name
                    or readback.get("name") != tag_name
                    or readback.get("prerelease") is not expected_prerelease
                    or readback.get("draft") is not body["draft"]
                    or readback.get("body") != p["body"]):
                raise TaskError("created Release metadata failed exact read-after-write verification")
            if _resolve_tag_commit(client, repo, tag_name) != tag_commit:
                raise TaskError("release tag target changed during publication")
            return _result(op,"ok",{**readback,"verified":True,"target_sha":tag_commit,
                "version":version,"changelog_heading":changelog_heading})
        release_id=p["release_id"]
        path=repo+"/releases/"+str(release_id)
        if op.endswith(".asset_upload_from_artifact"):
            raw, source = _artifact_payload(client, request, token)
            release=client.get(path)
            if not isinstance(release,dict) or release.get("id")!=release_id:
                raise TaskError("release does not belong to the requested target repository")
            name=_segment(p["name"],"asset name")
            if any(item.get("name")==p["name"] for item in (release.get("assets") or [])):
                raise TaskError("a release asset with this name already exists")
            query=urllib.parse.urlencode({"name":p["name"]})
            uploaded,_=client.request("POST",f"/repos/{request.repository}/releases/{release_id}/assets?{query}",
                host=UPLOAD_API,content_type=p["content_type"],raw=raw)
            readback=client.get(path)
            assets=readback.get("assets") or []
            verified=next((item for item in assets if item.get("name")==p["name"]),None)
            if not verified or verified.get("size")!=len(raw):
                raise TaskError("uploaded release asset failed read-after-write verification")
            remote_digest=verified.get("digest")
            if remote_digest and remote_digest not in {"sha256:"+source["sha256"],source["sha256"]}:
                raise TaskError("uploaded release asset digest does not match the source artifact")
            return _result(op,"ok",{"release_id":release_id,"asset_id":verified.get("id"),
                "asset_name":verified.get("name"),"size":verified.get("size"),
                "sha256":source["sha256"],"remote_digest_verified":bool(remote_digest),
                "source":source})
        if op.endswith(".asset_upload"):
            raw=base64.b64decode(p["content_base64"],validate=True)
            if len(raw)>24_000: raise TaskError("release asset exceeds 24 KB")
            release=client.get(path)
            if any(item.get("name")==p["name"] for item in (release.get("assets") or [])):
                raise TaskError("a release asset with this name already exists")
            name=_segment(p["name"],"asset name")
            query=urllib.parse.urlencode({"name":p["name"]})
            client.request("POST",f"/repos/{request.repository}/releases/{release_id}/assets?{query}",
                host=UPLOAD_API,content_type=p["content_type"],raw=raw)
            readback=client.get(path)
            asset=next((item for item in (readback.get("assets") or []) if item.get("name")==p["name"]),None)
            if not asset or asset.get("size")!=len(raw):
                raise TaskError("uploaded release asset failed read-after-write verification")
            digest=hashlib.sha256(raw).hexdigest()
            remote_digest=asset.get("digest")
            if remote_digest and remote_digest not in {"sha256:"+digest,digest}:
                raise TaskError("uploaded release asset digest does not match the submitted content")
            return _result(op,"ok",{"release_id":release_id,"asset_id":asset.get("id"),
                "asset_name":asset.get("name"),"size":asset.get("size"),"sha256":digest,
                "remote_digest_verified":bool(remote_digest)})
        if op.endswith(".publish"):
            release = client.get(path)
            if not isinstance(release, dict) or release.get("id") != release_id:
                raise TaskError("release does not belong to the requested target repository")
            tag_name = _segment(release.get("tag_name"), "release tag name")
            if release.get("name") != tag_name:
                raise TaskError("draft Release name must exactly equal its immutable tag name")
            tag_commit = _resolve_tag_commit(client, repo, tag_name)
            version = _version_marker_at_commit(client, repo, tag_commit, p.get("version_file", "VERSION"))
            expected_prerelease = "-" in version
            if release.get("prerelease") is not expected_prerelease:
                raise TaskError("draft Release prerelease flag does not match the configured version marker at the tag target")
            changelog_heading = _changelog_heading_at_commit(client, repo, tag_commit, version, p.get("changelog_file", "CHANGELOG.md"))
            expected_tag = p.get("tag_prefix", "v") + version + _release_tag_suffix_at_commit(client, repo, tag_commit, p)
            if tag_name != expected_tag:
                raise TaskError("draft Release tag does not match the configured version marker and tag template")
            if not isinstance(release.get("body"), str) or changelog_heading not in release["body"]:
                raise TaskError("draft Release notes must include the exact matching CHANGELOG.md section heading")
            if release.get("draft") is True:
                client.request("PATCH", path, {"draft":False})
            elif release.get("draft") is not False:
                raise TaskError("Release draft state must be an explicit boolean")
            readback = client.get(path)
            if (not isinstance(readback, dict) or readback.get("id") != release_id
                    or readback.get("tag_name") != tag_name or readback.get("name") != tag_name
                    or readback.get("prerelease") is not expected_prerelease
                    or readback.get("draft") is not False or readback.get("body") != release["body"]):
                raise TaskError("published Release metadata failed exact read-after-write verification")
            if _resolve_tag_commit(client, repo, tag_name) != tag_commit:
                raise TaskError("published Release tag target changed during publication")
            return _result(op,"ok",{**readback,"verified":True,"target_sha":tag_commit,
                "version":version,"changelog_heading":changelog_heading})
        elif op.endswith(".delete"):
            client.request("DELETE",path)
            try:
                client.get(path)
            except GitHubAPIError as exc:
                if exc.status == 404:
                    return _result(op,"ok",{"release_id":release_id,"deleted":True})
                raise
            raise TaskError("release still exists after deletion")
        elif op.endswith(".update"):
            release = client.get(path)
            if not isinstance(release, dict) or release.get("id") != release_id:
                raise TaskError("release does not belong to the requested target repository")
            tag_name = _segment(release.get("tag_name"), "release tag name")
            if release.get("name") != tag_name:
                raise TaskError("draft Release name must exactly equal its immutable tag name")
            tag_commit = _resolve_tag_commit(client, repo, tag_name)
            body = {key: p[key] for key in ("name", "body", "draft", "prerelease") if key in p}
            if "name" in body and body["name"] != tag_name:
                raise TaskError("release name must remain exactly equal to its immutable tag name")
            body["name"] = tag_name
            body["tag_name"] = tag_name
            client.request("PATCH", path, body)
            readback = client.get(path)
            if (not isinstance(readback, dict) or readback.get("id") != release_id
                    or readback.get("tag_name") != tag_name or readback.get("name") != tag_name
                    or any(readback.get(key) != p[key] for key in ("body", "draft", "prerelease") if key in p)):
                raise TaskError("updated Release metadata failed exact tag/name read-after-write verification")
            if _resolve_tag_commit(client, repo, tag_name) != tag_commit:
                raise TaskError("release tag target changed during metadata update")
            return _result(op, "ok", {**readback, "verified": True, "tag_target_sha": tag_commit})
        else:
            raise TaskError("unsupported release operation")

    if op == "rest.check_runs.list":
        sha=p["sha"]
        checks=client.paginate(repo+f"/commits/{sha}/check-runs")
        normalized=[]
        for check in checks:
            annotations=client.paginate(repo+f"/check-runs/{check['id']}/annotations")
            normalized.append({"id":check.get("id"),"name":check.get("name"),"status":check.get("status"),
                "conclusion":check.get("conclusion"),"started_at":check.get("started_at"),
                "completed_at":check.get("completed_at"),"html_url":check.get("html_url"),
                "output":check.get("output"),"annotations":annotations})
        return _result(op,"ok",{"sha":sha,"check_runs":normalized})

    if op == "rest.deployments.create":
        body={k:p[k] for k in ("ref","environment","auto_merge","required_contexts","task","payload","description","transient_environment","production_environment") if k in p}
        created,_=client.request("POST",repo+"/deployments",body)
        if not isinstance(created,dict) or type(created.get("id")) is not int or created["id"]<=0:
            raise TaskError("deployment creation response did not contain a valid deployment ID")
        deployment_path=repo+"/deployments/"+str(created["id"])
        current=client.get(deployment_path)
        if current.get("environment")!=p["environment"] or current.get("ref")!=p["ref"]:
            raise TaskError("created deployment read-back differs from requested environment or ref")
        if not isinstance(current.get("sha"),str) or not re.fullmatch(r"[0-9a-fA-F]{40}",current["sha"]):
            raise TaskError("created deployment read-back did not contain a full source SHA")
        return _result(op,"ok",{"deployment_id":created["id"],"environment":current["environment"],"ref":current["ref"],"sha":current["sha"],"task":current.get("task"),"verified":True})

    if op == "rest.deployments.list":
        query={k:p[k] for k in ("ref","environment","task") if k in p}
        suffix=("?"+urllib.parse.urlencode(query)) if query else ""
        deployments=client.paginate(repo+"/deployments"+suffix)
        fields=("id","environment","original_environment","sha","ref","task","created_at","updated_at","statuses_url","description","production_environment","transient_environment")
        normalized=[{**{key:item.get(key) for key in fields if key in item},
                     "creator_login":(item.get("creator") or {}).get("login")}
                    for item in deployments if isinstance(item,dict)]
        return _result(op,"ok",normalized)
    if op == "rest.deployment_statuses.list":
        return _result(op,"ok",client.paginate(repo+f"/deployments/{p['deployment_id']}/statuses"))
    if op == "rest.deployment_statuses.create":
        deployment_path=repo+f"/deployments/{p['deployment_id']}"
        deployment=client.get(deployment_path)
        body={k:p[k] for k in ("state","description","environment_url","log_url","auto_inactive") if k in p}
        created,_=client.request("POST",deployment_path+"/statuses",body)
        statuses=client.paginate(deployment_path+"/statuses")
        if not statuses or statuses[0].get("state") != body["state"]:
            raise TaskError("deployment status read-back did not confirm the requested state")
        return _result(op,"ok",{"deployment_id":p["deployment_id"],"deployment_environment":deployment.get("environment"),"created":created,"latest_status":statuses[0],"verified":True})
    if op == "rest.deployments.cleanup":
        deleted=[]
        skipped=[]
        failed=[]
        for item in p["deployments"]:
            deployment_id=item["deployment_id"]
            deployment_path=repo+"/deployments/"+str(deployment_id)
            try:
                deployment=client.get(deployment_path)
                if str(deployment.get("sha","")).lower()!=item["expected_sha"].lower():
                    skipped.append({"deployment_id":deployment_id,"reason":"sha_mismatch"}); continue
                if deployment.get("environment")!=item["expected_environment"]:
                    skipped.append({"deployment_id":deployment_id,"reason":"environment_mismatch"}); continue
                statuses=client.paginate(deployment_path+"/statuses")
                if not statuses:
                    skipped.append({"deployment_id":deployment_id,"reason":"no_status_history"}); continue
                latest_state=statuses[0].get("state")
                if latest_state in {"queued","in_progress"}:
                    skipped.append({"deployment_id":deployment_id,"reason":"active"}); continue
                if latest_state not in {"success","failure","error","inactive"}:
                    skipped.append({"deployment_id":deployment_id,"reason":"unknown_or_nonterminal_state"}); continue
                if latest_state!="inactive":
                    client.request("POST",deployment_path+"/statuses",{"state":"inactive","description":"Retired by authorized Gateway cleanup"})
                    statuses=client.paginate(deployment_path+"/statuses")
                    if not statuses or statuses[0].get("state")!="inactive":
                        failed.append({"deployment_id":deployment_id,"reason":"inactive_status_readback_failed"}); continue
                client.request("DELETE",deployment_path)
                try:
                    client.get(deployment_path)
                except GitHubAPIError as exc:
                    if exc.status==404:
                        deleted.append({"deployment_id":deployment_id,"environment":deployment.get("environment"),"sha":deployment.get("sha"),"previous_state":latest_state,"verified":True})
                        continue
                    raise
                failed.append({"deployment_id":deployment_id,"reason":"deployment_still_exists_after_delete"})
            except GitHubAPIError as exc:
                if exc.status==404:
                    skipped.append({"deployment_id":deployment_id,"reason":"already_absent"})
                else:
                    failed.append({"deployment_id":deployment_id,"reason":"github_api_error","http_status":exc.status})
            except TaskError:
                failed.append({"deployment_id":deployment_id,"reason":"gateway_validation_error"})
        outcome="partial" if skipped or failed else "ok"
        return _result(op,outcome,{"requested":len(p["deployments"]),"deleted":deleted,"skipped":skipped,"failed":failed,"verified":not failed})

    if op == "rest.deployments.delete":
        deployment_path=repo+f"/deployments/{p['deployment_id']}"
        deployment=client.get(deployment_path)
        if str(deployment.get("sha","")).lower() != p["expected_sha"].lower():
            raise TaskError("deployment SHA differs from expected_sha; refusing deletion")
        if deployment.get("environment") != p["expected_environment"]:
            raise TaskError("deployment environment differs from expected_environment; refusing deletion")
        statuses=client.paginate(deployment_path+"/statuses")
        if not statuses or statuses[0].get("state") != "inactive":
            raise TaskError("deployment must have a verified latest inactive status before deletion")
        client.request("DELETE",deployment_path)
        try:
            client.get(deployment_path)
        except GitHubAPIError as exc:
            if exc.status == 404:
                return _result(op,"ok",{"deployment_id":p["deployment_id"],"environment":deployment.get("environment"),"sha":deployment.get("sha"),"deleted":True,"verified":True})
            raise
        raise TaskError("deployment still exists after deletion")

    if op in {"rest.environments.create","rest.environments.update"}:
        name=p["environment_name"]
        path=repo+"/environments/"+urllib.parse.quote(name,safe="")
        body={key:p[key] for key in ("wait_timer","prevent_self_review","reviewers","deployment_branch_policy","can_admins_bypass")}
        desired_policies=p["branch_policies"]
        if op == "rest.environments.create":
            try:
                existing=client.get(path)
            except GitHubAPIError as exc:
                if exc.status != 404:
                    raise
                existing=None
            if existing is not None:
                existing_policies=_environment_branch_policies(client,repo,name,existing)
                if _environment_matches_request(existing,p) and {item["name"] for item in existing_policies} == {item["name"] for item in desired_policies}:
                    return _result(op,"already_exists_type_unverified",{"environment":existing,
                        "branch_policies":existing_policies,"branch_policy_types_read_back":False,
                        "environment_verified":True,"branch_policy_names_verified":True,"branch_policy_types_verified":False,
                        "config_sha256":_environment_config_sha256(existing),"verified":False})
                raise TaskError("Environment already exists with a different configuration; inspect it and use guarded update")
            client.request("PUT",path,body)
        else:
            current=client.get(path)
            if not isinstance(current,dict) or current.get("name")!=name:
                raise TaskError("environment lookup did not return the exact requested name")
            if current.get("updated_at") != p["expected_updated_at"]:
                raise TaskError("environment updated_at changed since inspection; refusing update")
            if _environment_config_sha256(current) != p["expected_config_sha256"]:
                raise TaskError("environment protection configuration changed since inspection; refusing update")
            current_policies=_environment_branch_policies(client,repo,name,current)
            if sorted(item["name"] for item in current_policies) != sorted(p["expected_branch_policies"]):
                raise TaskError("deployment branch policies changed since inspection; refusing update")
            client.request("PUT",path,body)
        # Reconcile even after a potentially ambiguous PUT; never assume a write succeeded.
        environment=client.get(path)
        if not isinstance(environment,dict) or not _environment_matches_request(environment,p):
            raise TaskError("Environment configuration did not match the requested values after write")
        policies,submitted_policy_types=_reconcile_environment_branch_policies(client,repo,name,desired_policies)
        final_environment=client.get(path)
        if not isinstance(final_environment,dict) or not _environment_matches_request(final_environment,p):
            raise TaskError("Environment configuration changed during branch-policy reconciliation")
        return _result(op,"ok",{"environment":final_environment,"branch_policies":policies,
            "branch_policy_types_submitted":submitted_policy_types,"branch_policy_types_read_back":False,
            "environment_verified":True,"branch_policy_names_verified":True,"branch_policy_types_verified":False,
            "config_sha256":_environment_config_sha256(final_environment),"verified":False})

    if op == "rest.environments.list":
        environments=client.paginate(repo+"/environments")
        return _result(op,"ok",[{"name":item.get("name"),"updated_at":item.get("updated_at"),
            "config_sha256":_environment_config_sha256(item),
            "protection_rules_count":len(item.get("protection_rules") or []),
            "has_deployment_branch_policy":bool(item.get("deployment_branch_policy")),
            "can_admins_bypass":item.get("can_admins_bypass")} for item in environments])

    if op == "rest.environments.get":
        path=repo+"/environments/"+urllib.parse.quote(p["environment_name"],safe="")
        environment=client.get(path)
        if not isinstance(environment,dict) or environment.get("name")!=p["environment_name"]:
            raise TaskError("environment lookup did not return the exact requested name")
        policies=_environment_branch_policies(client,repo,p["environment_name"],environment)
        return _result(op,"ok",{"environment":environment,"branch_policies":policies,
            "branch_policy_types_read_back":False,"environment_verified":True,"branch_policy_names_verified":True,
            "branch_policy_types_verified":False,"config_sha256":_environment_config_sha256(environment)})

    if op == "rest.environments.delete":
        name=p["environment_name"]
        path=repo+"/environments/"+urllib.parse.quote(name,safe="")
        try:
            environment=client.get(path)
        except GitHubAPIError as exc:
            if exc.status==404:
                return _result(op,"already_absent",{"environment_name":name,"deleted":False,"verified":True})
            raise
        if not isinstance(environment,dict) or environment.get("name")!=name:
            raise TaskError("environment lookup did not return the exact requested name")
        if environment.get("updated_at")!=p["expected_updated_at"]:
            raise TaskError("environment updated_at changed since inspection; refusing deletion")
        config_digest=_environment_config_sha256(environment)
        if config_digest!=p["expected_config_sha256"]:
            raise TaskError("environment protection configuration changed since inspection; refusing deletion")
        deployments=client.paginate(repo+"/deployments?environment="+urllib.parse.quote(name,safe=""))
        if deployments:
            raise TaskError("environment still has deployment records; retire and delete those records first")
        scanned_sha=_assert_environment_unreferenced(client,repo,target_info.get("default_branch"),name)
        latest_ref=client.get(repo+"/git/ref/heads/"+urllib.parse.quote(target_info.get("default_branch"),safe="/"))
        if ((latest_ref or {}).get("object") or {}).get("sha")!=scanned_sha:
            raise TaskError("default branch changed during Environment deletion preflight; refusing deletion")
        latest_environment=client.get(path)
        if not isinstance(latest_environment,dict) or latest_environment.get("updated_at")!=p["expected_updated_at"] or _environment_config_sha256(latest_environment)!=config_digest:
            raise TaskError("Environment changed during deletion preflight; refusing deletion")
        if client.paginate(repo+"/deployments?environment="+urllib.parse.quote(name,safe="")):
            raise TaskError("Deployment records appeared during Environment deletion preflight; refusing deletion")
        client.request("DELETE",path)
        try:
            client.get(path)
        except GitHubAPIError as exc:
            if exc.status==404:
                return _result(op,"ok",{"environment_name":name,"deleted":True,"verified":True,
                    "deleted_protection_rules_count":len(environment.get("protection_rules") or []),
                    "config_sha256":config_digest})
            raise
        raise TaskError("environment still exists after deletion verification")

    if op == "rest.repository.default_branch.update":
        expected_current = p["expected_current_default_branch"]
        requested_default = p["default_branch"]
        expected_target_sha = p["expected_target_sha"]
        if type(repository_id) is not int or repository_id <= 0:
            raise TaskError("default-branch update requires a stable exact target repository ID")
        current_default = target_info.get("default_branch")
        if not isinstance(current_default, str) or current_default != expected_current:
            return _result(op, "error", {
                "request_id": request.request_id,
                "repository_id": repository_id,
                "expected_current_default_branch": expected_current,
                "actual_current_default_branch": current_default,
                "errors": [{
                    "code": "STALE_DEFAULT_BRANCH",
                    "message": "Repository default branch changed after preflight; inspect current metadata and submit a new request.",
                }],
            })
        target_ref_path = repo + "/git/ref/heads/" + urllib.parse.quote(requested_default, safe="/")
        expected_ref_name = "refs/heads/" + requested_default

        def read_target_branch_sha() -> str:
            ref_record = client.get(target_ref_path)
            ref_object = ref_record.get("object") if isinstance(ref_record, dict) else None
            ref_name = ref_record.get("ref") if isinstance(ref_record, dict) else None
            branch_sha = ref_object.get("sha") if isinstance(ref_object, dict) else None
            if ref_name != expected_ref_name:
                raise TaskError("requested default branch lookup returned a different ref")
            if not isinstance(branch_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", branch_sha):
                raise TaskError("requested default branch does not resolve to a full commit SHA")
            return branch_sha

        observed_target_sha = read_target_branch_sha()
        if observed_target_sha != expected_target_sha:
            return _result(op, "error", {
                "request_id": request.request_id,
                "repository_id": repository_id,
                "expected_current_default_branch": expected_current,
                "default_branch": requested_default,
                "expected_target_sha": expected_target_sha,
                "actual_target_sha": observed_target_sha,
                "errors": [{
                    "code": "STALE_TARGET_SHA",
                    "message": "Requested branch SHA changed after preflight; inspect the branch and submit a new request.",
                }],
            })

        # Re-read both preconditions immediately before the single-field PATCH.
        latest_repository = client.get(repo)
        if (
            not isinstance(latest_repository, dict)
            or latest_repository.get("id") != repository_id
            or str(latest_repository.get("full_name", "")).casefold() != request.repository.casefold()
            or latest_repository.get("default_branch") != expected_current
        ):
            actual_default = latest_repository.get("default_branch") if isinstance(latest_repository, dict) else None
            return _result(op, "error", {
                "request_id": request.request_id,
                "repository_id": repository_id,
                "expected_current_default_branch": expected_current,
                "actual_current_default_branch": actual_default,
                "errors": [{
                    "code": "STALE_DEFAULT_BRANCH",
                    "message": "Repository identity or default branch changed during preflight; no mutation was attempted.",
                }],
            })
        latest_target_sha = read_target_branch_sha()
        if latest_target_sha != expected_target_sha:
            return _result(op, "error", {
                "request_id": request.request_id,
                "repository_id": repository_id,
                "default_branch": requested_default,
                "expected_target_sha": expected_target_sha,
                "actual_target_sha": latest_target_sha,
                "errors": [{
                    "code": "STALE_TARGET_SHA",
                    "message": "Requested branch changed during preflight; no mutation was attempted.",
                }],
            })

        changed = expected_current != requested_default
        if changed:
            client.request("PATCH", repo, {"default_branch": requested_default}, retryable=False)

        readback_repository = client.get(repo)
        readback_target_sha = read_target_branch_sha()
        if (
            not isinstance(readback_repository, dict)
            or readback_repository.get("id") != repository_id
            or str(readback_repository.get("full_name", "")).casefold() != request.repository.casefold()
            or readback_repository.get("default_branch") != requested_default
            or readback_target_sha != expected_target_sha
        ):
            raise TaskError("default-branch update did not match the requested repository, branch, or target SHA after read-back")
        return _result(op, "ok", {
            "request_id": request.request_id,
            "repository_id": repository_id,
            "previous_default_branch": expected_current,
            "default_branch": requested_default,
            "verified_target_sha": expected_target_sha,
            "readback_default_branch": readback_repository["default_branch"],
            "readback_target_sha": readback_target_sha,
            "changed": changed,
            "verified": True,
        })

    if op == "rest.rate_limit.get":
        raw_snapshot = client.get("/rate_limit")
        if not isinstance(raw_snapshot, dict) or not isinstance(raw_snapshot.get("resources"), dict):
            raise TaskError(
                "GitHub rate-limit response did not contain a resources object",
                stage="api_execution", field="response.resources", code="INVALID_RATE_LIMIT_RESPONSE",
            )

        allowed_resources = {
            "core", "search", "graphql", "integration_manifest", "code_search",
            "source_import", "code_scanning_upload", "actions_runner_registration",
            "scim", "dependency_snapshots", "audit_log", "audit_log_streaming",
            "dependency_sbom", "secret_scanning", "code_scanning_autofix",
        }

        def sanitize_bucket(name: str, bucket: Any) -> dict[str, int]:
            if not isinstance(bucket, dict):
                raise TaskError(
                    f"GitHub rate-limit bucket {name} is malformed",
                    stage="api_execution", field=f"response.resources.{name}", code="INVALID_RATE_LIMIT_BUCKET",
                )
            normalized: dict[str, int] = {}
            for field in ("limit", "remaining", "reset"):
                value = bucket.get(field)
                if type(value) is not int or value < 0:
                    raise TaskError(
                        f"GitHub rate-limit bucket {name} has an invalid {field} value",
                        stage="api_execution", field=f"response.resources.{name}.{field}", code="INVALID_RATE_LIMIT_BUCKET",
                    )
                normalized[field] = value
            if "used" in bucket:
                used = bucket["used"]
                if type(used) is not int or used < 0:
                    raise TaskError(
                        f"GitHub rate-limit bucket {name} has an invalid used value",
                        stage="api_execution", field=f"response.resources.{name}.used", code="INVALID_RATE_LIMIT_BUCKET",
                    )
                normalized["used"] = used
            return normalized

        resources: dict[str, dict[str, int]] = {}
        for name in sorted(allowed_resources):
            if name in raw_snapshot["resources"]:
                resources[name] = sanitize_bucket(name, raw_snapshot["resources"][name])
        if "core" not in resources and isinstance(raw_snapshot.get("rate"), dict):
            resources["core"] = sanitize_bucket("core", raw_snapshot["rate"])

        required_resources = ("core", "search", "graphql")
        missing_resources = [name for name in required_resources if name not in resources]
        if missing_resources:
            raise TaskError(
                "GitHub rate-limit snapshot is missing required resource buckets: " + ", ".join(missing_resources),
                stage="api_execution", field="response.resources", code="RATE_LIMIT_SNAPSHOT_INCOMPLETE",
            )
        return _result(op, "ok", {
            "snapshot_source": "GET /rate_limit",
            "resources": resources,
            "required_resources_present": list(required_resources),
        })

    if op == "rest.repository.metadata.get":
        # The target identity preflight already fetched this exact metadata snapshot.
        return _result(op,"ok",target_info)
    if op == "rest.repository.metadata.update":
        if not set(p).intersection({"description","topics","is_template","homepage"}):
            raise TaskError("metadata update must include description, homepage, topics, and/or is_template")
        if "description" in p and (p["description"] is not None and (not isinstance(p["description"],str) or len(p["description"])>350)):
            raise TaskError("description must be null or at most 350 characters")
        if "topics" in p and (not isinstance(p["topics"],list) or len(p["topics"])>20 or len(set(p["topics"]))!=len(p["topics"]) or any(not isinstance(x,str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?",x) for x in p["topics"])):
            raise TaskError("topics must be up to 20 unique lowercase kebab-case strings")
        if "is_template" in p and type(p["is_template"]) is not bool:
            raise TaskError("is_template must be a boolean")
        if "homepage" in p:
            homepage = p["homepage"]
            if homepage is not None:
                if not isinstance(homepage, str) or len(homepage) > 255:
                    raise TaskError("homepage must be null or an HTTP(S) URL no longer than 255 characters")
                try:
                    parsed_homepage = urllib.parse.urlsplit(homepage)
                    parsed_homepage.port
                except ValueError as exc:
                    raise TaskError("homepage must be a valid absolute HTTP(S) URL") from exc
                if (parsed_homepage.scheme not in {"http", "https"} or not parsed_homepage.hostname
                        or parsed_homepage.username is not None or parsed_homepage.password is not None
                        or any(ch.isspace() for ch in homepage)):
                    raise TaskError("homepage must be a valid absolute HTTP(S) URL")
        metadata_patch = {key:p[key] for key in ("description","homepage","is_template") if key in p}
        if metadata_patch:
            client.request("PATCH",repo,metadata_patch)
        if "topics" in p:
            client.request("PUT",repo+"/topics",{"names":p["topics"]})
        repository_readback = client.get(repo)
        topics_readback = client.get(repo+"/topics").get("names",[])
        if "description" in p and repository_readback.get("description") != p["description"]:
            raise TaskError("repository description did not match the requested value after update")
        if "homepage" in p and repository_readback.get("homepage") != p["homepage"]:
            raise TaskError("repository homepage did not match the requested value after update")
        if "is_template" in p and repository_readback.get("is_template") is not p["is_template"]:
            raise TaskError("repository template flag did not match the requested value after update")
        if "topics" in p and sorted(topics_readback) != sorted(p["topics"]):
            raise TaskError("repository Topics did not match the requested list after update")
        return _result(op,"ok",{"repository":repository_readback,"topics":topics_readback,
            "verified_fields":[key for key in ("description","homepage","topics","is_template") if key in p]})

    if op == "rest.pull_requests.auto_merge.enable":
        pull_number = p["pull_number"]
        expected_head_sha = p["expected_head_sha"]
        merge_method = p["merge_method"]
        method_enum = {"merge": "MERGE", "squash": "SQUASH", "rebase": "REBASE"}[merge_method]
        repository_setting = {
            "merge": "allow_merge_commit",
            "squash": "allow_squash_merge",
            "rebase": "allow_rebase_merge",
        }[merge_method]
        common_data = {
            "pull_number": pull_number,
            "expected_head_sha": expected_head_sha,
            "merge_method": merge_method,
        }

        def fail(
            code: str,
            message: str,
            details: dict[str, Any] | None = None,
            extra_data: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            error: dict[str, Any] = {"code": code, "message": message}
            if details:
                error["details"] = details
            return _result(op, "error", {
                **common_data,
                **(extra_data or {}),
                "errors": [error],
            })

        pull_path = repo + f"/pulls/{pull_number}"
        pull = client.get(pull_path)
        if not isinstance(pull, dict) or pull.get("number") != pull_number:
            return fail("PULL_REQUEST_NOT_FOUND", "The exact target pull request could not be verified.")
        head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
        base = pull.get("base") if isinstance(pull.get("base"), dict) else {}
        head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
        base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
        if (str(head_repo.get("full_name", "")).casefold() != request.repository.casefold()
                or str(base_repo.get("full_name", "")).casefold() != request.repository.casefold()):
            return fail("WRONG_REPOSITORY", "The pull request head and base must both belong to the exact target repository.")
        if pull.get("state") != "open" or pull.get("merged") is not False:
            return fail("PULL_REQUEST_NOT_OPEN", "The exact pull request must be open and unmerged.")
        if pull.get("draft") is not False:
            return fail("PULL_REQUEST_IS_DRAFT", "Auto-merge cannot be enabled for a draft pull request.")
        if head.get("sha") != expected_head_sha:
            return fail("STALE_HEAD", "The pull request head SHA no longer matches expected_head_sha.")
        if pull.get("mergeable") is not True:
            return fail("PULL_REQUEST_NOT_MERGEABLE",
                        "GitHub must confirm the exact pull request head is mergeable without conflicts.")
        mergeable_state = pull.get("mergeable_state")
        if mergeable_state == "clean":
            return fail("AUTO_MERGE_NOT_APPLICABLE",
                        "The pull request is already immediately mergeable. GitHub only permits Auto-merge while required reviews or status checks remain unmet.")
        if mergeable_state != "blocked":
            return fail("PULL_REQUEST_NOT_MERGEABLE",
                        "Auto-merge requires mergeable_state=blocked while normal GitHub requirements remain outstanding; unstable, dirty, behind, unknown, and unsupported states are rejected before mutation.")
        pull_node_id = pull.get("node_id")
        if not isinstance(pull_node_id, str) or not pull_node_id:
            return fail("PULL_REQUEST_NODE_ID_MISSING", "GitHub did not return a node ID for the exact target pull request.")

        repository_node_id = target_info.get("node_id")
        if not isinstance(repository_node_id, str) or not repository_node_id:
            return fail("REPOSITORY_NODE_ID_MISSING", "GitHub did not return a node ID for the exact target repository.")
        repository_settings_query = """query GatewayRepositoryAutoMergeSettings($repositoryId: ID!) {
          node(id: $repositoryId) {
            ... on Repository {
              id
              nameWithOwner
              autoMergeAllowed
              mergeCommitAllowed
              squashMergeAllowed
              rebaseMergeAllowed
            }
          }
        }"""
        try:
            settings_response, _ = client.request("POST", "/graphql", {
                "query": repository_settings_query,
                "variables": {"repositoryId": repository_node_id},
            })
        except GitHubAPIError as exc:
            code = "FORBIDDEN" if exc.status in {401, 403} else "REPOSITORY_SETTINGS_READ_FAILED"
            return fail(code, "GitHub denied or could not complete the exact target repository settings read.")
        if not isinstance(settings_response, dict):
            return fail("REPOSITORY_SETTINGS_READ_INVALID", "GitHub returned an invalid target repository settings response.")
        settings_errors = _sanitize_graphql_errors(settings_response.get("errors"))
        settings_node = (settings_response.get("data") or {}).get("node") if isinstance(settings_response.get("data"), dict) else None
        if (settings_errors or not isinstance(settings_node, dict)
                or settings_node.get("id") != repository_node_id
                or str(settings_node.get("nameWithOwner", "")).casefold() != request.repository.casefold()):
            return fail("REPOSITORY_SETTINGS_READ_INVALID", "The exact target repository settings could not be independently verified.")
        if settings_node.get("autoMergeAllowed") is not True:
            return fail("REPOSITORY_AUTO_MERGE_DISABLED",
                        "Repository-level Auto-merge must already be enabled; Gateway will not change repository settings.")
        merge_setting_field = {
            "merge": "mergeCommitAllowed",
            "squash": "squashMergeAllowed",
            "rebase": "rebaseMergeAllowed",
        }[merge_method]
        if settings_node.get(merge_setting_field) is not True:
            return fail("MERGE_METHOD_DISABLED",
                        "The requested merge method is not enabled in the target repository settings.")

        read_query = """query GatewayPullRequestAutoMergeState($pullRequestId: ID!) {
          node(id: $pullRequestId) {
            ... on PullRequest {
              id
              state
              isDraft
              headRefOid
              autoMergeRequest { mergeMethod }
            }
          }
        }"""
        try:
            before_response, _ = client.request("POST", "/graphql", {
                "query": read_query,
                "variables": {"pullRequestId": pull_node_id},
            })
        except GitHubAPIError as exc:
            code = "FORBIDDEN" if exc.status in {401, 403} else "GRAPHQL_READ_FAILED"
            return fail(code, "GitHub denied or could not complete the exact pull request Auto-merge preflight read.")
        if not isinstance(before_response, dict):
            return fail("GRAPHQL_READ_INVALID", "GitHub returned an invalid pull request Auto-merge preflight response.")
        before_errors = _sanitize_graphql_errors(before_response.get("errors"))
        before_node = (before_response.get("data") or {}).get("node") if isinstance(before_response.get("data"), dict) else None
        if before_errors or not isinstance(before_node, dict) or before_node.get("id") != pull_node_id:
            return fail("GRAPHQL_READ_INVALID", "The exact pull request Auto-merge preflight could not be independently verified.")
        if (before_node.get("state") != "OPEN" or before_node.get("isDraft") is not False
                or before_node.get("headRefOid") != expected_head_sha):
            return fail("STALE_HEAD", "The pull request state or head changed during Auto-merge preflight.")
        existing_auto_merge = before_node.get("autoMergeRequest")
        if existing_auto_merge is not None:
            existing_method = existing_auto_merge.get("mergeMethod") if isinstance(existing_auto_merge, dict) else None
            if existing_method == method_enum:
                return _result(op, "ok", {
                    **common_data,
                    "already_enabled": True,
                    "verified": True,
                    "pull_request_node_id": pull_node_id,
                })
            return fail("AUTO_MERGE_METHOD_CONFLICT",
                        "Auto-merge is already enabled with a different merge method; Gateway will not replace it.")

        mutation = """mutation GatewayEnablePullRequestAutoMerge(
          $pullRequestId: ID!,
          $mergeMethod: PullRequestMergeMethod!,
          $expectedHeadOid: GitObjectID!,
          $clientMutationId: String!
        ) {
          enablePullRequestAutoMerge(input: {
            pullRequestId: $pullRequestId,
            mergeMethod: $mergeMethod,
            expectedHeadOid: $expectedHeadOid,
            clientMutationId: $clientMutationId
          }) {
            pullRequest {
              id
              autoMergeRequest { mergeMethod }
            }
          }
        }"""
        try:
            mutation_response, _ = client.request("POST", "/graphql", {
                "query": mutation,
                "variables": {
                    "pullRequestId": pull_node_id,
                    "mergeMethod": method_enum,
                    "expectedHeadOid": expected_head_sha,
                    "clientMutationId": request.request_id,
                },
            })
        except GitHubAPIError as exc:
            code = "FORBIDDEN" if exc.status in {401, 403} else "GRAPHQL_MUTATION_FAILED"
            return fail(code, "GitHub rejected or could not confirm the guarded Auto-merge mutation.")
        if not isinstance(mutation_response, dict):
            return fail("GRAPHQL_MUTATION_INVALID", "GitHub returned an invalid Auto-merge mutation response.")
        mutation_errors = _sanitize_graphql_errors(mutation_response.get("errors"))
        mutation_data = mutation_response.get("data")
        mutation_payload = mutation_data.get("enablePullRequestAutoMerge") if isinstance(mutation_data, dict) else None
        mutation_pr = mutation_payload.get("pullRequest") if isinstance(mutation_payload, dict) else None
        if mutation_errors:
            # GraphQL can return HTTP 200 for a rejected mutation. A transport
            # success is not a state change: read the exact PR back through REST
            # before deciding whether this is a known no-write rejection or an
            # ambiguous outcome requiring manual reconciliation.
            try:
                rejected_readback = client.get(pull_path)
            except GitHubAPIError:
                rejected_readback = None
            if isinstance(rejected_readback, dict):
                rejected_head = rejected_readback.get("head") if isinstance(rejected_readback.get("head"), dict) else {}
                rejected_base = rejected_readback.get("base") if isinstance(rejected_readback.get("base"), dict) else {}
                rejected_head_repo = rejected_head.get("repo") if isinstance(rejected_head.get("repo"), dict) else {}
                rejected_base_repo = rejected_base.get("repo") if isinstance(rejected_base.get("repo"), dict) else {}
                exact_open_head = (
                    rejected_readback.get("number") == pull_number
                    and rejected_readback.get("state") == "open"
                    and rejected_readback.get("merged") is False
                    and rejected_readback.get("draft") is False
                    and rejected_head.get("sha") == expected_head_sha
                    and str(rejected_head_repo.get("full_name", "")).casefold() == request.repository.casefold()
                    and str(rejected_base_repo.get("full_name", "")).casefold() == request.repository.casefold()
                )
                observed_auto_merge = rejected_readback.get("auto_merge")
                if exact_open_head and isinstance(observed_auto_merge, dict):
                    if observed_auto_merge.get("merge_method") == merge_method:
                        return _result(op, "ok", {
                            **common_data,
                            "already_enabled": False,
                            "verified": True,
                            "readback_source": "rest_after_graphql_mutation_error",
                            "pull_request_node_id": pull_node_id,
                        })
                if exact_open_head and observed_auto_merge is None:
                    return fail(
                        "GRAPHQL_MUTATION_REJECTED",
                        "GitHub rejected the guarded Auto-merge mutation; independent REST read-back confirms no Auto-merge state change.",
                        {"graphql_errors": mutation_errors},
                        {
                            "verified_no_change": True,
                            "readback": {
                                "repository": request.repository,
                                "pull_number": pull_number,
                                "state": "open",
                                "merged": False,
                                "draft": False,
                                "head_sha": expected_head_sha,
                                "auto_merge": None,
                            },
                        },
                    )
            return fail(
                "GRAPHQL_MUTATION_REJECTED",
                "GitHub rejected or could not confirm the guarded Auto-merge mutation; independent read-back did not prove a no-change outcome.",
                {"graphql_errors": mutation_errors},
            )
        if not isinstance(mutation_pr, dict) or mutation_pr.get("id") != pull_node_id:
            return fail("GRAPHQL_MUTATION_REJECTED", "GitHub did not return the exact target pull request from the Auto-merge mutation.")

        try:
            after_response, _ = client.request("POST", "/graphql", {
                "query": read_query,
                "variables": {"pullRequestId": pull_node_id},
            })
        except GitHubAPIError:
            return fail("READBACK_FAILED", "Auto-merge mutation was accepted but independent read-back failed.")
        if not isinstance(after_response, dict):
            return fail("READBACK_FAILED", "Auto-merge mutation was accepted but independent read-back was invalid.")
        after_errors = _sanitize_graphql_errors(after_response.get("errors"))
        after_node = (after_response.get("data") or {}).get("node") if isinstance(after_response.get("data"), dict) else None
        observed_auto_merge = after_node.get("autoMergeRequest") if isinstance(after_node, dict) else None
        observed_method = observed_auto_merge.get("mergeMethod") if isinstance(observed_auto_merge, dict) else None
        if (after_errors or not isinstance(after_node, dict) or after_node.get("id") != pull_node_id
                or after_node.get("state") != "OPEN" or after_node.get("isDraft") is not False
                or after_node.get("headRefOid") != expected_head_sha or observed_method != method_enum):
            return fail("READBACK_MISMATCH", "Independent read-back did not confirm the exact open PR, head SHA, and requested Auto-merge method.")
        return _result(op, "ok", {
            **common_data,
            "already_enabled": False,
            "verified": True,
            "pull_request_node_id": pull_node_id,
        })

    if op == "rest.repository.auto_merge.update":
        desired = {"allow_auto_merge": p["allow_auto_merge"]}
        if type(desired["allow_auto_merge"]) is not bool:
            raise TaskError("allow_auto_merge must be a boolean")
        if "delete_branch_on_merge" in p:
            if type(p["delete_branch_on_merge"]) is not bool:
                raise TaskError("delete_branch_on_merge must be a boolean")
            desired["delete_branch_on_merge"] = p["delete_branch_on_merge"]

        before = client.get(repo)
        if not isinstance(before, dict) or before.get("full_name", "").casefold() != request.repository.casefold():
            raise TaskError("repository merge-settings preflight did not return the exact target repository")
        current = {}
        for key in desired:
            value = before.get(key)
            if type(value) is not bool:
                raise TaskError(f"repository {key} setting is missing or not boolean")
            current[key] = value

        payload = {key: value for key, value in desired.items() if current[key] is not value}
        if payload:
            client.request("PATCH", repo, payload)

        readback = None
        for attempt in range(4):
            observed = client.get(repo)
            if not isinstance(observed, dict) or observed.get("full_name", "").casefold() != request.repository.casefold():
                raise TaskError("repository merge-settings read-back did not return the exact target repository")
            if all(type(observed.get(key)) is bool and observed[key] is value for key, value in desired.items()):
                readback = observed
                break
            if attempt < 3:
                time.sleep(0.25)
        if readback is None:
            raise TaskError("repository merge settings did not match the requested values after bounded read-back")

        result = {
            "allow_auto_merge": desired["allow_auto_merge"],
            "previous_allow_auto_merge": current["allow_auto_merge"],
            "changed": bool(payload),
            "verified": True,
        }
        if "delete_branch_on_merge" in desired:
            result.update({
                "delete_branch_on_merge": desired["delete_branch_on_merge"],
                "previous_delete_branch_on_merge": current["delete_branch_on_merge"],
                "changed_fields": sorted(payload),
            })
        return _result(op, "ok", result)

    if op == "rest.repository.merge_settings.update":
        allowed = ("allow_merge_commit", "allow_rebase_merge", "allow_squash_merge", "delete_branch_on_merge")
        desired = {key: p[key] for key in allowed if key in p}
        if not desired:
            raise TaskError("merge settings update requires at least one allowlisted setting")
        if any(type(value) is not bool for value in desired.values()):
            raise TaskError("repository merge settings must be strict booleans")

        before = client.get(repo)
        if not isinstance(before, dict) or before.get("full_name", "").casefold() != request.repository.casefold():
            raise TaskError("repository merge-settings preflight did not return the exact target repository")
        previous = {}
        for key in desired:
            value = before.get(key)
            if type(value) is not bool:
                raise TaskError(f"repository {key} setting is missing or not boolean")
            previous[key] = value

        payload = {key: value for key, value in desired.items() if previous[key] is not value}
        if payload:
            client.request("PATCH", repo, payload)

        readback = None
        for attempt in range(4):
            observed = client.get(repo)
            if not isinstance(observed, dict) or observed.get("full_name", "").casefold() != request.repository.casefold():
                raise TaskError("repository merge-settings read-back did not return the exact target repository")
            if all(type(observed.get(key)) is bool and observed[key] is value for key, value in desired.items()):
                readback = observed
                break
            if attempt < 3:
                time.sleep(0.25)
        if readback is None:
            raise TaskError("repository merge settings did not match the requested values after bounded read-back")

        return _result(op, "ok", {
            "previous_values": previous,
            "requested_values": desired,
            "changed_fields": sorted(payload),
            "verified": True,
        })

    if op.startswith("rest.rulesets.") or op == "rest.branch_protection.get":
        if op.endswith(".list"):
            return _result(op,"ok",client.paginate(repo+"/rulesets?includes_parents=true"))
        if op == "rest.branch_protection.get":
            return _result(op,"ok",client.get(repo+"/branches/"+_segment(p["branch"],"branch")+"/protection"))
        if op.endswith(".get"):
            return _result(op,"ok",client.get(repo+"/rulesets/"+str(p["ruleset_id"])))
        if op.endswith(".delete"):
            ruleset_id=p["ruleset_id"]
            ruleset_path=repo+"/rulesets/"+str(ruleset_id)
            before=client.get(ruleset_path)
            client.request("DELETE",ruleset_path)
            try:
                client.get(ruleset_path)
            except GitHubAPIError as exc:
                if exc.status == 404:
                    return _result(op,"ok",{"ruleset_id":ruleset_id,"deleted":True,"previous":before})
                raise
            raise TaskError("ruleset still exists after deletion")
        ruleset=p["ruleset"]
        _require_object(ruleset,"ruleset")
        allowed_ruleset={"name","target","enforcement","conditions","rules","bypass_actors"}
        required_ruleset={"name","target","enforcement","conditions","rules"}
        if set(ruleset)-allowed_ruleset or required_ruleset-set(ruleset):
            raise TaskError("ruleset payload has unsupported or missing fields")
        if op.endswith(".create"):
            result,_=client.request("POST",repo+"/rulesets",ruleset)
            return _result(op,"ok",client.get(repo+"/rulesets/"+str(result["id"])))
        ruleset_id=p["ruleset_id"]
        ruleset_path=repo+"/rulesets/"+str(ruleset_id)
        client.get(ruleset_path)
        client.request("PUT",ruleset_path,ruleset)
        return _result(op,"ok",client.get(ruleset_path))

    if op == "rest.pull_request.review_comment.create":
        pr_number=p["pull_number"]
        pr=client.get(repo+f"/pulls/{pr_number}")
        if pr.get("head",{}).get("sha") != p["commit_id"]:
            raise TaskError("review comment commit_id is not the current PR head SHA")
        files=client.paginate(repo+f"/pulls/{pr_number}/files")
        file=next((x for x in files if x.get("filename")==p["path"]),None)
        if file is None or not file.get("patch"):
            raise TaskError("review path is not a changed text file with an available patch")
        if type(p["line"]) is not int or p["line"]<=0 or p["side"] not in {"LEFT","RIGHT"}:
            raise TaskError("invalid review line or side")
        patch_lines=file["patch"].splitlines()
        old_line=new_line=None
        valid=False
        for line in patch_lines:
            if line.startswith("@@"):
                m=re.search(r"-(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))?",line)
                if m: old_line=int(m.group(1)); new_line=int(m.group(3))
                continue
            if old_line is None or new_line is None: continue
            if line.startswith("+") and not line.startswith("+++"):
                if p["side"]=="RIGHT" and new_line==p["line"]: valid=True
                new_line+=1
            elif line.startswith("-") and not line.startswith("---"):
                if p["side"]=="LEFT" and old_line==p["line"]: valid=True
                old_line+=1
            else:
                if p["side"]=="RIGHT" and new_line==p["line"]: valid=True
                if p["side"]=="LEFT" and old_line==p["line"]: valid=True
                old_line+=1; new_line+=1
        if not valid: raise TaskError("review line is not present in the current diff")
        marker=f"\n\n<!-- gateway-request-id:{request.request_id} -->"
        body=p["body"]+marker
        payload={"commit_id":p["commit_id"],"path":p["path"],"line":p["line"],"side":p["side"],"body":body}
        for key in ("start_line","start_side"):
            if key in p: payload[key]=p[key]
        existing=client.paginate(repo+f"/pulls/{pr_number}/comments")
        matches=[item for item in existing if f"gateway-request-id:{request.request_id}" in str(item.get("body",""))]
        if len(matches)>1:
            raise TaskError("multiple review comments share the same Gateway request marker; refusing to infer which write is authoritative")
        if matches:
            observed=matches[0]
            if (observed.get("commit_id") != p["commit_id"] or observed.get("path") != p["path"]
                    or observed.get("line") != p["line"] or observed.get("side") != p["side"]
                    or observed.get("body") != body):
                raise TaskError("existing review comment marker does not match the exact requested payload")
            return _result(op,"ok",{"id":observed.get("id"),"request_id":request.request_id,
                "already_applied":True,"verified":True})
        result,_=client.request("POST",repo+f"/pulls/{pr_number}/comments",payload)
        if not isinstance(result,dict) or type(result.get("id")) is not int or result["id"]<=0:
            raise TaskError("review comment creation response did not contain a valid comment ID")
        for _ in range(5):
            comments=client.paginate(repo+f"/pulls/{pr_number}/comments")
            matches=[item for item in comments if f"gateway-request-id:{request.request_id}" in str(item.get("body",""))]
            if len(matches)>1:
                raise TaskError("multiple review comments share the same Gateway request marker after creation")
            if matches:
                observed=matches[0]
                if (observed.get("id") != result["id"] or observed.get("commit_id") != p["commit_id"]
                        or observed.get("path") != p["path"] or observed.get("line") != p["line"]
                        or observed.get("side") != p["side"] or observed.get("body") != body
                        or any(observed.get(key) != p[key] for key in ("start_line", "start_side") if key in p)):
                    raise TaskError("created review comment failed exact read-after-write verification")
                return _result(op,"ok",{**observed,"verified":True})
            time.sleep(2)
        raise TaskError("review comment was accepted but exact read-after-write verification did not complete")

    if op.startswith("rest.milestones."):
        if op.endswith(".list"):
            return _result(op,"ok",client.paginate(repo+"/milestones?state=all"))
        if op.endswith(".create"):
            payload={k:p[k] for k in ("title","description","due_on","state") if k in p}
            result,_=client.request("POST",repo+"/milestones",payload)
            return _result(op,"ok",client.get(repo+"/milestones/"+str(result["number"])))
        number=p["milestone_number"]
        path=repo+"/milestones/"+str(number)
        if op.endswith(".delete"):
            milestone=client.get(path)
            if int(milestone.get("open_issues",0))>0:
                raise TaskError("cannot delete a milestone while open issues remain assigned")
            client.request("DELETE",path)
            try:
                client.get(path)
            except GitHubAPIError as exc:
                if exc.status==404:
                    return _result(op,"ok",{"milestone_number":number,"deleted":True,"verified":True})
                raise
            raise TaskError("milestone still exists after deletion")
        payload={k:p[k] for k in ("title","description","due_on","state") if k in p}
        if not payload:
            raise TaskError("milestone update must include at least one field to change")
        if "title" in payload and (not isinstance(payload["title"],str) or not payload["title"].strip() or len(payload["title"])>100):
            raise TaskError("milestone title must be a non-empty string of at most 100 characters")
        if "description" in payload and (not isinstance(payload["description"],str) or len(payload["description"])>500):
            raise TaskError("milestone description must be a string of at most 500 characters")
        if "state" in payload and payload["state"] not in {"open","closed"}:
            raise TaskError("milestone state must be open or closed")
        result,_=client.request("PATCH",path,payload)
        readback=client.get(path)
        if any(readback.get(key)!=value for key,value in payload.items()):
            raise TaskError("milestone update read-back does not match the requested fields")
        return _result(op,"ok",readback)

    if op == "graphql.request":
        if request.spec.graphql_mutation:
            repository_node_id = target_info.get("node_id")
            if not isinstance(repository_node_id, str) or not repository_node_id:
                raise TaskError("target repository node ID is unavailable; refusing GraphQL mutation")
            if p["variables"].get("repositoryId") != repository_node_id:
                raise TaskError("GraphQL mutation repositoryId does not match the exact target repository")
        pagination = p.get("pagination")
        variables = dict(p["variables"])
        max_pages = pagination["max_pages"] if pagination else 1
        pages = []
        seen_cursors = set()
        if pagination and isinstance(variables.get(pagination["after_variable"]), str):
            seen_cursors.add(variables[pagination["after_variable"]])
        for page_number in range(max_pages):
            try:
                response, response_headers = client.request(
                    "POST", "/graphql", {"query": p["query"], "variables": variables}
                )
            except GitHubAPIError as exc:
                if exc.status in {403, 429}:
                    code = "RATE_LIMITED" if exc.rate_limited else "FORBIDDEN"
                    message = ("GitHub rate limit reached; GraphQL POST was not retried"
                               if exc.rate_limited else
                               "GitHub denied this GraphQL operation; verify the root permission and App installation grant")
                    return _result(op, "error", {
                        "data": None,
                        "errors": [{"message": message, "code": code}],
                        "rate_limit": {
                            key: value for key, value in {
                                "retry_after": exc.retry_after,
                                "remaining": exc.rate_limit_remaining,
                                "reset": exc.rate_limit_reset,
                            }.items() if value is not None
                        },
                    })
                raise
            if not isinstance(response, dict):
                raise TaskError("GraphQL response has an unexpected shape")
            safe_errors = _sanitize_graphql_errors(response.get("errors"))
            data = response.get("data")
            rate_limit = _graphql_rate_limit(response_headers)
            if not pagination:
                status = "partial" if safe_errors and data is not None else "error" if safe_errors else "ok"
                return _result(op, status, {"data": data, "errors": safe_errors},
                               **({"rate_limit": rate_limit} if rate_limit else {}))
            if data is None:
                return _result(op, "error", {
                    "pages": [{"data": None, "errors": safe_errors, "rate_limit": rate_limit}],
                    "pagination": {"complete": False, "page_count": page_number + 1, "next_cursor": None},
                })
            page_state = _graphql_connection(data, pagination["connection_path"])
            pages.append({"data": data, "errors": safe_errors, "rate_limit": rate_limit})
            if len(_json_bytes(pages)) > MAX_GRAPHQL_RESULT_BYTES:
                return _result(op, "partial", {
                    "pages": pages,
                    "pagination": {"complete": False, "page_count": len(pages), "next_cursor": page_state["cursor"]},
                }, warning="GraphQL pagination stopped at the 4 MB accumulated-result limit.")
            if safe_errors:
                return _result(op, "partial", {
                    "pages": pages,
                    "pagination": {"complete": False, "page_count": len(pages),
                                   "next_cursor": page_state["cursor"] if page_state["has_next"] else None},
                })
            if not page_state["has_next"]:
                return _result(op, "ok", {
                    "pages": pages,
                    "pagination": {"complete": True, "page_count": len(pages), "next_cursor": None},
                })
            cursor = page_state["cursor"]
            if not isinstance(cursor, str) or not cursor:
                raise TaskError("GraphQL connection hasNextPage is true but endCursor is missing")
            if cursor in seen_cursors:
                raise TaskError("GraphQL pagination returned a repeated cursor; refusing an infinite loop")
            seen_cursors.add(cursor)
            variables[pagination["after_variable"]] = cursor
        next_cursor = page_state["cursor"]
        return _result(op, "partial", {
            "pages": pages,
            "pagination": {"complete": False, "page_count": len(pages), "next_cursor": next_cursor},
        }, warning="GraphQL pagination reached max_pages; continue with next_cursor to retrieve remaining pages.")

    if op.startswith("graphql.projects."):
        org=p["organization"]
        target_owner=request.repository.split("/",1)[0]
        if target_owner.casefold() != org.casefold():
            raise TaskError("GH-018 target repository must be owned by the requested Organization")
        org_info=client.get("/orgs/"+_segment(org,"organization"))
        if not isinstance(org_info,dict): raise TaskError("organization could not be verified")
        if op == "graphql.projects.list":
            query="query($login:String!,$first:Int!,$after:String){organization(login:$login){projectsV2(first:$first,after:$after){nodes{id number title shortDescription url closed}pageInfo{hasNextPage endCursor}}}}"
            result=_graphql(client,query,{"login":org,"first":min(int(p.get("first",50)),100),"after":p.get("after")})
            return _result(op,"ok",result)
        if op == "graphql.projects.fields":
            query="query($login:String!,$number:Int!){organization(login:$login){projectV2(number:$number){id number title fields(first:100){nodes{... on ProjectV2FieldCommon{id name dataType} ... on ProjectV2SingleSelectField{id name options{id name}} ... on ProjectV2IterationField{id name configuration{iterations{id title startDate duration}}}}}}}}"
            return _result(op,"ok",_graphql(client,query,{"login":org,"number":int(p["project_number"])}))
        if op == "graphql.projects.add_item":
            _require_target_repository_content(client, p["content_node_id"], request.repository)
            lookup="query($login:String!,$number:Int!){organization(login:$login){projectV2(number:$number){id}}}"
            project_data=_graphql(client,lookup,{"login":org,"number":int(p["project_number"])})
            project=project_data["data"]["organization"].get("projectV2")
            if not isinstance(project,dict) or not isinstance(project.get("id"),str):
                raise TaskError("Project was not found in the requested organization")
            query="mutation($project:ID!,$content:ID!){addProjectV2Item(input:{projectId:$project,contentId:$content}){item{id}}}"
            mutation=_graphql(client,query,{"project":project["id"],"content":p["content_node_id"]})
            item=(mutation["data"].get("addProjectV2Item") or {}).get("item")
            item_id=item.get("id") if isinstance(item,dict) else None
            if not isinstance(item_id,str) or not item_id:
                raise TaskError("ProjectV2 add-item mutation did not return the created item ID")
            readback_query="query($item:ID!){node(id:$item){... on ProjectV2Item{id content{... on Issue{id} ... on PullRequest{id}}}}}"
            readback=_graphql(client,readback_query,{"item":item_id})
            node=readback["data"].get("node")
            content=node.get("content") if isinstance(node,dict) else None
            if not isinstance(node,dict) or node.get("id")!=item_id or not isinstance(content,dict) or content.get("id")!=p["content_node_id"]:
                raise TaskError("ProjectV2 item creation failed exact item/content read-after-write verification")
            return _result(op,"ok",{"project_id":project["id"],"item_id":item_id,
                "content_node_id":p["content_node_id"],"verified":True})
        if op == "graphql.projects.update_field":
            _require_organization_project(client, org, p["project_id"])
            value=_require_object(p["value"],"ProjectV2 field value")
            if len(value)!=1 or set(value)-{"text","number","date","singleSelectOptionId","iterationId"}:
                raise TaskError("ProjectV2 field value must contain exactly one supported typed value")
            field_query="query($project:ID!){node(id:$project){... on ProjectV2{id fields(first:100){nodes{... on ProjectV2FieldCommon{id name} ... on ProjectV2SingleSelectField{id name} ... on ProjectV2IterationField{id name}}}}}}"
            fields_result=_graphql(client,field_query,{"project":p["project_id"]})
            project_node=fields_result["data"].get("node")
            fields=((project_node or {}).get("fields") or {}).get("nodes",[]) if isinstance(project_node,dict) else []
            field_name=next((item.get("name") for item in fields if isinstance(item,dict) and item.get("id")==p["field_id"]),None)
            if not isinstance(field_name,str) or not field_name:
                raise TaskError("ProjectV2 field ID was not found in the target project")
            query="mutation($project:ID!,$item:ID!,$field:ID!,$value:ProjectV2FieldValue!){updateProjectV2ItemFieldValue(input:{projectId:$project,itemId:$item,fieldId:$field,value:$value}){projectV2Item{id}}}"
            mutation=_graphql(client,query,{"project":p["project_id"],"item":p["item_id"],"field":p["field_id"],"value":value})
            updated=(mutation["data"].get("updateProjectV2ItemFieldValue") or {}).get("projectV2Item")
            if not isinstance(updated,dict) or updated.get("id")!=p["item_id"]:
                raise TaskError("ProjectV2 field mutation did not return the exact target item")
            value_key,expected_value=next(iter(value.items()))
            observed_key={"text":"text","number":"number","date":"date","singleSelectOptionId":"optionId","iterationId":"iterationId"}[value_key]
            readback_query="query($item:ID!,$name:String!){node(id:$item){... on ProjectV2Item{id fieldValueByName(name:$name){__typename ... on ProjectV2ItemFieldTextValue{text} ... on ProjectV2ItemFieldNumberValue{number} ... on ProjectV2ItemFieldDateValue{date} ... on ProjectV2ItemFieldSingleSelectValue{optionId} ... on ProjectV2ItemFieldIterationValue{iterationId}}}}}"
            readback=_graphql(client,readback_query,{"item":p["item_id"],"name":field_name})
            item_node=readback["data"].get("node")
            field_value=item_node.get("fieldValueByName") if isinstance(item_node,dict) else None
            if not isinstance(item_node,dict) or item_node.get("id")!=p["item_id"] or not isinstance(field_value,dict) or field_value.get(observed_key)!=expected_value:
                raise TaskError("ProjectV2 field update failed exact field-value read-after-write verification")
            return _result(op,"ok",{"project_id":p["project_id"],"item_id":p["item_id"],
                "field_id":p["field_id"],"field_name":field_name,"value":value,"verified":True})
        _require_organization_project(client, org, p["project_id"])
        query="mutation($project:ID!,$item:ID!){deleteProjectV2Item(input:{projectId:$project,itemId:$item}){deletedItemId}}"
        mutation=_graphql(client,query,{"project":p["project_id"],"item":p["item_id"]})
        deleted_id=(mutation["data"].get("deleteProjectV2Item") or {}).get("deletedItemId")
        if deleted_id!=p["item_id"]:
            raise TaskError("ProjectV2 remove-item mutation did not confirm the exact item ID")
        readback=_graphql(client,"query($item:ID!){node(id:$item){id}}",{"item":p["item_id"]})
        if readback["data"].get("node") is not None:
            raise TaskError("ProjectV2 item still exists after deletion read-back")
        return _result(op,"ok",{"project_id":p["project_id"],"item_id":p["item_id"],
            "deleted":True,"verified":True})

    raise TaskError("operation has no registered executor")
