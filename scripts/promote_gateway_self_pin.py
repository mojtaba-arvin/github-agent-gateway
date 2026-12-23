#!/usr/bin/env python3
"""Prepare an idempotent self-consumer pin promotion for a published Gateway release."""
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


class PromotionError(ValueError):
    """Raised when a release cannot safely promote the self-consumer pin."""


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False, timeout=20)
    if result.returncode:
        raise PromotionError("git command failed: " + (result.stderr or result.stdout).strip())
    return result.stdout.strip()


def promote_self_pin(root: Path, target_sha: str, version: str, repository: str) -> bool:
    root = Path(root)
    if not SHA_RE.fullmatch(target_sha):
        raise PromotionError("release target must be a full lowercase 40-character SHA")
    try:
        config_path = root / CONFIG_PATH
        lock_path = root / LOCK_PATH
        config = json.loads(config_path.read_text(encoding="utf-8"))
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        manifest_path = root / "bootstrap-manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PromotionError(f"cannot read self-consumer config/lock: {exc}") from exc
    source = lock.get("source") if isinstance(lock, dict) else None
    if not isinstance(config, dict) or not isinstance(source, dict) or not isinstance(manifest, dict):
        raise PromotionError("self-consumer config, lock, and bootstrap manifest must be JSON objects")
    if config.get("gateway_repository") != repository:
        raise PromotionError("gateway_repository does not match the release repository")
    if source.get("repository_config") != CONFIG_PATH or source.get("repository_field") != "gateway_repository" or source.get("ref_field") != "gateway_ref":
        raise PromotionError("Skill lock repository/ref field mapping is not canonical")
    if source.get("path") != SKILL_PATH or source.get("version_file") != "VERSION":
        raise PromotionError("Skill lock must reference the canonical Skill and VERSION paths")

    try:
        target_version = _git(root, "show", f"{target_sha}:VERSION")
        _git(root, "cat-file", "-e", f"{target_sha}:{SKILL_PATH}")
    except PromotionError as exc:
        raise PromotionError("release target is not a complete Gateway source commit: " + str(exc)) from exc
    if target_version != version:
        raise PromotionError("release target VERSION does not match requested version")

    desired_gateway = manifest.get("desired_state", {}).get("components", {}).get("github-agent-gateway")
    gateway_manifest = manifest.get("gateway")
    if not isinstance(gateway_manifest, dict) or not isinstance(desired_gateway, dict):
        raise PromotionError("bootstrap manifest must contain gateway and desired-state records")
    if gateway_manifest.get("repository") != repository or desired_gateway.get("repository") != repository:
        raise PromotionError("bootstrap manifest repository identity does not match the release repository")

    config["gateway_ref"] = target_sha
    config["gateway_skill_version"] = version
    source["ref"] = target_sha
    lock["version"] = version
    gateway_manifest["commit"] = target_sha
    gateway_manifest["skill_version"] = version
    desired_gateway["commit"] = target_sha
    desired_gateway["version"] = version
    new_config = json.dumps(config, indent=2) + "\n"
    new_lock = json.dumps(lock, indent=2) + "\n"
    new_manifest = json.dumps(manifest, indent=2) + "\n"
    changed = (
        config_path.read_text(encoding="utf-8") != new_config
        or lock_path.read_text(encoding="utf-8") != new_lock
        or manifest_path.read_text(encoding="utf-8") != new_manifest
    )
    if changed:
        config_path.write_text(new_config, encoding="utf-8")
        lock_path.write_text(new_lock, encoding="utf-8")
        manifest_path.write_text(new_manifest, encoding="utf-8")
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--target-sha", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--repository", default="mojtaba-arvin/github-agent-gateway")
    args = parser.parse_args()
    try:
        changed = promote_self_pin(args.root, args.target_sha, args.version, args.repository)
    except (OSError, PromotionError) as exc:
        print(f"self-pin promotion failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"changed": changed, "gateway_ref": args.target_sha, "version": args.version}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
