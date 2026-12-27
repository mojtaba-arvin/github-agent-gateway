"""Deterministic, fail-closed sharding of independent leased target groups."""
from __future__ import annotations

import re
from typing import Any


REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class BatchShardingError(ValueError):
    """Target groups cannot be safely assigned to bounded workers."""


def _validate_groups(
    target_groups: list[dict[str, Any]],
    *,
    max_groups: int,
) -> tuple[list[dict[str, Any]], str]:
    if not isinstance(target_groups, list) or not target_groups or len(target_groups) > max_groups:
        raise BatchShardingError("target group inventory is empty or exceeds its bound")

    normalized: list[dict[str, Any]] = []
    repositories: set[str] = set()
    worker_ids: set[str] = set()
    target_indexes: set[int] = set()
    request_ids: set[str] = set()
    owners: dict[str, str] = {}

    for group in target_groups:
        if not isinstance(group, dict):
            raise BatchShardingError("target group must be an object")
        repository = group.get("repository")
        owner = group.get("owner")
        repository_name = group.get("repository_name")
        worker_id = group.get("worker_id")
        target_index = group.get("target_index")
        group_request_ids = group.get("request_ids")
        if (
            not isinstance(repository, str)
            or not REPOSITORY_RE.fullmatch(repository)
            or not isinstance(owner, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", owner)
            or not isinstance(repository_name, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", repository_name)
            or repository.casefold() != f"{owner}/{repository_name}".casefold()
            or not isinstance(worker_id, str)
            or not worker_id
            or len(worker_id) > 128
            or type(target_index) is not int
            or target_index <= 0
            or not isinstance(group_request_ids, list)
            or not group_request_ids
            or any(not isinstance(value, str) or not value or len(value) > 128 for value in group_request_ids)
        ):
            raise BatchShardingError("target group identity or request list is invalid")

        repository_key = repository.casefold()
        owner_key = owner.casefold()
        if repository_key in repositories or worker_id in worker_ids or target_index in target_indexes:
            raise BatchShardingError("target group repository, worker, or index is duplicated")
        if len(set(group_request_ids)) != len(group_request_ids) or request_ids.intersection(group_request_ids):
            raise BatchShardingError("target group request identity is duplicated")
        if owners and owner_key not in owners:
            raise BatchShardingError("one App installation shard cannot span multiple owners")

        repositories.add(repository_key)
        worker_ids.add(worker_id)
        target_indexes.add(target_index)
        request_ids.update(group_request_ids)
        owners[owner_key] = owner
        normalized.append({
            "repository": repository,
            "owner": owner,
            "repository_name": repository_name,
            "worker_id": worker_id,
            "target_index": target_index,
            "request_ids": list(group_request_ids),
        })

    canonical_owner = next(iter(owners.values()))
    normalized.sort(key=lambda item: item["repository"].casefold())
    return normalized, canonical_owner


def validate_worker_shard_groups(groups: list[dict[str, Any]]) -> str:
    """Validate one worker shard and return its sole App installation owner."""
    _, owner = _validate_groups(groups, max_groups=100)
    return owner


def build_worker_shards(
    target_groups: list[dict[str, Any]],
    *,
    max_workers: int = 4,
) -> list[dict[str, Any]]:
    """Distribute target groups round-robin across bounded worker shards.

    A repository is indivisible: all of its subrequests stay together and are
    executed sequentially by one worker. Independent repositories may share a
    shard. The App token for each shard is scoped to exactly its repository set.
    """
    if type(max_workers) is not int or not 1 <= max_workers <= 20:
        raise BatchShardingError("max_workers must be between 1 and 20")
    normalized, owner = _validate_groups(target_groups, max_groups=100)

    shard_count = min(max_workers, len(normalized))
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(shard_count)]
    for index, group in enumerate(normalized):
        buckets[index % shard_count].append(group)

    shards = []
    for index, groups in enumerate(buckets, start=1):
        shards.append({
            "shard_index": index,
            "owner": owner,
            "repositories": [group["repository_name"] for group in groups],
            "target_groups": groups,
        })
    return shards
