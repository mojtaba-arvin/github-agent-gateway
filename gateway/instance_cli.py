"""Read-only CLI for Gateway instance discovery and Bootstrap qualification."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .instance import build_bootstrap_child_result, discover_gateway_instance


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Operator-supplied Gateway instance JSON")
    parser.add_argument("--target-repository", required=True, help="Exact target owner/repository")
    parser.add_argument("--required-permissions-json", default="{}", help="Minimum App permissions required by this adoption")
    parser.add_argument("--bootstrap-child-files-json", help="JSON array of the exact Gateway-owned child file entries; emits BOOTSTRAP_CHILD v1")
    args = parser.parse_args(argv)
    try:
        config = json.loads(Path(args.config).read_text(encoding="utf-8"))
        permissions = json.loads(args.required_permissions_json)
        if not isinstance(permissions, dict):
            raise ValueError("required permissions must be a JSON object")
        app_id = int(os.environ.get("GATEWAY_APP_ID", ""))
        installation_id = int(os.environ.get("GATEWAY_INSTALLATION_ID", ""))
        if app_id <= 0 or installation_id <= 0:
            raise ValueError("GATEWAY_APP_ID and GATEWAY_INSTALLATION_ID must be positive values from the protected token-mint step")
        result = discover_gateway_instance(
            config,
            args.target_repository,
            gateway_token=os.environ.get("GATEWAY_DISCOVERY_TOKEN") or os.environ.get("GH_TOKEN"),
            target_app_token=os.environ.get("GATEWAY_TARGET_APP_TOKEN") or os.environ.get("GH_APP_TOKEN"),
            required_permissions=permissions,
            target_app_id=app_id,
            target_installation_id=installation_id,
        )
        if args.bootstrap_child_files_json:
            child_files = json.loads(Path(args.bootstrap_child_files_json).read_text(encoding="utf-8"))
            result = build_bootstrap_child_result(result, child_files)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0 if result.get("qualified") is True else 2
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        print(json.dumps({
            "qualified": False,
            "status": "GATEWAY_INSTANCE_UNCONFIGURED",
            "stage": "operator_configuration",
            "message": str(exc)[:240],
        }, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
