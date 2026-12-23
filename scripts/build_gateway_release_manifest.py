#!/usr/bin/env python3
"""Build a provenance manifest for the tag-bound Gateway product release workflow."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Mapping

ARTIFACT_NAME = "gateway-product-release"
MANIFEST_NAME = "gateway-release-manifest.json"
WORKFLOW_PATH = ".github/workflows/gateway-product-release.yml"


class ManifestValidationError(ValueError):
    """Raised when release provenance inputs do not describe one exact release."""


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def build_manifest(
    *,
    root: Path,
    tag: str,
    target_sha: str,
    release_notes_path: Path,
    workflow_run_id: int,
    workflow_run_attempt: int,
    environ: Mapping[str, str] | None = None,
) -> dict[str, object]:
    root = Path(root)
    release_notes_path = Path(release_notes_path)
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version):
        raise ManifestValidationError("VERSION must be a publishable SemVer value")
    if tag != f"v{version}":
        raise ManifestValidationError("tag must exactly match vVERSION")
    if not re.fullmatch(r"[0-9a-f]{40}", target_sha):
        raise ManifestValidationError("target SHA must be a full lowercase commit SHA")
    if workflow_run_id <= 0 or workflow_run_attempt <= 0:
        raise ManifestValidationError("workflow run ID and attempt must be positive integers")

    env = os.environ if environ is None else environ
    expected_context = {
        "GITHUB_REF": f"refs/tags/{tag}",
        "GITHUB_SHA": target_sha,
        "GITHUB_RUN_ID": str(workflow_run_id),
        "GITHUB_RUN_ATTEMPT": str(workflow_run_attempt),
        "GITHUB_REPOSITORY": "mojtaba-arvin/github-agent-gateway",
    }
    for key, expected in expected_context.items():
        actual = env.get(key)
        if actual is not None and actual != expected:
            raise ManifestValidationError(f"{key} does not match the requested release context")

    try:
        gateway_config = json.loads((root / ".github/agent-gateway.json").read_text(encoding="utf-8"))
        skill_lock = json.loads((root / ".github/agent-gateway-skill.json").read_text(encoding="utf-8"))
        bootstrap_manifest = json.loads((root / "bootstrap-manifest.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ManifestValidationError("self-consumer pin metadata is unreadable: " + str(exc)) from exc
    if gateway_config.get("gateway_ref") != skill_lock.get("source", {}).get("ref"):
        raise ManifestValidationError("gateway_ref and Skill lock source.ref must be identical")
    if gateway_config.get("gateway_skill_version") != skill_lock.get("version"):
        raise ManifestValidationError("gateway_skill_version and Skill lock version must be identical")
    desired_gateway = bootstrap_manifest.get("desired_state", {}).get("components", {}).get("github-agent-gateway", {})
    if bootstrap_manifest.get("gateway", {}).get("commit") != gateway_config.get("gateway_ref") or desired_gateway.get("commit") != gateway_config.get("gateway_ref"):
        raise ManifestValidationError("bootstrap manifest commits must match the immutable self-consumer pin")
    if bootstrap_manifest.get("gateway", {}).get("skill_version") != skill_lock.get("version") or desired_gateway.get("version") != skill_lock.get("version"):
        raise ManifestValidationError("bootstrap manifest versions must match the Skill lock version")
    previous_tag = env.get("GATEWAY_PREVIOUS_RELEASE_TAG")
    previous_sha = env.get("GATEWAY_PREVIOUS_RELEASE_SHA")
    if bool(previous_tag) != bool(previous_sha):
        raise ManifestValidationError("previous Release tag and target SHA must be supplied together")
    if previous_sha and gateway_config.get("gateway_ref") != previous_sha:
        raise ManifestValidationError("self-pin does not match the previous Release target recorded in provenance")
    if previous_tag and skill_lock.get("version") != previous_tag.removeprefix("v"):
        raise ManifestValidationError("self-pin version does not match the previous Release tag recorded in provenance")

    changelog_bytes = (root / "CHANGELOG.md").read_bytes()
    notes_bytes = release_notes_path.read_bytes()
    changelog_text = changelog_bytes.decode("utf-8")
    notes_text = notes_bytes.decode("utf-8")
    heading_match = re.search(
        rf"(?m)^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}$",
        changelog_text,
    )
    if heading_match is None:
        raise ManifestValidationError("CHANGELOG.md has no dated heading for VERSION")
    heading = heading_match.group(0)
    if not notes_text.strip() or heading not in notes_text:
        raise ManifestValidationError("release notes must contain the exact dated changelog heading")

    return {
        "artifact_name": ARTIFACT_NAME,
        "artifact_file": MANIFEST_NAME,
        "changelog_heading": heading,
        "changelog_sha256": _sha256(changelog_bytes),
        "product": "github-agent-gateway",
        "release_notes_sha256": _sha256(notes_bytes),
        "schema_version": 1,
        "tag": tag,
        "target_sha": target_sha,
        "validation_status": "passed",
        "validation_steps": ["tag-target", "version-changelog", "self-pin-consistency", "full-test-suite"],
        "self_pin": {
            "gateway_ref": gateway_config["gateway_ref"],
            "version": skill_lock["version"],
            "previous_release_tag": previous_tag,
            "previous_release_target_sha": previous_sha,
        },
        "version": version,
        "workflow_path": WORKFLOW_PATH,
        "workflow_run_attempt": workflow_run_attempt,
        "workflow_run_id": workflow_run_id,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--target-sha", required=True)
    parser.add_argument("--release-notes", type=Path, required=True)
    parser.add_argument("--workflow-run-id", type=int, required=True)
    parser.add_argument("--workflow-run-attempt", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        manifest = build_manifest(
            root=args.root,
            tag=args.tag,
            target_sha=args.target_sha,
            release_notes_path=args.release_notes,
            workflow_run_id=args.workflow_run_id,
            workflow_run_attempt=args.workflow_run_attempt,
        )
    except (OSError, UnicodeError, ManifestValidationError) as exc:
        parser.exit(2, f"error: {exc}\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
