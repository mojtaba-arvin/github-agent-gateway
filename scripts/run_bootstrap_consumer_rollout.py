#!/usr/bin/env python3
"""Run the exact Gateway-owned Preview/Apply protocol for enrolled Bootstrap consumers.

Never log repository names or private/internal consumer identities.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

from discover_bootstrap_consumers import GitHub as InventoryGitHub, discover
from classify_bootstrap_release_impact import classify_latest
from reconcile_bootstrap_compatibility import GitHub as ReleaseGitHub, ReconcileError
from gateway.api_contract import (
    BOOTSTRAP_SOURCE_COMMIT,
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS,
    parse_request,
    required_permissions_for_request,
)
from gateway import bootstrap_adoption, bootstrap_template_update

API = "https://api.github.com"
CHILD_READ_PERMISSIONS = {"metadata": "read", "contents": "read"}


class RolloutError(RuntimeError):
    """Fail-closed error without repository identifiers."""


def _app_jwt(app_id: int, private_key: str) -> str:
    try:
        import jwt
        now = int(time.time())
        token = jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": app_id},
            private_key,
            algorithm="RS256",
        )
        return token.decode("utf-8") if isinstance(token, bytes) else token
    except Exception as error:
        raise RolloutError("APP_JWT_CREATION_FAILED") from error


def _api_request(token: str, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if not path.startswith("/") or path.startswith("//"):
        raise RolloutError("GITHUB_API_PATH_INVALID")
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        API + path,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "gateway-bootstrap-consumer-rollout",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise RolloutError("GITHUB_API_RESPONSE_TOO_LARGE")
            value = json.loads(raw.decode("utf-8"))
            if not isinstance(value, dict):
                raise RolloutError("GITHUB_API_RESPONSE_INVALID")
            return value
    except urllib.error.HTTPError as error:
        raise RolloutError(f"GITHUB_API_HTTP_{error.code}") from error
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RolloutError("GITHUB_API_REQUEST_FAILED") from error


def mint_target_token(app_id: int, private_key: str, installation_id: int,
                      repository_id: int, permissions: dict[str, str]) -> str:
    if type(repository_id) is not int or repository_id <= 0:
        raise RolloutError("TARGET_REPOSITORY_ID_INVALID")
    result = _api_request(
        _app_jwt(app_id, private_key),
        "POST",
        f"/app/installations/{installation_id}/access_tokens",
        {"repository_ids": [repository_id], "permissions": permissions},
    )
    token, repositories, granted = result.get("token"), result.get("repositories"), result.get("permissions")
    if not isinstance(token, str) or not token or not isinstance(repositories, list) or len(repositories) != 1:
        raise RolloutError("TARGET_TOKEN_SCOPE_UNVERIFIABLE")
    if not isinstance(repositories[0], dict) or repositories[0].get("id") != repository_id:
        raise RolloutError("TARGET_TOKEN_REPOSITORY_MISMATCH")
    if not isinstance(granted, dict) or any(granted.get(key) != value for key, value in permissions.items()):
        raise RolloutError("TARGET_TOKEN_PERMISSION_MISMATCH")
    return token


def _request(repository: str, request_id: str, source_commit: str, mode: str,
             binding: dict[str, Any] | None = None):
    params: dict[str, Any] = {
        "contract_version": 1,
        "operation": mode,
        "source_commit": source_commit,
    }
    if binding:
        params.update(binding)
    body = "gateway-request:v1\n" + json.dumps({
        "schema_version": 1,
        "request_id": request_id,
        "operation": "bootstrap.adoption",
        "target": {"repository": repository},
        "params": params,
    }, sort_keys=True, separators=(",", ":"))
    try:
        return parse_request(body)
    except Exception as error:
        raise RolloutError("SYNTHETIC_GATEWAY_REQUEST_REJECTED") from error


def _legacy_request(repository: str, request_id: str, mode: str,
                    binding: dict[str, Any] | None = None):
    params: dict[str, Any] = {
        "contract_version": 1,
        "operation": mode,
        "source_commit": BOOTSTRAP_SOURCE_COMMIT,
        "profile": "standard-agent",
    }
    if binding:
        params.update(binding)
    body = "gateway-request:v1\n" + json.dumps({
        "schema_version": 1,
        "request_id": request_id,
        "operation": "bootstrap.adoption",
        "target": {"repository": repository},
        "params": params,
    }, sort_keys=True, separators=(",", ":"))
    try:
        return parse_request(body)
    except Exception as error:
        raise RolloutError("SYNTHETIC_LEGACY_ADOPTION_REQUEST_REJECTED") from error


def _legacy_idempotency_key(repository: str, base_sha: str, plan_digest: str) -> str:
    import hashlib
    payload = "\n".join((repository.casefold(), BOOTSTRAP_SOURCE_COMMIT, base_sha, plan_digest))
    return "bootstrap-adoption-v1:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _target_permissions(request: Any) -> dict[str, str]:
    return {"metadata": "read", **required_permissions_for_request(request)}


def _execute(request: Any, *, target_token: str, child_token: str, gateway_token: str,
             app_id: int, installation_id: int, repository_id: int,
             source_root: str, actor_id: str, actor_login: str,
             adapter: Any = bootstrap_template_update.execute) -> dict[str, Any]:
    os.environ["GH_APP_TOKEN"] = target_token
    os.environ["GH_TOKEN"] = target_token
    os.environ["GATEWAY_CHILD_APP_TOKEN"] = child_token
    os.environ["GATEWAY_ACTOR_ID"] = actor_id
    os.environ["GATEWAY_ACTOR_LOGIN"] = actor_login
    os.environ["BOOTSTRAP_SOURCE_ROOT"] = source_root
    result = adapter(
        request,
        target_app_token=target_token,
        child_app_token=child_token,
        gateway_token=gateway_token,
        target_app_id=app_id,
        target_installation_id=installation_id,
        target_repository_id=repository_id,
    )
    if not isinstance(result, dict) or not isinstance(result.get("data"), dict):
        raise RolloutError("GATEWAY_ADOPTION_ADAPTER_RESULT_INVALID")
    return result


def _apply_result_disposition(applied: dict[str, Any]) -> str:
    data = applied.get("data")
    if applied.get("status") != "ok" or not isinstance(data, dict):
        return "failed"
    status = data.get("adoption_status")
    pull_number = data.get("pull_request_number")
    if (type(pull_number) is int and pull_number > 0
            and status in {"PULL_REQUEST_CREATED", "EXISTING_PR_UPDATED"}
            and data.get("writes_performed") is True):
        return "updated"
    if (type(pull_number) is int and pull_number > 0
            and status in {"EXISTING_PR", "EXISTING_PR_ALREADY_UPDATED"}
            and (data.get("no_writes") is True or data.get("writes_performed") is False)):
        return "no_change"
    if (status == "NOOP" and data.get("no_writes") is True
            and data.get("writes_performed") is False):
        return "no_change"
    return "failed"


def _legacy_apply_result_disposition(applied: dict[str, Any]) -> str:
    data = applied.get("data")
    if applied.get("status") != "ok" or not isinstance(data, dict):
        return "failed"
    result = data.get("apply_result")
    status = data.get("adoption_status")
    pull_number = result.get("pull_request_number") if isinstance(result, dict) else None
    if data.get("read_back_verified") is not True or type(pull_number) is not int or pull_number <= 0:
        return "failed"
    if status == "PULL_REQUEST_CREATED":
        return "updated"
    if status == "EXISTING_PR":
        return "no_change"
    return "failed"



def _write_summary(counts: dict[str, int], classification: str, version: str) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("## Bootstrap consumer rollout\n\n")
        handle.write(f"- Verified Bootstrap release: {version}\n")
        handle.write(f"- Release impact: {classification}\n")
        for key in (
            "eligible", "preview_ready", "updated", "no_change", "deferred", "failed",
            "legacy", "legacy_updated", "legacy_no_change", "legacy_deferred", "legacy_failed",
        ):
            handle.write(f"- {key.replace('_', ' ').title()}: {counts[key]}\n")


def run() -> int:
    try:
        app_id = int(os.environ.get("GATEWAY_APP_ID", ""))
        installation_id = int(os.environ.get("GATEWAY_INSTALLATION_ID", ""))
        actor_id = os.environ.get("GATEWAY_ACTOR_ID", "")
        actor_login = os.environ.get("GATEWAY_ACTOR_LOGIN", "")
        inventory_token = os.environ.get("GATEWAY_INSTALLATION_TOKEN", "")
        gateway_token = os.environ.get("GITHUB_TOKEN", "")
        private_key = os.environ.get("GATEWAY_APP_PRIVATE_KEY", "")
        source_root = os.environ.get("BOOTSTRAP_SOURCE_ROOT", "")
        legacy_source_root = os.environ.get("BOOTSTRAP_LEGACY_SOURCE_ROOT", "")
        expected_source = os.environ.get("BOOTSTRAP_SOURCE_COMMIT", "")
        template_source_ready = os.environ.get("BOOTSTRAP_TEMPLATE_SOURCE_READY", "false").lower() == "true"
        if (app_id <= 0 or installation_id <= 0 or not actor_id.isdigit()
                or not actor_login or not inventory_token or not gateway_token
                or not private_key or not legacy_source_root):
            raise RolloutError("ROLLOUT_RUNTIME_IDENTITY_UNAVAILABLE")
        legacy_root = Path(legacy_source_root).resolve()
        if not legacy_root.is_dir():
            raise RolloutError("PINNED_LEGACY_BOOTSTRAP_SOURCE_MISSING")

        release_gh = ReleaseGitHub(
            os.environ.get("BOOTSTRAP_GITHUB_TOKEN", inventory_token),
            os.environ.get("GATEWAY_GITHUB_TOKEN", inventory_token),
        )
        try:
            classification = classify_latest(release_gh)
        except Exception:
            # Release classification gates only latest Template Update. The
            # independently pinned legacy migration remains safe to evaluate.
            classification = {
                "classification": "CLASSIFICATION_UNAVAILABLE",
                "blocked": True,
                "consumer_update_required": False,
                "target": None,
                "baseline": None,
            }
        target = classification.get("target")
        baseline = classification.get("baseline")
        version = target.get("version", "") if isinstance(target, dict) else (
            baseline.get("version", "") if isinstance(baseline, dict) else "unknown"
        )
        template_update_allowed = False
        source_commit = ""
        if (classification.get("blocked") is not True
                and classification.get("consumer_update_required") is True
                and template_source_ready):
            if not isinstance(target, dict) or target.get("release_commit") != expected_source:
                raise RolloutError("CLASSIFIED_RELEASE_SOURCE_CHANGED")
            candidate_source = target.get("release_commit")
            if isinstance(candidate_source, str) and candidate_source in BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS:
                root = Path(source_root).resolve()
                if not root.is_dir():
                    raise RolloutError("BOOTSTRAP_SOURCE_CHECKOUT_MISSING")
                source_commit = candidate_source
                template_update_allowed = True

        gateway_metadata, _ = InventoryGitHub(inventory_token).get("/repos/mojtaba-arvin/github-agent-gateway")
        gateway_repository_id = gateway_metadata.get("id")
        if type(gateway_repository_id) is not int or gateway_metadata.get("visibility") != "public":
            raise RolloutError("GATEWAY_REPOSITORY_ID_UNVERIFIABLE")
        inventory = discover(
            InventoryGitHub(inventory_token),
            gateway_repository="mojtaba-arvin/github-agent-gateway",
            gateway_repository_id=gateway_repository_id,
            app_id=app_id,
        )
        if inventory.get("inventory_complete") is not True:
            raise RolloutError("INSTALLATION_INVENTORY_INCOMPLETE")

        consumers = inventory["enrolled"]
        legacy_candidates = inventory["legacy_migration_candidates"]
        counts = {
            "eligible": len(consumers),
            "preview_ready": 0,
            "updated": 0,
            "no_change": 0,
            "deferred": 0,
            "failed": 0,
            "legacy": len(legacy_candidates),
            "legacy_updated": 0,
            "legacy_no_change": 0,
            "legacy_deferred": 0,
            "legacy_failed": 0,
        }
        diagnostics: dict[str, int] = {}

        # Migrate supported schema-v1 manifests regardless of release-impact
        # classification. The pinned initial-adoption source creates a PR only.
        for consumer in legacy_candidates:
            repository_id = consumer["repository_id"]
            repository = consumer["repository"]
            try:
                preview_request = _legacy_request(
                    repository,
                    f"bootstrap-legacy-{repository_id}-preview",
                    "preview",
                )
                preview_token = mint_target_token(
                    app_id, private_key, installation_id, repository_id,
                    _target_permissions(preview_request),
                )
                child_token = mint_target_token(
                    app_id, private_key, installation_id, repository_id,
                    CHILD_READ_PERMISSIONS,
                )
                preview = _execute(
                    preview_request,
                    target_token=preview_token,
                    child_token=child_token,
                    gateway_token=gateway_token,
                    app_id=app_id,
                    installation_id=installation_id,
                    repository_id=repository_id,
                    source_root=str(legacy_root),
                    actor_id=actor_id,
                    actor_login=actor_login,
                    adapter=bootstrap_adoption.execute,
                )
                preview_data = preview["data"]
                preview_status = preview_data.get("adoption_status")
                if preview.get("status") == "ok" and preview_status == "ALREADY_ADOPTED":
                    counts["legacy_no_change"] += 1
                    continue
                if (preview.get("status") != "ok" or preview_status != "READY"
                        or preview_data.get("writes_performed") is not False):
                    counts["legacy_deferred"] += 1
                    reason = preview_status if isinstance(preview_status, str) and preview_status.isupper() else "UNCLASSIFIED_PREVIEW"
                    diagnostics[reason] = diagnostics.get(reason, 0) + 1
                    continue

                base_sha = preview_data.get("destination_base_sha")
                plan_digest = preview_data.get("plan_digest")
                if not isinstance(base_sha, str) or not isinstance(plan_digest, str):
                    raise RolloutError("LEGACY_PREVIEW_BINDING_MISSING")
                binding = {
                    "destination_base_sha": base_sha,
                    "plan_digest": plan_digest,
                    "idempotency_key": _legacy_idempotency_key(repository, base_sha, plan_digest),
                }
                apply_request = _legacy_request(
                    repository,
                    f"bootstrap-legacy-{repository_id}-apply",
                    "apply",
                    binding,
                )
                write_token = mint_target_token(
                    app_id, private_key, installation_id, repository_id,
                    _target_permissions(apply_request),
                )
                applied = _execute(
                    apply_request,
                    target_token=write_token,
                    child_token=child_token,
                    gateway_token=gateway_token,
                    app_id=app_id,
                    installation_id=installation_id,
                    repository_id=repository_id,
                    source_root=str(legacy_root),
                    actor_id=actor_id,
                    actor_login=actor_login,
                    adapter=bootstrap_adoption.execute,
                )
                disposition = _legacy_apply_result_disposition(applied)
                counts[f"legacy_{disposition}"] += 1
            except Exception:
                counts["legacy_failed"] += 1

        # A missing/blocked source pin must never stop safe legacy migrations,
        # but it must defer all new Template Update writes.
        if not template_update_allowed:
            if classification.get("consumer_update_required") is True or classification.get("blocked") is True:
                counts["deferred"] += len(consumers)
            else:
                counts["no_change"] += len(consumers)
        else:
            root = Path(source_root).resolve()
            for consumer in consumers:
                repository_id = consumer["repository_id"]
                repository = consumer["repository"]
                try:
                    preview_request = _request(
                        repository,
                        f"bootstrap-rollout-{version}-{repository_id}-preview",
                        source_commit,
                        "template_update_preview",
                    )
                    read_token = mint_target_token(
                        app_id, private_key, installation_id, repository_id,
                        _target_permissions(preview_request),
                    )
                    child_token = mint_target_token(
                        app_id, private_key, installation_id, repository_id,
                        CHILD_READ_PERMISSIONS,
                    )
                    preview = _execute(
                        preview_request,
                        target_token=read_token,
                        child_token=child_token,
                        gateway_token=gateway_token,
                        app_id=app_id,
                        installation_id=installation_id,
                        repository_id=repository_id,
                        source_root=str(root),
                        actor_id=actor_id,
                        actor_login=actor_login,
                    )
                    preview_data = preview["data"]
                    if preview.get("status") != "ok" or preview_data.get("adoption_status") != "TEMPLATE_UPDATE_READY":
                        counts["deferred"] += 1
                        continue
                    if preview_data.get("no_writes") is not True or preview_data.get("writes_performed") is not False:
                        raise RolloutError("PREVIEW_READ_ONLY_CONTRACT_VIOLATION")
                    counts["preview_ready"] += 1
                    changed_paths = preview_data.get("changed_paths")
                    if not isinstance(changed_paths, list):
                        raise RolloutError("PREVIEW_CHANGED_PATHS_INVALID")
                    if not changed_paths:
                        counts["no_change"] += 1
                        continue
                    binding = {
                        "destination_base_sha": preview_data.get("destination_base_sha"),
                        "plan_digest": preview_data.get("plan_digest"),
                        "idempotency_key": preview_data.get("idempotency_key"),
                    }
                    apply_request = _request(
                        repository,
                        f"bootstrap-rollout-{version}-{repository_id}-apply",
                        source_commit,
                        "template_update_apply",
                        binding,
                    )
                    write_token = mint_target_token(
                        app_id, private_key, installation_id, repository_id,
                        _target_permissions(apply_request),
                    )
                    applied = _execute(
                        apply_request,
                        target_token=write_token,
                        child_token=child_token,
                        gateway_token=gateway_token,
                        app_id=app_id,
                        installation_id=installation_id,
                        repository_id=repository_id,
                        source_root=str(root),
                        actor_id=actor_id,
                        actor_login=actor_login,
                    )
                    counts[_apply_result_disposition(applied)] += 1
                except Exception:
                    counts["failed"] += 1

        _write_summary(counts, str(classification.get("classification")), str(version))
        print(json.dumps({
            "rollout": counts,
            "classification": classification.get("classification"),
            "version": version,
            "diagnostics": diagnostics,
        }, sort_keys=True))
        return 1 if counts["failed"] or counts["legacy_failed"] else 0
    except (RolloutError, ReconcileError, OSError, ValueError, TypeError) as error:
        print(f"Bootstrap consumer rollout failed closed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
