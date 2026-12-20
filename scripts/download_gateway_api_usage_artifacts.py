#!/usr/bin/env python3
"""Download a bounded set of sanitized Gateway API-usage artifacts with gh."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import shutil
from pathlib import Path
from typing import Any

MAX_ARTIFACTS = 100
MAX_ARTIFACT_BYTES = 1_000_000
MAX_TOTAL_BYTES = 50_000_000
REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ARTIFACT_PREFIX = "gateway-api-usage-"


def _gh(args: list[str]) -> str:
    result = subprocess.run(
        ["gh", *args],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    return result.stdout


def list_usage_artifacts(repository: str) -> list[dict[str, Any]]:
    if not REPOSITORY_PATTERN.fullmatch(repository):
        raise ValueError("repository identity is invalid")
    payload = json.loads(_gh([
        "api",
        f"repos/{repository}/actions/artifacts?per_page=100",
    ]))
    artifacts = payload.get("artifacts") if isinstance(payload, dict) else None
    if not isinstance(artifacts, list):
        raise ValueError("Actions artifact inventory is malformed")
    selected = []
    for item in artifacts:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        run = item.get("workflow_run") or {}
        size = item.get("size_in_bytes")
        artifact_id = item.get("id")
        run_id = run.get("id") if isinstance(run, dict) else None
        created_at = item.get("created_at")
        if (
            not isinstance(name, str) or not name.startswith(ARTIFACT_PREFIX)
            or item.get("expired") is not False
            or type(size) is not int or size < 0 or size > MAX_ARTIFACT_BYTES
            or type(artifact_id) is not int or artifact_id <= 0
            or type(run_id) is not int or run_id <= 0
            or not isinstance(created_at, str)
        ):
            continue
        selected.append({
            "artifact_id": artifact_id,
            "artifact_name": name,
            "workflow_run_id": run_id,
            "created_at": created_at,
            "size_in_bytes": size,
        })
    selected.sort(
        key=lambda item: (item["created_at"], item["artifact_id"]),
        reverse=True,
    )
    if len(selected) > MAX_ARTIFACTS:
        selected = selected[:MAX_ARTIFACTS]
    total_size = 0
    bounded = []
    for item in selected:
        if total_size + item["size_in_bytes"] > MAX_TOTAL_BYTES:
            continue
        total_size += item["size_in_bytes"]
        bounded.append(item)
    return bounded


def download_usage_artifacts(repository: str, output_dir: Path) -> dict[str, Any]:
    artifacts = list_usage_artifacts(repository)
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    for item in artifacts:
        destination = output_dir / str(item["artifact_id"])
        if destination.exists():
            shutil.rmtree(destination)
        destination.mkdir(parents=True, exist_ok=True)
        try:
            _gh([
                "run", "download", str(item["workflow_run_id"]),
                "--repo", repository,
                "--name", item["artifact_name"],
                "--dir", str(destination),
            ])
            files = list(destination.rglob("gateway-api-usage.json"))
            if len(files) != 1 or files[0].stat().st_size > MAX_ARTIFACT_BYTES:
                raise ValueError("downloaded artifact did not contain one bounded usage file")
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
    return {
        "schema_version": 1,
        "artifacts_considered": len(artifacts),
        "artifacts_downloaded": sum(1 for item in manifest if item["downloaded"]),
        "artifacts": manifest,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"), required=False)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    args = parser.parse_args(argv)
    if not os.environ.get("GH_TOKEN"):
        parser.error("GH_TOKEN is required for Actions artifact access")
    if not args.repository:
        parser.error("--repository or GITHUB_REPOSITORY is required")
    result = download_usage_artifacts(args.repository, args.output_dir)
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(
        json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(
        f"Downloaded {result['artifacts_downloaded']}/{result['artifacts_considered']} "
        "sanitized API-usage artifacts."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
