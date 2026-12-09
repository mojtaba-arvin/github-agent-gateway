"""Automatically enforce target visibility from the Gateway installation's own visibility."""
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


def _repository_visibility(repository: str, token: str | None, opener: Callable[..., Any]) -> str:
    owner, name = repository.split("/", 1)
    req = urllib.request.Request(
        f"https://api.github.com/repos/{owner}/{name}",
        headers={
            "Accept": "application/vnd.github+json",
            **({"Authorization": f"Bearer {token}"} if token else {}),
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-visibility-check",
        },
        method="GET",
    )
    try:
        with opener(req, timeout=10) as response:
            payload = json.loads(response.read(256_000).decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError) as exc:
        raise PrivateTargetRejected("repository visibility could not be verified") from exc
    visibility = payload.get("visibility") if isinstance(payload, dict) else None
    if visibility not in {"public", "private"}:
        raise PrivateTargetRejected("repository visibility could not be verified")
    return visibility


def check_target_visibility(
    body: str,
    policy: dict[str, Any],
    actor_id: int,
    gateway_repository: str,
    token: str,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    """Public Gateway => public targets only; private Gateway fork => operator policy."""
    request = parse_request(body)
    if not isinstance(gateway_repository, str) or gateway_repository.count("/") != 1:
        raise PrivateTargetRejected("Gateway installation visibility could not be verified")
    if not isinstance(token, str) or not token or "\n" in token or "\r" in token:
        raise PrivateTargetRejected("Gateway installation visibility could not be verified")

    gateway_visibility = _repository_visibility(gateway_repository, token, opener)
    mode = policy.get("target_visibility_policy", "auto")
    if mode not in {"auto", "public-only", "any"}:
        raise TaskError("Gateway target visibility policy is invalid")
    if gateway_visibility == "public":
        # The public upstream can never opt itself into private targets.
        if mode == "any":
            raise TaskError("public Gateway installations cannot allow private targets")
        mode = "public-only"
    elif mode == "auto":
        # A private fork is an independently controlled installation.
        mode = "any"

    if mode == "any":
        _trusted_actor(policy, actor_id)
        return "any"

    # Use the Gateway repository's own token first. It is not installed on the
    # target, so it cannot grant access to private targets; for a public target
    # it uses the authenticated API quota. If cross-repository token access is
    # denied, retry anonymously. Both paths must positively prove public.
    try:
        target_visibility = _repository_visibility(request.repository, token, opener)
    except PrivateTargetRejected:
        target_visibility = _repository_visibility(request.repository, None, opener)
    if target_visibility != "public":
        raise PrivateTargetRejected("target visibility is not permitted")
    _trusted_actor(policy, actor_id)
    return "public"
