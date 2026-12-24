"""Gateway execution adapter for versioned Bootstrap self-adoption."""
from __future__ import annotations

import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

from .api_contract import BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT, BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_SOURCE_REPOSITORY
from .bootstrap_github_api_client import GatewayAppGitHubApiClient
from .task import TaskError


def _safe_exception_detail(exc: Exception) -> str:
    """Return bounded exception context without exposing credentials or raw URLs."""
    kind = type(exc).__name__
    message = " ".join(str(exc).split())
    message = re.sub(r"(?i)bearer\s+\S+", "Bearer [redacted]", message)
    message = re.sub(
        r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b",
        "[redacted]",
        message,
    )
    message = re.sub(r"https?://\S+", "[url]", message)
    message = re.sub(r"(?:/home/runner|/tmp|/Users)/\S+", "[path]", message)
    message = message[:160]
    return f"{kind}: {message}" if message else kind


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if check and result.returncode != 0:
        raise TaskError("Bootstrap self-adoption Git checkout operation failed")
    return result


def _actor_commit_identity() -> dict[str, str] | None:
    """Resolve commit metadata only from the Gateway trusted-actor map."""
    # Local import avoids an api_executor/bootstrap_adoption import cycle.
    from .bootstrap_adoption import _actor_commit_identity as resolve

    return resolve()


def _verify_engine_checkout(root: Path) -> None:
    try:
        head = _git(root, "rev-parse", "HEAD").stdout.strip()
        origin = _git(root, "remote", "get-url", "origin").stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TaskError("pinned Bootstrap engine checkout is not inspectable") from exc
    normalized = origin.rstrip("/").removesuffix(".git")
    normalized = normalized.replace("git@github.com:", "https://github.com/")
    normalized = normalized.replace("ssh://git@github.com/", "https://github.com/")
    if head != BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT:
        raise TaskError("Bootstrap engine checkout does not match the Gateway-approved immutable SHA")
    if normalized.lower() != f"https://github.com/{BOOTSTRAP_SOURCE_REPOSITORY}".lower():
        raise TaskError("Bootstrap engine checkout origin does not match the approved source repository")


def execute(
    request: Any,
    *,
    target_app_token: str,
    gateway_token: str | None = None,
    target_app_id: int | None = None,
    target_installation_id: int | None = None,
    target_repository_id: int | None = None,
) -> dict[str, Any]:
    """Run read-only Preview or preview-bound Apply using the target App client."""
    from .api_executor import _result

    if request.repository.lower() != BOOTSTRAP_SOURCE_REPOSITORY.lower():
        raise TaskError("bootstrap.self_adoption is restricted to the canonical Bootstrap repository")
    if os.environ.get("GH_APP_TOKEN") != target_app_token or os.environ.get("GH_TOKEN") != target_app_token:
        raise TaskError("Bootstrap self-adoption requires the exact target-scoped App installation token")
    if not isinstance(target_app_token, str) or not target_app_token:
        raise TaskError("target-scoped App installation token is unavailable")

    params = request.params
    source_commit = params["source_commit"]
    candidate_commit = params["candidate_commit"]
    if source_commit != BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT:
        raise TaskError("source_commit must equal the Gateway-approved Bootstrap release commit")
    if candidate_commit == source_commit:
        raise TaskError("candidate_commit must be a later immutable commit than the released source")

    root_value = os.environ.get("BOOTSTRAP_SOURCE_ROOT")
    if not isinstance(root_value, str) or not root_value:
        raise TaskError("pinned Bootstrap source checkout path is unavailable")
    engine_root = Path(root_value).resolve()
    _verify_engine_checkout(engine_root)

    fetched = _git(engine_root, "fetch", "--no-tags", "origin", candidate_commit, check=False)
    if fetched.returncode != 0:
        raise TaskError("candidate_commit could not be fetched from the approved Bootstrap repository")
    ancestor = _git(engine_root, "merge-base", "--is-ancestor", BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, candidate_commit, check=False)
    if ancestor.returncode != 0:
        raise TaskError("candidate_commit is not a descendant of the approved Bootstrap release")

    scripts = engine_root / "scripts"
    adoption_scripts = scripts / "github-repository-bootstrap"
    if any(not (adoption_scripts / name).is_file() for name in ("template_update.py", "github_api_client.py", "self_adoption.py")):
        raise TaskError("pinned Bootstrap source is missing the self-adoption client contract")
    sys.path.insert(0, str(scripts))
    sys.path.insert(0, str(adoption_scripts))
    try:
        from github_api_client import use_github_api_client
        import template_update
    except Exception as exc:
        raise TaskError("pinned Bootstrap self-adoption engine could not be imported") from exc

    client = GatewayAppGitHubApiClient(target_app_token, request.repository)
    operation = params["operation"]
    commit_identity = None
    if operation == "apply":
        commit_identity = _actor_commit_identity()
        if commit_identity is None:
            raise TaskError("self-adoption Apply requires a trusted actor commit identity")
    with tempfile.TemporaryDirectory(prefix="bootstrap-self-adoption-") as temp_dir:
        candidate_root = Path(temp_dir) / "candidate"
        added = _git(engine_root, "worktree", "add", "--detach", str(candidate_root), candidate_commit, check=False)
        if added.returncode != 0:
            raise TaskError("candidate commit worktree could not be created")
        try:
            with use_github_api_client(client):
                result = template_update.create_update_pr(
                    request.repository,
                    BOOTSTRAP_SOURCE_REPOSITORY,
                    source_commit,
                    candidate_root,
                    self_adoption_candidate_sha=candidate_commit,
                    self_adoption_preview=operation == "preview",
                    expected_plan_digest=params.get("plan_digest"),
                    expected_destination_base_sha=params.get("destination_base_sha"),
                    commit_identity=commit_identity,
                )
        except Exception as exc:
            detail = _safe_exception_detail(exc)
            raise TaskError(f"Bootstrap self-adoption execution failed ({detail})") from None
        finally:
            _git(engine_root, "worktree", "remove", "--force", str(candidate_root), check=False)

    if not isinstance(result, dict):
        raise TaskError("Bootstrap self-adoption returned an invalid result")
    status = result.get("status")
    if operation == "preview":
        protocol_status = "ok" if status == "READY" else "error"
    else:
        protocol_status = "ok" if status in {"PR_CREATED", "PULL_REQUEST_CREATED", "EXISTING_PR"} else "error"
    data = {
        "target_repository": request.repository,
        "source_commit": source_commit,
        "candidate_commit": candidate_commit,
        "target_app_id": target_app_id,
        "target_installation_id": target_installation_id,
        "target_repository_id": target_repository_id,
        "result": result,
    }
    return _result("bootstrap.self_adoption", protocol_status, data)
