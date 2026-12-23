#!/usr/bin/env python3
"""Fail-closed validation of the Gateway repository's immutable self-consumer pin."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
CONFIG_PATH = ".github/agent-gateway.json"
LOCK_PATH = ".github/agent-gateway-skill.json"
SKILL_PATH = "skills/github-agent-gateway/SKILL.md"


class SelfPinValidationError(ValueError):
    """Raised when the self-consumer pin is inconsistent or unqualified."""


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, check=False, timeout=20,
    )
    if result.returncode:
        raise SelfPinValidationError(
            f"git {' '.join(args)} failed: {(result.stderr or result.stdout).strip()}"
        )
    return result.stdout.strip()


def validate_self_pin(root: Path, target_sha: str, repository: str, expected_pin_sha: str | None = None, expected_pin_version: str | None = None) -> dict[str, str]:
    root = Path(root)
    if not SHA_RE.fullmatch(target_sha):
        raise SelfPinValidationError("release target must be a full lowercase 40-character SHA")
    try:
        config = json.loads((root / CONFIG_PATH).read_text(encoding="utf-8"))
        lock = json.loads((root / LOCK_PATH).read_text(encoding="utf-8"))
        manifest = json.loads((root / "bootstrap-manifest.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SelfPinValidationError(f"cannot read self-consumer config/lock: {exc}") from exc

    source = lock.get("source") if isinstance(lock, dict) else None
    if not isinstance(config, dict) or not isinstance(source, dict) or not isinstance(manifest, dict):
        raise SelfPinValidationError("self-consumer config, lock, and bootstrap manifest must be JSON objects")
    if config.get("gateway_repository") != repository:
        raise SelfPinValidationError("gateway_repository does not match the release repository")
    if config.get("gateway_ref") != source.get("ref"):
        raise SelfPinValidationError("gateway_ref and Skill lock source.ref must be identical")
    pinned_sha = config.get("gateway_ref", "")
    if not isinstance(pinned_sha, str) or not SHA_RE.fullmatch(pinned_sha):
        raise SelfPinValidationError("gateway_ref must be a full lowercase 40-character commit SHA")
    if pinned_sha == target_sha:
        raise SelfPinValidationError("gateway_ref must point to a prior source commit, not the release commit")
    if expected_pin_sha is not None and pinned_sha != expected_pin_sha:
        raise SelfPinValidationError("gateway_ref does not match the latest published release target")
    if config.get("gateway_skill_version") != lock.get("version"):
        raise SelfPinValidationError("gateway_skill_version and Skill lock version must be identical")
    desired_gateway = manifest.get("desired_state", {}).get("components", {}).get("github-agent-gateway", {})
    if manifest.get("gateway", {}).get("commit") != pinned_sha or desired_gateway.get("commit") != pinned_sha:
        raise SelfPinValidationError("bootstrap manifest gateway commit must match the immutable self-consumer pin")
    if manifest.get("gateway", {}).get("skill_version") != lock.get("version") or desired_gateway.get("version") != lock.get("version"):
        raise SelfPinValidationError("bootstrap manifest gateway versions must match the Skill lock version")
    if source.get("path") != SKILL_PATH or source.get("version_file") != "VERSION":
        raise SelfPinValidationError("Skill lock must reference the canonical Skill and VERSION paths")
    if source.get("repository_config") != CONFIG_PATH or source.get("repository_field") != "gateway_repository" or source.get("ref_field") != "gateway_ref":
        raise SelfPinValidationError("Skill lock repository/ref field mapping is not canonical")

    try:
        target_version = _git(root, "show", f"{target_sha}:VERSION")
        pinned_version = _git(root, "show", f"{pinned_sha}:VERSION")
        _git(root, "cat-file", "-e", f"{pinned_sha}:{SKILL_PATH}")
        _git(root, "cat-file", "-e", f"{target_sha}:{SKILL_PATH}")
    except SelfPinValidationError as exc:
        raise SelfPinValidationError(f"pinned or release source is incomplete: {exc}") from exc
    if target_version != str((root / "VERSION").read_text(encoding="utf-8").strip()):
        raise SelfPinValidationError("checked-out VERSION does not match the exact release target")
    if pinned_version != str(lock.get("version", "")):
        raise SelfPinValidationError(
            f"pinned commit VERSION {pinned_version!r} does not match Skill lock version {lock.get('version')!r}"
        )
    if expected_pin_version is not None and pinned_version != expected_pin_version:
        raise SelfPinValidationError("pinned commit VERSION does not match the latest published Release tag version")
    ancestor = subprocess.run(
        ["git", "-C", str(root), "merge-base", "--is-ancestor", pinned_sha, target_sha],
        capture_output=True, text=True, check=False, timeout=20,
    )
    if ancestor.returncode != 0:
        raise SelfPinValidationError("gateway_ref must be an ancestor of the exact release target")
    return {"repository": repository, "gateway_ref": pinned_sha, "version": str(lock["version"]), "target_sha": target_sha}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--target-sha", required=True)
    parser.add_argument("--repository", default="mojtaba-arvin/github-agent-gateway")
    parser.add_argument("--expected-pin-sha")
    parser.add_argument("--expected-pin-version")
    args = parser.parse_args()
    try:
        result = validate_self_pin(args.root, args.target_sha, args.repository, args.expected_pin_sha, args.expected_pin_version)
    except (OSError, SelfPinValidationError) as exc:
        print(f"self-pin validation failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
