"""Validation for the public, read-only Gateway batch envelope v1.

The batch protocol deliberately reuses the registered single-request contract for
each subrequest. V1 is restricted to GH-012 repository metadata reads.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
from typing import Any, Collection

from gateway.api_contract import (
    MARKER as REQUEST_MARKER,
    GatewayRequest,
    TaskError,
    parse_request,
    strict_json_loads,
)

BATCH_MARKER = "gateway-batch:v1"
MAX_BATCH_BODY_BYTES = 60_000
MAX_BATCH_SUBREQUESTS = 100
READ_ONLY_BATCH_OPERATIONS = frozenset({"rest.repository.metadata.get"})
BATCH_ID_RE = re.compile(r"^gateway-batch-[0-9]{8}-[a-z0-9]{8,24}$")
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
BATCH_REQUIRED_FIELDS = frozenset({
    "schema_version", "batch_id", "created_at", "manifest_digest", "subrequests"
})
BATCH_OPTIONAL_FIELDS = frozenset({"worker_count", "target_concurrency", "concurrency_profile"})
BATCH_FIELDS = BATCH_REQUIRED_FIELDS | BATCH_OPTIONAL_FIELDS
DEFAULT_WORKER_COUNT = 4
MAX_MANIFEST_WORKER_COUNT = 5
DEFAULT_TARGET_CONCURRENCY = 1
MAX_TARGET_CONCURRENCY = 5
MAX_BATCH_TARGET_SLOTS = 20


class BatchRequestError(ValueError):
    """A batch envelope is malformed, unsafe, or outside the v1 contract."""


@dataclass(frozen=True)
class BatchSubrequest:
    request: GatewayRequest
    idempotency_key: str


@dataclass(frozen=True)
class BatchTargetGroup:
    repository: str
    subrequests: tuple[BatchSubrequest, ...]


@dataclass(frozen=True)
class GatewayBatch:
    batch_id: str
    created_at: str
    manifest_digest: str
    subrequests: tuple[BatchSubrequest, ...]
    worker_count: int = DEFAULT_WORKER_COUNT
    target_concurrency: int = DEFAULT_TARGET_CONCURRENCY
    concurrency_profile: str = "serial"

    def target_groups(self) -> tuple[BatchTargetGroup, ...]:
        """Group same-target work into one shard; each group remains sequential while independent groups may run concurrently."""
        groups: OrderedDict[str, tuple[str, list[BatchSubrequest]]] = OrderedDict()
        for subrequest in self.subrequests:
            repository = subrequest.request.repository
            key = repository.casefold()
            if key not in groups:
                groups[key] = (repository, [])
            groups[key][1].append(subrequest)
        return tuple(
            BatchTargetGroup(repository=name, subrequests=tuple(items))
            for name, items in groups.values()
        )

    @property
    def effective_target_slots(self) -> int:
        """Return the manifest-bound concurrent target-group ceiling for this batch."""
        return min(self.worker_count * self.target_concurrency, len(self.target_groups()))


def _canonical_json(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def compute_batch_digest(manifest: dict[str, Any]) -> str:
    """Hash the canonical manifest with the digest field omitted."""
    if not isinstance(manifest, dict):
        raise BatchRequestError("batch manifest must be a JSON object")
    unsigned = dict(manifest)
    unsigned.pop("manifest_digest", None)
    return "sha256:" + hashlib.sha256(_canonical_json(unsigned)).hexdigest()


def build_batch_body(manifest: dict[str, Any]) -> str:
    """Return a canonical marker-prefixed body with a computed manifest digest."""
    if not isinstance(manifest, dict) or "manifest_digest" in manifest:
        raise BatchRequestError("builder input must be an unsigned batch manifest")
    payload = dict(manifest)
    payload["manifest_digest"] = compute_batch_digest(payload)
    body = BATCH_MARKER + "\n" + _canonical_json(payload).decode("utf-8")
    if len(body.encode("utf-8")) > MAX_BATCH_BODY_BYTES:
        raise BatchRequestError("batch body exceeds the 60 KB limit")
    parse_batch_body(body)
    return body


def parse_batch_body(
    body: str,
    *,
    public_repositories: Collection[str] | None = None,
    require_public_targets: bool = False,
) -> GatewayBatch:
    """Parse and validate a batch body; optionally require an allowlisted public target set.

    The queue admission path must pass the current verified public installation
    repository set and set require_public_targets=True. Title/label policy checks
    may validate the envelope without an App installation lookup.
    """
    if not isinstance(body, str) or len(body.encode("utf-8")) > MAX_BATCH_BODY_BYTES:
        raise BatchRequestError("Gateway batch must be text no larger than 60 KB")
    lines = body.splitlines()
    if not lines or lines[0] != BATCH_MARKER:
        raise BatchRequestError(f"missing exact {BATCH_MARKER} marker")
    try:
        data = strict_json_loads("\n".join(lines[1:]).strip())
    except (json.JSONDecodeError, TypeError, TaskError, ValueError) as exc:
        raise BatchRequestError("batch must be valid JSON without duplicate keys") from exc
    if (
        not isinstance(data, dict)
        or not BATCH_REQUIRED_FIELDS.issubset(data)
        or set(data) - BATCH_FIELDS
    ):
        raise BatchRequestError(
            "batch must contain the required schema_version, batch_id, created_at, manifest_digest, and subrequests fields, with only optional worker_count, target_concurrency, and concurrency_profile fields"
        )
    worker_count = data.get("worker_count", DEFAULT_WORKER_COUNT)
    if type(worker_count) is not int or not 1 <= worker_count <= MAX_MANIFEST_WORKER_COUNT:
        raise BatchRequestError("worker_count must be an integer between 1 and 5")
    target_concurrency = data.get("target_concurrency", DEFAULT_TARGET_CONCURRENCY)
    if type(target_concurrency) is not int or not 1 <= target_concurrency <= MAX_TARGET_CONCURRENCY:
        raise BatchRequestError("target_concurrency must be an integer between 1 and 5")
    if worker_count * target_concurrency > MAX_BATCH_TARGET_SLOTS:
        raise BatchRequestError("worker_count multiplied by target_concurrency must not exceed 20")
    concurrency_profile = data.get("concurrency_profile", "serial")
    if not isinstance(concurrency_profile, str) or concurrency_profile not in {"serial", "parallel-experiment"}:
        raise BatchRequestError("concurrency_profile must be serial or parallel-experiment")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise BatchRequestError("unsupported batch schema_version")
    batch_id = data["batch_id"]
    if not isinstance(batch_id, str) or not BATCH_ID_RE.fullmatch(batch_id):
        raise BatchRequestError("invalid batch_id")
    created_at = data["created_at"]
    if not isinstance(created_at, str):
        raise BatchRequestError("created_at must be an ISO-8601 timestamp")
    try:
        parsed_created_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BatchRequestError("created_at must be an ISO-8601 timestamp") from exc
    if parsed_created_at.tzinfo is None:
        raise BatchRequestError("created_at must include a timezone")
    supplied_digest = data["manifest_digest"]
    if not isinstance(supplied_digest, str) or not DIGEST_RE.fullmatch(supplied_digest):
        raise BatchRequestError("manifest_digest must be sha256 followed by 64 lowercase hex characters")
    if compute_batch_digest(data) != supplied_digest:
        raise BatchRequestError("batch manifest digest does not match canonical content")
    raw_subrequests = data["subrequests"]
    if not isinstance(raw_subrequests, list) or not 1 <= len(raw_subrequests) <= MAX_BATCH_SUBREQUESTS:
        raise BatchRequestError("subrequests must contain between 1 and 100 entries")

    public_set = None
    if public_repositories is not None:
        if isinstance(public_repositories, (str, bytes)):
            raise BatchRequestError("public repository inventory must be a collection of repository names")
        public_values = list(public_repositories)
        if any(
            not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", name)
            for name in public_values
        ):
            raise BatchRequestError("verified public repository inventory contains an invalid repository name")
        public_set = {name.casefold() for name in public_values}
    if require_public_targets and public_set is None:
        raise BatchRequestError("verified public target inventory is required for admission")

    request_ids: set[str] = set()
    idempotency_keys: set[str] = set()
    subrequests: list[BatchSubrequest] = []
    for index, item in enumerate(raw_subrequests):
        if not isinstance(item, dict) or set(item) != {"request", "idempotency_key"}:
            raise BatchRequestError(f"subrequests[{index}] must contain exactly request and idempotency_key")
        idempotency_key = item["idempotency_key"]
        if not isinstance(idempotency_key, str) or not IDEMPOTENCY_KEY_RE.fullmatch(idempotency_key):
            raise BatchRequestError(f"subrequests[{index}].idempotency_key is invalid")
        if idempotency_key in idempotency_keys:
            raise BatchRequestError("duplicate idempotency_key")
        idempotency_keys.add(idempotency_key)

        request_data = item["request"]
        if not isinstance(request_data, dict):
            raise BatchRequestError(f"subrequests[{index}].request must be an object")
        request_body = REQUEST_MARKER + "\n" + _canonical_json(request_data).decode("utf-8")
        try:
            request = parse_request(request_body)
        except (TaskError, TypeError, ValueError) as exc:
            raise BatchRequestError(f"subrequests[{index}].request is invalid") from exc
        if request.operation not in READ_ONLY_BATCH_OPERATIONS or request.spec.high_risk:
            raise BatchRequestError(f"subrequests[{index}] operation is not allowed in a read-only batch")
        if request.params:
            raise BatchRequestError(f"subrequests[{index}] metadata read does not accept parameters")
        if not request.request_id.startswith(batch_id + "-"):
            raise BatchRequestError(f"subrequests[{index}].request_id must be scoped to batch_id")
        if not idempotency_key.startswith(batch_id + ":"):
            raise BatchRequestError(f"subrequests[{index}].idempotency_key must be scoped to batch_id")
        if request.request_id in request_ids:
            raise BatchRequestError("duplicate request_id")
        request_ids.add(request.request_id)
        if public_set is not None and request.repository.casefold() not in public_set:
            raise BatchRequestError(f"subrequests[{index}] target is not in the verified public repository set")
        subrequests.append(BatchSubrequest(request=request, idempotency_key=idempotency_key))

    return GatewayBatch(
        batch_id=batch_id,
        created_at=created_at,
        manifest_digest=supplied_digest,
        subrequests=tuple(subrequests),
        worker_count=worker_count,
        target_concurrency=target_concurrency,
        concurrency_profile=concurrency_profile,
    )
