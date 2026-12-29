#!/usr/bin/env python3
"""Read-only classifier for verified Bootstrap release impact on enrolled consumers."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reconcile_bootstrap_compatibility import (
    GATEWAY_REPOSITORY,
    GitHub,
    ReconcileError,
    classify_release_impact,
    discover,
    semver,
)
from bootstrap_consumer_rollout_report import REPORT_FILENAME, write_failure_report
from gateway.api_contract import BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS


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


def classify_latest(
    gh: GitHub,
    *,
    preview_source_commit: str = "",
    mode: str = "preview",
) -> dict[str, Any]:
    preview_source_commit = (
        preview_source_commit.strip()
        if isinstance(preview_source_commit, str)
        else ""
    )
    # Reject an unsafe override before release discovery or archive analysis.
    # This keeps preview-only pins from reaching the Apply path and makes the
    # source boundary independently testable without release fixtures.
    if preview_source_commit:
        if mode != "preview":
            raise ReconcileError("A preview-only Bootstrap source override cannot authorize Apply")
        if (
            not re.fullmatch(r"[0-9a-f]{40}", preview_source_commit)
            or preview_source_commit not in BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS
        ):
            raise ReconcileError("Bootstrap preview source commit is not an approved immutable Gateway pin")

    baseline_pin = rollout_baseline(gh)
    verified_releases = discover(gh)
    baseline = next(
        (release for release in verified_releases if release.get("tag") == baseline_pin["tag"]),
        None,
    )
    if baseline is None:
        raise ReconcileError(
            "Gateway consumer rollout baseline cannot be verified against its immutable release"
        )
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

    discovery_diagnostics = baseline.get("skipped_release_diagnostics", [])
    newer = [
        release for release in verified_releases
        if semver(release["version"]) > semver(baseline_pin["version"])
    ]
    if not newer:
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
            "release_discovery_diagnostics": discovery_diagnostics,
        }

    target = max(newer, key=lambda item: semver(item["version"]))
    if preview_source_commit:
        preview_version, _ = gh.get_bootstrap_file("VERSION", preview_source_commit)
        preview_version = preview_version.strip()
        if preview_version != target["version"]:
            raise ReconcileError("Bootstrap preview source version does not match the verified release version")

    result = classify_release_impact(baseline, target)
    result["gateway_repository"] = GATEWAY_REPOSITORY
    result["rollout_baseline_version"] = baseline_pin["version"]
    result["release_discovery_diagnostics"] = target.get(
        "skipped_release_diagnostics", discovery_diagnostics
    )
    if preview_source_commit:
        result["preview_source_commit"] = preview_source_commit
        result["preview_source_version"] = preview_version
    return result

def write_release_discovery_summary(result: dict[str, Any]) -> None:
    diagnostics = result.get("release_discovery_diagnostics", [])
    if not diagnostics:
        return
    lines = [
        "### Superseded invalid Bootstrap releases skipped",
        "",
        "These releases were rejected because a strictly newer stable release passed full provenance verification:",
    ]
    for item in diagnostics:
        tag = item.get("tag") or "unknown tag"
        version = item.get("version") or "unorderable"
        reason = " ".join(str(item.get("error") or "release failed qualification").split())
        lines.append(f"- **{tag}** (version **{version}**): {reason}")
    rendered = "\n".join(lines) + "\n"
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write(rendered)
        except OSError as error:
            print(f"Could not append release-discovery diagnostics to the workflow summary: {error}", file=sys.stderr)


def main() -> int:
    try:
        gh = GitHub(
            os.environ.get("BOOTSTRAP_GITHUB_TOKEN", ""),
            os.environ.get("GATEWAY_GITHUB_TOKEN", ""),
        )
        preview_source_commit = os.environ.get("BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMIT", "").strip()
        mode = os.environ.get("BOOTSTRAP_REPORT_MODE", "preview").strip().lower()
        result = classify_latest(gh, preview_source_commit=preview_source_commit, mode=mode)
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
                handle.write("preview_source_commit=" + result.get("preview_source_commit", "") + "\n")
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
                if result.get("preview_source_commit"):
                    handle.write(
                        f"- Read-only Preview source override: {result['preview_source_commit']} "
                        f"(Bootstrap version {result['preview_source_version']})\\n"
                    )
                handle.write(f"- Changed archive paths: {len(result['changed_archive_paths'])}\n")
                handle.write(f"- Managed destination paths: {len(result['managed_destination_paths'])}\n")
                handle.write(f"- Registered migrations: {', '.join(result['migration_ids']) or 'none'}\n")
                handle.write(f"- Unsafe diagnostics: {len(result['diagnostics'])}\n")
        write_release_discovery_summary(result)
        print(encoded)
        return 0
    except (ReconcileError, OSError, ValueError, TypeError) as error:
        report_dir = os.environ.get("BOOTSTRAP_REPORT_DIR", "")
        if report_dir:
            try:
                detail = str(error).lower()
                if any(marker in detail for marker in ("http 502", "http 503", "http 504", "temporarily unavailable", "timed out", "backend.max_conn")):
                    category = "GITHUB_API_TRANSIENT"
                    summary = "Transient GitHub API response prevented immutable release baseline verification"
                elif "429" in detail or "rate limit" in detail:
                    category = "GITHUB_API_RATE_LIMIT"
                    summary = "GitHub API rate limiting prevented immutable release baseline verification"
                else:
                    category = "CLASSIFICATION_FAILED"
                    summary = "Bootstrap release impact classification failed before consumer inventory completed"
                diagnostic = (
                    f"classification:{type(error).__name__}: "
                    "BOOTSTRAP_RELEASE_IMPACT_CLASSIFICATION_FAILED | "
                    f"category={category} | reported_stage=classification | summary={summary}"
                )
                write_failure_report(
                    Path(report_dir) / REPORT_FILENAME,
                    request_id=os.environ.get("BOOTSTRAP_REPORT_REQUEST_ID", ""),
                    run_id=os.environ.get("GITHUB_RUN_ID", ""),
                    run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", ""),
                    mode=os.environ.get("BOOTSTRAP_REPORT_MODE", "preview"),
                    scope_expanded=os.environ.get("BOOTSTRAP_REPORT_SCOPE_EXPANDED", "false").lower() == "true",
                    diagnostic=diagnostic,
                    stage="classification",
                )
                print("Privacy-safe classification failure report written.", file=sys.stderr)
            except Exception as report_error:
                print(
                    f"Privacy-safe classification failure report could not be written: {type(report_error).__name__}",
                    file=sys.stderr,
                )
        print(f"Bootstrap release impact classification failed closed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
