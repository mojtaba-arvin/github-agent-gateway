#!/usr/bin/env python3
"""Read-only classifier for verified Bootstrap release impact on enrolled consumers."""
from __future__ import annotations

import json
import os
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


def accepted_release(gh: GitHub) -> tuple[str, str, str]:
    content, _ = gh.get_file("docs/reference/gateway/github-app-capabilities.json", "main")
    try:
        catalog = json.loads(content)
        capability = next(item for item in catalog["capabilities"] if item.get("id") == "GH-021")
        template = capability["parameters"]["template_update"]
        version = template["release_version"]
        tag = template["release_tag"]
        commit = template["release_commit"]
    except (json.JSONDecodeError, KeyError, StopIteration, TypeError) as error:
        raise ReconcileError("Gateway GH-021 accepted Bootstrap release pin is malformed") from error
    if tag != f"v{version}" or not isinstance(commit, str) or len(commit) != 40:
        raise ReconcileError("Gateway GH-021 accepted Bootstrap release identity is inconsistent")
    semver(version)
    return version, tag, commit


def classify_latest(gh: GitHub) -> dict[str, Any]:
    accepted_version, accepted_tag, accepted_commit = accepted_release(gh)
    baseline_payload = gh.api(
        "GET",
        f"/repos/{BOOTSTRAP_REPOSITORY}/releases/tags/{accepted_tag}",
    )
    baseline = verify_release(gh, baseline_payload)
    if baseline is None or baseline.get("release_commit") != accepted_commit:
        raise ReconcileError("Gateway's accepted Bootstrap baseline cannot be verified against its immutable release pin")

    newer_payloads = []
    for release in gh.pages(f"/repos/{BOOTSTRAP_REPOSITORY}/releases"):
        if release.get("draft") or release.get("prerelease") or not release.get("published_at"):
            continue
        tag = release.get("tag_name", "")
        if not isinstance(tag, str) or not tag.startswith("v"):
            continue
        version = tag[1:]
        try:
            newer = semver(version) > semver(accepted_version)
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
            "baseline": {"version": accepted_version, "tag": accepted_tag, "release_commit": accepted_commit},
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
    result["accepted_bootstrap_version"] = accepted_version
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
