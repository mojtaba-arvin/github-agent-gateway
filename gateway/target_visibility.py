"""Automatically enforce target visibility from the Gateway installation's own visibility."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Callable, Any

from .task import TaskError
from .batch_request import GatewayBatch, parse_batch_body


REQUEST_MARKER = "gateway-request:v1"
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _request_target_repository(body: str) -> str:
    """Extract only the target locator; full operation/schema validation runs later."""
    if not isinstance(body, str) or len(body.encode("utf-8")) > 60_000:
        raise TaskError("Gateway request envelope is invalid")
    marker, separator, payload = body.partition("\n")
    if not separator or marker.strip() != REQUEST_MARKER:
        raise TaskError("Gateway request marker is invalid")
    try:
        document = json.loads(payload)
    except (json.JSONDecodeError, TypeError) as exc:
        raise TaskError("Gateway request envelope is invalid") from exc
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise TaskError("Gateway request envelope is invalid")
    target = document.get("target")
    repository = target.get("repository") if isinstance(target, dict) else None
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        raise TaskError("Gateway target repository locator is invalid")
    return repository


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
    if not isinstance(payload, dict):
        raise PrivateTargetRejected("repository visibility could not be verified")
    visibility = payload.get("visibility")
    private = payload.get("private")
    # GitHub's repository object exposes both fields. Prefer the explicit
    # visibility enum when present, but accept the canonical boolean when an
    # API/proxy response omits the enum. Conflicting fields are never trusted.
    if type(private) is bool:
        private_visibility = "private" if private else "public"
        if visibility in {"public", "private"} and visibility != private_visibility:
            raise PrivateTargetRejected("repository visibility could not be verified")
        if visibility is None:
            return private_visibility
    if visibility not in {"public", "private"}:
        raise PrivateTargetRejected("repository visibility could not be verified")
    return visibility


class BatchTargetNotInstalled(TaskError):
    """A target is public but is not part of the verified Gateway App installation."""


def check_batch_target_visibility(
    body: str,
    policy: dict[str, Any],
    actor_id: int,
    gateway_repository: str,
    token: str,
    installed_public_repositories: list[str] | set[str] | tuple[str, ...],
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> GatewayBatch:
    """Validate a public Gateway Batch v1 against public visibility and App installation.

    Visibility is screened before actor authorization so private/unverifiable target
    locators can be redacted by the caller. Public but uninstalled targets are
    rejected without classifying them as private.
    """
    if not isinstance(gateway_repository, str) or not REPOSITORY_RE.fullmatch(gateway_repository):
        raise PrivateTargetRejected("Gateway installation visibility could not be verified")
    if not isinstance(installed_public_repositories, (list, set, tuple)) or any(
        not isinstance(name, str) or not REPOSITORY_RE.fullmatch(name)
        for name in installed_public_repositories
    ):
        raise TaskError("verified public installation inventory is invalid")
    installed = {name.casefold() for name in installed_public_repositories}
    token_value = token if isinstance(token, str) and token and "\n" not in token and "\r" not in token else None
    try:
        gateway_visibility = _repository_visibility(gateway_repository, token_value, opener)
    except PrivateTargetRejected:
        if token_value is None:
            raise
        gateway_visibility = _repository_visibility(gateway_repository, None, opener)
    if gateway_visibility != "public":
        raise TaskError("Gateway Batch v1 requires a public Gateway repository")
    mode = policy.get("target_visibility_policy", "auto")
    if mode not in {"auto", "public-only"}:
        raise TaskError("Gateway Batch v1 requires public-only target visibility policy")

    try:
        batch = parse_batch_body(body)
    except (TypeError, ValueError) as exc:
        raise TaskError("Gateway batch envelope is invalid") from exc

    # The inventory is fetched from the authenticated App installation endpoint and
    # contains only repositories whose private=false / visibility=public fields agree.
    # Re-fetching each of up to 100 target repositories here would add 100 redundant
    # REST reads per batch and defeat the purpose of batching. Exact membership in this
    # complete, current, public-only installation inventory is the visibility proof.
    for group in batch.target_groups():
        if group.repository.casefold() not in installed:
            raise BatchTargetNotInstalled("batch target is not in the verified public Gateway App installation")

    _trusted_actor(policy, actor_id)
    try:
        return parse_batch_body(
            body,
            public_repositories=installed_public_repositories,
            require_public_targets=True,
        )
    except (TypeError, ValueError) as exc:
        raise TaskError("Gateway batch envelope is invalid") from exc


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
    target_repository = _request_target_repository(body)
    if not isinstance(gateway_repository, str) or not REPOSITORY_RE.fullmatch(gateway_repository):
        raise PrivateTargetRejected("Gateway installation visibility could not be verified")
    token_value = token if isinstance(token, str) and token and "\n" not in token and "\r" not in token else None
    try:
        gateway_visibility = _repository_visibility(gateway_repository, token_value, opener)
    except PrivateTargetRejected:
        # A public Gateway can be positively verified anonymously when its workflow token is unavailable.
        # A private Gateway still fails closed because anonymous access cannot prove its visibility.
        if token_value is None:
            raise
        gateway_visibility = _repository_visibility(gateway_repository, None, opener)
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
        target_visibility = _repository_visibility(target_repository, token_value, opener)
    except PrivateTargetRejected:
        if token_value is None:
            raise
        target_visibility = _repository_visibility(target_repository, None, opener)
    if target_visibility != "public":
        raise PrivateTargetRejected("target visibility is not permitted")
    _trusted_actor(policy, actor_id)
    return "public"
