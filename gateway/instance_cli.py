"""Read-only CLI for Gateway instance discovery and Bootstrap qualification."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .instance import discover_gateway_instance


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Operator-supplied Gateway instance JSON")
    parser.add_argument("--target-repository", required=True, help="Exact target owner/repository")
    parser.add_argument("--required-permissions-json", default="{}", help="Minimum App permissions required by this adoption")
    args = parser.parse_args(argv)
    try:
        config = json.loads(Path(args.config).read_text(encoding="utf-8"))
        permissions = json.loads(args.required_permissions_json)
        if not isinstance(permissions, dict):
            raise ValueError("required permissions must be a JSON object")
        result = discover_gateway_instance(
            config,
            args.target_repository,
            gateway_token=os.environ.get("GATEWAY_DISCOVERY_TOKEN") or os.environ.get("GH_TOKEN"),
            target_app_token=os.environ.get("GATEWAY_TARGET_APP_TOKEN") or os.environ.get("GH_APP_TOKEN"),
            target_app_slug=os.environ.get("GATEWAY_TARGET_APP_SLUG"),
            target_installation_id=os.environ.get("GATEWAY_TARGET_INSTALLATION_ID"),
            required_permissions=permissions,
        )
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
