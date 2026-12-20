#!/usr/bin/env python3
"""Download bounded sanitized usage and queue-candidate artifacts with gh."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

MAX_ARTIFACTS = 100
MAX_ARTIFACT_PAGES = 10
ARTIFACT_PAGE_SIZE = 100
MAX_ARTIFACT_BYTES = 1_000_000
MAX_TOTAL_BYTES = 50_000_000
REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
USAGE_ARTIFACT_PREFIX = "gateway-api-usage-"
CANDIDATE_ARTIFACT_PREFIX = "gateway-admission-candidates-"


def _gh(args: list[str]) -> str:
    result = subprocess.run(
        ["gh", *args],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    return result.stdout


def _list_usage_artifacts(
    repository: str, candidate_artifact_id: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not REPOSITORY_PATTERN.fullmatch(repository):
        raise ValueError("repository identity is invalid")
    if candidate_artifact_id is not None and (
        type(candidate_artifact_id) is not int or candidate_artifact_id <= 0
    ):
        raise ValueError("candidate artifact ID must be a positive integer")
    selected: list[dict[str, Any]] = []
    pages_scanned = 0
    inventory_truncated = False
    latest_candidate_found = False
    for page in range(1, MAX_ARTIFACT_PAGES + 1):
        payload = json.loads(_gh([
            "api",
            f"repos/{repository}/actions/artifacts?per_page={ARTIFACT_PAGE_SIZE}&page={page}",
        ]))
        page_artifacts = payload.get("artifacts") if isinstance(payload, dict) else None
        if not isinstance(page_artifacts, list):
            raise ValueError("Actions artifact inventory is malformed")
        pages_scanned = page
        for item in page_artifacts:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            run = item.get("workflow_run") or {}
            size = item.get("size_in_bytes")
            artifact_id = item.get("id")
            run_id = run.get("id") if isinstance(run, dict) else None
            created_at = item.get("created_at")
            if not isinstance(name, str):
                continue
            if name.startswith(USAGE_ARTIFACT_PREFIX):
                kind = "usage"
            elif name.startswith(CANDIDATE_ARTIFACT_PREFIX):
                kind = "candidate"
            else:
                continue
            if (
                item.get("expired") is not False
                or type(size) is not int or size < 0 or size > MAX_ARTIFACT_BYTES
                or type(artifact_id) is not int or artifact_id <= 0
                or type(run_id) is not int or run_id <= 0
                or not isinstance(created_at, str)
            ):
                continue
            selected.append({
                "kind": kind,
                "artifact_id": artifact_id,
                "artifact_name": name,
                "workflow_run_id": run_id,
                "created_at": created_at,
                "size_in_bytes": size,
            })
        usage_count = sum(1 for item in selected if item["kind"] == "usage")
        latest_candidate_found = any(item["kind"] == "candidate" for item in selected)
        if usage_count >= MAX_ARTIFACTS or (
            usage_count >= MAX_ARTIFACTS - 1 and latest_candidate_found
        ):
            inventory_truncated = len(page_artifacts) == ARTIFACT_PAGE_SIZE
            break
        if len(page_artifacts) < ARTIFACT_PAGE_SIZE:
            break
        if page == MAX_ARTIFACT_PAGES:
            inventory_truncated = True

    usage_artifacts = sorted(
        (item for item in selected if item["kind"] == "usage"),
        key=lambda item: (item["created_at"], item["artifact_id"]),
        reverse=True,
    )
    candidate_artifacts = sorted(
        (item for item in selected if item["kind"] == "candidate"),
        key=lambda item: (item["created_at"], item["artifact_id"]),
        reverse=True,
    )
    selected_candidate = None
    if candidate_artifact_id is not None:
        selected_candidate = next(
            (item for item in candidate_artifacts if item["artifact_id"] == candidate_artifact_id),
            None,
        )
        if selected_candidate is None:
            raise ValueError("requested candidate artifact ID is not in the bounded unexpired candidate inventory")
    elif candidate_artifacts:
        selected_candidate = candidate_artifacts[0]
    selected = usage_artifacts[:MAX_ARTIFACTS - (1 if selected_candidate else 0)]
    if selected_candidate is not None:
        selected.append(selected_candidate)
    total_size = 0
    bounded = []
    for item in selected:
        if total_size + item["size_in_bytes"] > MAX_TOTAL_BYTES:
            continue
        total_size += item["size_in_bytes"]
        bounded.append(item)
    return bounded, {
        "inventory_pages_scanned": pages_scanned,
        "inventory_truncated": inventory_truncated,
    }


def list_usage_artifacts(
    repository: str, candidate_artifact_id: int | None = None,
) -> list[dict[str, Any]]:
    """Return a bounded inventory, optionally pinning one exact candidate artifact."""
    return _list_usage_artifacts(repository, candidate_artifact_id)[0]


def download_usage_artifacts(
    repository: str, output_dir: Path, candidate_artifact_id: int | None = None,
) -> dict[str, Any]:
    artifacts, inventory = _list_usage_artifacts(repository, candidate_artifact_id)
    output_dir.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(output_dir / "usage", ignore_errors=True)
    shutil.rmtree(output_dir / "candidates", ignore_errors=True)
    usage_artifacts = [item for item in artifacts if item["kind"] == "usage"]
    candidate_artifacts = [item for item in artifacts if item["kind"] == "candidate"]
    selected = usage_artifacts + candidate_artifacts[:1]
    manifest = []
    latest_candidate_downloaded = False
    for item in selected:
        destination = output_dir / item["kind"] / str(item["artifact_id"])
        if destination.exists():
            shutil.rmtree(destination)
        destination.mkdir(parents=True, exist_ok=True)
        expected_file = "gateway-api-usage.json" if item["kind"] == "usage" else "gateway-admission-candidates.json"
        try:
            _gh([
                "run", "download", str(item["workflow_run_id"]),
                "--repo", repository,
                "--name", item["artifact_name"],
                "--dir", str(destination),
            ])
            files = list(destination.rglob(expected_file))
            if len(files) != 1 or files[0].stat().st_size > MAX_ARTIFACT_BYTES:
                raise ValueError("downloaded artifact did not contain one bounded expected file")
            if item["kind"] == "candidate":
                latest_path = output_dir / "candidates" / "latest.json"
                latest_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(files[0], latest_path)
                latest_candidate_downloaded = True
            manifest.append({
                **{key: value for key, value in item.items() if key != "artifact_name"},
                "downloaded": True,
            })
        except (subprocess.CalledProcessError, OSError, ValueError):
            shutil.rmtree(destination, ignore_errors=True)
            manifest.append({
                **{key: value for key, value in item.items() if key != "artifact_name"},
                "downloaded": False,
            })
    usage_downloaded = sum(1 for item in manifest if item["kind"] == "usage" and item["downloaded"])
    return {
        "schema_version": 1,
        "artifacts_considered": len(artifacts),
        **inventory,
        "usage_artifacts_downloaded": usage_downloaded,
        "candidate_artifact_downloaded": latest_candidate_downloaded,
        "artifacts": manifest,
    }

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"), required=False)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--candidate-artifact-id", type=int)
    args = parser.parse_args(argv)
    if not os.environ.get("GH_TOKEN"):
        parser.error("GH_TOKEN is required for Actions artifact access")
    if not args.repository:
        parser.error("--repository or GITHUB_REPOSITORY is required")
    result = download_usage_artifacts(args.repository, args.output_dir, args.candidate_artifact_id)
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(
        json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(
        f"Downloaded {result['usage_artifacts_downloaded']} usage artifacts; "
        f"latest candidate downloaded={str(result['candidate_artifact_downloaded']).lower()}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
