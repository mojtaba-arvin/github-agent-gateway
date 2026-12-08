"""Fail-closed target visibility policy for public Gateway installations."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Callable, Any

from .api_contract import parse_request
from .task import TaskError


class PrivateTargetRejected(TaskError):
    """The target is private or its visibility cannot be established."""


def _trusted_actor(policy: dict[str, Any], actor_id: int) -> None:
    trusted = policy.get("trusted_actor_ids")
    if not isinstance(trusted, list) or not trusted or any(type(x) is not int or x <= 0 for x in trusted):
        raise TaskError("Gateway actor policy is invalid")
    if type(actor_id) is not int or actor_id not in trusted:
        raise TaskError("request actor is not trusted")


def check_target_visibility(
    body: str,
    policy: dict[str, Any],
    actor_id: int,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    """Return public/any only after policy and actor checks; never reveal target names."""
    _trusted_actor(policy, actor_id)
    request = parse_request(body)
    mode = policy.get("target_visibility_policy", "public-only")
    if mode == "any":
        return "any"
    if mode != "public-only":
        raise TaskError("Gateway target visibility policy is invalid")

    owner, name = request.repository.split("/", 1)
    url = f"https://api.github.com/repos/{owner}/{name}"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-visibility-check",
        },
        method="GET",
    )
    try:
        with opener(req, timeout=10) as response:
            payload = json.loads(response.read(256_000).decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError) as exc:
        raise PrivateTargetRejected("target visibility could not be verified") from exc
    if not isinstance(payload, dict) or payload.get("visibility") != "public" or payload.get("private") is True:
        raise PrivateTargetRejected("target visibility could not be verified")
    return "public"
