"""Resolve Task-v1's canonical or runner-temporary policy input safely."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Sequence


RUNTIME_POLICY_NAME = "agent-policy.runtime.json"


def _regular_file(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{label} must be a regular, non-symlink file")


def sha256_file(path: Path) -> str:
    _regular_file(path, "policy file")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capture_canonical_policy(path: str | Path) -> str:
    """Capture the immutable canonical policy identity before overlay creation."""
    canonical = Path(path)
    return sha256_file(canonical)


def resolve_policy_path(
    canonical_path: str | Path,
    runner_temp: str | Path,
    expected_canonical_sha256: str,
) -> str:
    """Use only the exact runner-temp overlay, and fail if canonical policy changed."""
    canonical = Path(canonical_path)
    actual_sha256 = sha256_file(canonical)
    if actual_sha256 != expected_canonical_sha256:
        raise ValueError("canonical Task-v1 policy changed during validation")

    temp_root = Path(runner_temp)
    if not temp_root.is_dir() or temp_root.is_symlink():
        raise ValueError("runner temporary directory must be a real directory")
    temp_root = temp_root.resolve(strict=True)
    runtime = temp_root / RUNTIME_POLICY_NAME

    if runtime.is_symlink():
        raise ValueError("runtime Task-v1 policy must not be a symlink")
    if not runtime.exists():
        return str(canonical.resolve(strict=True))
    _regular_file(runtime, "runtime Task-v1 policy")
    resolved_runtime = runtime.resolve(strict=True)
    if resolved_runtime.parent != temp_root:
        raise ValueError("runtime Task-v1 policy must be directly under RUNNER_TEMP")
    try:
        payload = json.loads(resolved_runtime.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("runtime Task-v1 policy must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("runtime Task-v1 policy must be a JSON object")
    return str(resolved_runtime)


def _write_output(name: str, value: str) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        raise RuntimeError("GITHUB_OUTPUT is required")
    with open(output_path, "a", encoding="utf-8") as output:
        output.write(f"{name}={value}\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture")
    capture.add_argument("--canonical", required=True)
    resolve = commands.add_parser("resolve")
    resolve.add_argument("--canonical", required=True)
    resolve.add_argument("--runner-temp", required=True)
    resolve.add_argument("--expected-sha", required=True)
    args = parser.parse_args(argv)

    if args.command == "capture":
        value = capture_canonical_policy(args.canonical)
        _write_output("sha256", value)
        print("Captured canonical Task-v1 policy digest.")
        return 0

    value = resolve_policy_path(args.canonical, args.runner_temp, args.expected_sha)
    _write_output("path", value)
    print("Resolved Task-v1 policy input without modifying the canonical policy.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
