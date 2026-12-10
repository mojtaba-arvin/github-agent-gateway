from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway.api_contract import MARKER, parse_request
from gateway.api_executor import execute


class DiscoveryError(RuntimeError):
    pass


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DiscoveryError("required portfolio configuration or source data is unavailable") from exc
    if not isinstance(value, dict):
        raise DiscoveryError("portfolio configuration must be a JSON object")
    return value


def _git_sha(path: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True, timeout=10,
    )
    sha = result.stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise DiscoveryError("OpenStrategist processor checkout is not an immutable commit")
    return sha


def run(args: argparse.Namespace) -> dict[str, Any]:
    config = _read_json(Path(args.config))
    if set(config) != {"schema_version", "owner", "target", "processor"} or config.get("schema_version") != 1:
        raise DiscoveryError("portfolio integration configuration has an unsupported shape")
    owner = config.get("owner") or {}
    target = config.get("target") or {}
    processor = config.get("processor") or {}
    owner_id = owner.get("github_user_id")
    owner_login = owner.get("login")
    target_repository = target.get("repository")
    target_repository_id = target.get("repository_id")
    if type(owner_id) is not int or owner_id <= 0 or not isinstance(owner_login, str):
        raise DiscoveryError("configured owner identity is invalid")
    if not isinstance(target_repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", target_repository):
        raise DiscoveryError("configured public destination repository is invalid")
    if type(target_repository_id) is not int or target_repository_id <= 0:
        raise DiscoveryError("configured destination repository ID is invalid")
    if target_repository.split("/", 1)[0].casefold() != owner_login.casefold():
        raise DiscoveryError("destination repository is not owned by the configured personal account")

    policy = _read_json(Path(args.gateway_policy))
    trusted_actors = policy.get("trusted_actor_ids")
    if not isinstance(trusted_actors, list) or owner_id not in trusted_actors:
        raise DiscoveryError("configured owner is not a trusted Gateway actor")
    if policy.get("owner", "").casefold() != owner_login.casefold():
        raise DiscoveryError("configured owner does not match the Gateway instance owner")

    token = os.environ.get("GH_APP_TOKEN", "")
    installation_id = os.environ.get("GATEWAY_INSTALLATION_ID", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    run_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    if not token or not installation_id.isdigit() or int(installation_id) <= 0:
        raise DiscoveryError("protected installation token context is unavailable")
    if not run_id.isdigit() or not run_attempt.isdigit():
        raise DiscoveryError("scheduled run identity is malformed")

    observation_id = f"portfolio-{run_id}-{run_attempt}"
    request_id = f"gateway-{run_id}-{run_attempt}"
    payload = {
        "schema_version": 1,
        "request_id": request_id,
        "operation": "rest.installation.repositories.list",
        "target": {"repository": target_repository},
        "params": {
            "owner_id": owner_id,
            "owner_login": owner_login,
            "observation_id": observation_id,
        },
    }
    request = parse_request(MARKER + "\n" + json.dumps(payload, separators=(",", ":")))
    result = execute(
        request,
        token,
        actor_id=owner_id,
        actor_login=owner_login,
        target_installation_id=int(installation_id),
    )
    if result.get("status") != "ok" or not isinstance(result.get("data"), dict):
        raise DiscoveryError("Gateway returned no complete public owner inventory")
    snapshot = result["data"]
    if (
        snapshot.get("complete") is not True
        or snapshot.get("pagination_exhausted") is not True
        or snapshot.get("owner") != {"github_user_id": owner_id, "login": owner_login}
    ):
        raise DiscoveryError("Gateway inventory did not prove complete owner identity and pagination")
    repositories = snapshot.get("repositories")
    if not isinstance(repositories, list) or not any(
        item.get("id") == target_repository_id
        and item.get("full_name", "").casefold() == target_repository.casefold()
        for item in repositories if isinstance(item, dict)
    ):
        raise DiscoveryError("configured destination repository was not present in the verified public inventory")
    for item in repositories:
        if (
            not isinstance(item, dict)
            or item.get("owner") != {"id": owner_id, "login": owner_login}
            or item.get("visibility") != "public"
            or item.get("private") is not False
            or type(item.get("archived")) is not bool
            or type(item.get("disabled")) is not bool
        ):
            raise DiscoveryError("Gateway output contains an unverified repository record")

    source_root = Path(args.source_root).resolve()
    destination_root = Path(args.destination_root).resolve()
    if not source_root.is_dir() or not destination_root.is_dir():
        raise DiscoveryError("OpenStrategist source or destination checkout is unavailable")
    processor_sha = _git_sha(source_root)
    policy_path = source_root / processor.get("policy_path", "")
    manifest_relative = processor.get("manifest_path")
    observations_relative = processor.get("observations_path")
    if not isinstance(manifest_relative, str) or not isinstance(observations_relative, str):
        raise DiscoveryError("OpenStrategist portfolio output paths are invalid")
    manifest_path = destination_root / manifest_relative
    observations_dir = destination_root / observations_relative
    observation_path = observations_dir / f"{observation_id}.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    observations_dir.mkdir(parents=True, exist_ok=True)

    snapshot_path = Path(args.snapshot_output).resolve()
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    manifest_output = snapshot_path.parent / "portfolio-manifest.json"
    observation_output = snapshot_path.parent / "portfolio-observation.json"
    command = [
        sys.executable, "-m", "scripts.portfolio",
        "--snapshot", str(snapshot_path),
        "--policy", str(policy_path),
        "--output", str(manifest_output),
        "--observation-output", str(observation_output),
    ]
    if manifest_path.exists():
        command.extend(["--existing-manifest", str(manifest_path)])
    completed = subprocess.run(
        command, cwd=source_root, check=False, capture_output=True, text=True, timeout=120,
    )
    if completed.returncode != 0:
        raise DiscoveryError("OpenStrategist portfolio reconciliation failed")
    manifest = _read_json(manifest_output)
    observation = _read_json(observation_output)

    try:
        from jsonschema import Draft202012Validator, FormatChecker
        manifest_schema = _read_json(source_root / "schemas/portfolio-manifest-v1.schema.json")
        observation_schema = _read_json(source_root / "schemas/portfolio-observation-v1.schema.json")
        Draft202012Validator(manifest_schema, format_checker=FormatChecker()).validate(manifest)
        Draft202012Validator(observation_schema, format_checker=FormatChecker()).validate(observation)
    except ImportError as exc:
        raise DiscoveryError("pinned JSON Schema validator is unavailable") from exc
    except Exception as exc:
        if type(exc).__module__.startswith("jsonschema"):
            raise DiscoveryError("OpenStrategist portfolio output failed schema validation") from exc
        raise

    # Only the sanitized public manifest and per-run observation are copied to the PR checkout.
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    observation_path.write_text(json.dumps(observation, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary = {
        "status": "complete",
        "observation_id": observation_id,
        "public_repository_count": len(repositories),
        "eligible_repository_count": sum(1 for item in manifest["repositories"] if item["eligible_for_collection"]),
        "inventory_state": manifest["inventory_state"],
        "manifest_sha256": observation["inventory"]["manifest_sha256"],
        "processor_sha": processor_sha,
        "manifest_path": manifest_relative,
        "observation_path": str(Path(observations_relative) / observation_path.name),
    }
    Path(args.summary_output).write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write(f"processor_sha={processor_sha}\n")
            output.write(f"observation_id={observation_id}\n")
    print(json.dumps({key: value for key, value in summary.items() if key not in {"manifest_path", "observation_path"}}, sort_keys=True))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Gateway-backed OpenStrategist public owner portfolio discovery cycle")
    parser.add_argument("--config", required=True)
    parser.add_argument("--gateway-policy", default=".github/control-plane-policy.json")
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--destination-root", required=True)
    parser.add_argument("--snapshot-output", required=True)
    parser.add_argument("--summary-output", required=True)
    args = parser.parse_args()
    try:
        run(args)
    except (DiscoveryError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        print(f"PORTFOLIO_DISCOVERY_FAILED: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
