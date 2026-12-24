#!/usr/bin/env python3
"""Read-only classifier for verified Bootstrap release impact on enrolled consumers."""
from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

from reconcile_bootstrap_compatibility import (
    BOOTSTRAP_REPOSITORY,
    GATEWAY_REPOSITORY,
    GitHub,
    ReconcileError,
    classify_release_impact,
    semver,
    verify_release,
)


def rollout_baseline(gh: GitHub) -> dict[str, str]:
    content, _ = gh.get_file(".github/bootstrap-consumer-rollout-state.json", "main")
    try:
        state = json.loads(content)
        baseline = state["baseline_release"]
        if state.get("schema_version") != 1 or not isinstance(baseline, dict):
            raise ValueError("unsupported rollout state schema")
        fields = (
            "version",
            "tag",
            "release_commit",
            "functional_source_commit",
            "descriptor_sha256",
            "release_manifest_sha256",
            "archive_sha256",
        )
        result = {field: baseline[field] for field in fields}
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise ReconcileError("Gateway consumer rollout baseline state is malformed") from error
    if result["tag"] != f"v{result['version']}":
        raise ReconcileError("Gateway consumer rollout baseline tag/version identity is inconsistent")
    semver(result["version"])
    for field in ("release_commit", "functional_source_commit"):
        if not isinstance(result[field], str) or not re.fullmatch(r"[0-9a-f]{40}", result[field]):
            raise ReconcileError(f"Gateway consumer rollout baseline {field} is malformed")
    for field in ("descriptor_sha256", "release_manifest_sha256", "archive_sha256"):
        if not isinstance(result[field], str) or not re.fullmatch(r"[0-9a-f]{64}", result[field]):
            raise ReconcileError(f"Gateway consumer rollout baseline {field} is malformed")
    return result


def classify_latest(gh: GitHub) -> dict[str, Any]:
    baseline_pin = rollout_baseline(gh)
    baseline_payload = gh.api(
        "GET",
        f"/repos/{BOOTSTRAP_REPOSITORY}/releases/tags/{baseline_pin['tag']}",
    )
    baseline = verify_release(gh, baseline_payload)
    if baseline is None:
        raise ReconcileError("Gateway consumer rollout baseline cannot be verified against its immutable release")
    for field in (
        "version",
        "tag",
        "release_commit",
        "functional_source_commit",
        "descriptor_sha256",
        "release_manifest_sha256",
        "archive_sha256",
    ):
        if baseline.get(field) != baseline_pin[field]:
            raise ReconcileError(f"Gateway consumer rollout baseline provenance mismatch: {field}")

    newer_payloads = []
    for release in gh.pages(f"/repos/{BOOTSTRAP_REPOSITORY}/releases"):
        if release.get("draft") or release.get("prerelease") or not release.get("published_at"):
            continue
        tag = release.get("tag_name", "")
        if not isinstance(tag, str) or not tag.startswith("v"):
            continue
        version = tag[1:]
        try:
            newer = semver(version) > semver(baseline_pin["version"])
        except ReconcileError:
            raise ReconcileError(f"Newer stable Bootstrap release has an unsupported tag: {tag}")
        if newer:
            newer_payloads.append(release)

    if not newer_payloads:
        return {
            "schema_version": 1,
            "classification": "NO_NEWER_VERIFIED_RELEASE",
            "consumer_update_required": False,
            "blocked": False,
            "baseline": {
                "version": baseline["version"],
                "tag": baseline["tag"],
                "release_commit": baseline["release_commit"],
                "functional_source_commit": baseline["functional_source_commit"],
                "descriptor_sha256": baseline["descriptor_sha256"],
                "release_manifest_sha256": baseline["release_manifest_sha256"],
                "archive_sha256": baseline["archive_sha256"],
            },
            "target": None,
            "changed_archive_paths": [],
            "managed_destination_paths": [],
            "migration_ids": [],
            "internal_changed_paths": [],
            "diagnostics": [],
        }

    verified = []
    for release in newer_payloads:
        result = verify_release(gh, release)
        if result is None:
            raise ReconcileError(
                f"Newer stable Bootstrap release {release.get('tag_name')} lacks verifiable descriptor/archive provenance"
            )
        verified.append(result)
    target = max(verified, key=lambda item: semver(item["version"]))
    result = classify_release_impact(baseline, target)
    result["gateway_repository"] = GATEWAY_REPOSITORY
    result["rollout_baseline_version"] = baseline_pin["version"]
    return result


def main() -> int:
    try:
        gh = GitHub(
            os.environ.get("BOOTSTRAP_GITHUB_TOKEN", ""),
            os.environ.get("GATEWAY_GITHUB_TOKEN", ""),
        )
        result = classify_latest(gh)
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        if len(encoded.encode("utf-8")) > 800_000:
            raise ReconcileError("release impact result exceeds the bounded output size")
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as handle:
                handle.write("classification_json=" + encoded + "\n")
                handle.write("classification=" + result["classification"] + "\n")
                handle.write("consumer_update_required=" + str(result["consumer_update_required"]).lower() + "\n")
                handle.write("source_commit=" + (result.get("target") or {}).get("release_commit", "") + "\n")
                handle.write("target_version=" + (result.get("target") or {}).get("version", "") + "\n")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write("## Bootstrap release impact classification\n\n")
                handle.write(f"- Classification: **{result['classification']}**\n")
                handle.write(f"- Consumer update required: {result['consumer_update_required']}\n")
                if result.get("baseline"):
                    handle.write(f"- Accepted baseline: {result['baseline']['tag']}\n")
                if result.get("target"):
                    handle.write(f"- Target release: {result['target']['tag']}\n")
                handle.write(f"- Changed archive paths: {len(result['changed_archive_paths'])}\n")
                handle.write(f"- Managed destination paths: {len(result['managed_destination_paths'])}\n")
                handle.write(f"- Registered migrations: {', '.join(result['migration_ids']) or 'none'}\n")
                handle.write(f"- Unsafe diagnostics: {len(result['diagnostics'])}\n")
        print(encoded)
        return 0
    except (ReconcileError, OSError, ValueError, TypeError) as error:
        print(f"Bootstrap release impact classification failed closed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
