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
    parser.add_argument("--config", help="Operator-supplied Gateway instance JSON")
    parser.add_argument("--target-repository", help="Exact target owner/repository")
    parser.add_argument("--required-permissions-json", default="{}", help="Minimum App permissions required by this adoption")
    parser.add_argument("--bootstrap-child-request-json", help="Versioned BOOTSTRAP_CHILD v1 request JSON")
    parser.add_argument("--bootstrap-child-files-json", help="JSON array of the exact Gateway-owned child file entries; emits BOOTSTRAP_CHILD v1")
    args = parser.parse_args(argv)
    try:
        expected_target_id = None
        if args.bootstrap_child_request_json:
            request = json.loads(Path(args.bootstrap_child_request_json).read_text(encoding="utf-8"))
            if not isinstance(request, dict) or set(request) != {"contract", "mode", "target", "instance_config", "required_permissions"}:
                raise ValueError("BOOTSTRAP_CHILD request has unknown or missing top-level fields")
            if request.get("contract") != {"name": "BOOTSTRAP_CHILD", "version": 1} or request.get("mode") != "BOOTSTRAP_CHILD":
                raise ValueError("unsupported BOOTSTRAP_CHILD request contract")
            target = request.get("target")
            if not isinstance(target, dict) or set(target) != {"repository", "repository_id"}:
                raise ValueError("BOOTSTRAP_CHILD target must contain exact repository and repository_id fields")
            config = request.get("instance_config")
            if not isinstance(config, dict) or set(config) != {
                "schema_version", "gateway_repository", "gateway_repository_id",
                "gateway_app_id", "gateway_ref", "gateway_visibility", "gateway_skill_version",
            }:
                raise ValueError("BOOTSTRAP_CHILD instance_config must contain exactly the versioned non-secret identity fields")
            permissions = request.get("required_permissions")
            target_repository = target.get("repository")
            expected_target_id = target.get("repository_id")
            if type(expected_target_id) is not int or expected_target_id <= 0:
                raise ValueError("BOOTSTRAP_CHILD target.repository_id must be a positive integer")
            if permissions != {"contents": "read"}:
                raise ValueError("BOOTSTRAP_CHILD requires exactly contents:read")
            if args.config or args.target_repository:
                raise ValueError("Do not mix BOOTSTRAP_CHILD request JSON with standalone config/target arguments")
            if not args.bootstrap_child_files_json:
                raise ValueError("BOOTSTRAP_CHILD request requires --bootstrap-child-files-json")
        else:
            if not args.config or not args.target_repository:
                raise ValueError("provide --bootstrap-child-request-json or both --config and --target-repository")
            config = json.loads(Path(args.config).read_text(encoding="utf-8"))
            permissions = json.loads(args.required_permissions_json)
            target_repository = args.target_repository
        if not isinstance(config, dict) or not isinstance(permissions, dict):
            raise ValueError("Gateway config and required permissions must be JSON objects")
        if args.bootstrap_child_files_json and not args.bootstrap_child_request_json:
            raise ValueError("--bootstrap-child-files-json requires --bootstrap-child-request-json")
        try:
            app_id = int(os.environ.get("GATEWAY_APP_ID", ""))
            installation_id = int(os.environ.get("GATEWAY_INSTALLATION_ID", ""))
        except ValueError:
            if args.bootstrap_child_request_json:
                result = build_bootstrap_child_result({
                    "qualified": False,
                    "status": "GATEWAY_INSTALLATION_NOT_VERIFIED",
                    "stage": "app_installation",
                    "message": "Protected token-mint App ID and installation ID outputs are required.",
                }, [])
                print(json.dumps(result, ensure_ascii=False, sort_keys=True))
                return 2
            raise ValueError("GATEWAY_APP_ID and GATEWAY_INSTALLATION_ID must be positive values from the protected token-mint step")
        if app_id <= 0 or installation_id <= 0:
            if args.bootstrap_child_request_json:
                result = build_bootstrap_child_result({
                    "qualified": False,
                    "status": "GATEWAY_INSTALLATION_NOT_VERIFIED",
                    "stage": "app_installation",
                    "message": "Protected token-mint App ID and installation ID outputs must be positive.",
                }, [])
                print(json.dumps(result, ensure_ascii=False, sort_keys=True))
                return 2
            raise ValueError("GATEWAY_APP_ID and GATEWAY_INSTALLATION_ID must be positive values from the protected token-mint step")
        result = discover_gateway_instance(
            config,
            target_repository,
            gateway_token=os.environ.get("GATEWAY_DISCOVERY_TOKEN") or os.environ.get("GH_TOKEN"),
            target_app_token=os.environ.get("GATEWAY_TARGET_APP_TOKEN") or os.environ.get("GH_APP_TOKEN"),
            required_permissions=permissions,
            target_app_id=app_id,
            target_installation_id=installation_id,
            expected_target_repository_id=expected_target_id,
        )
        if args.bootstrap_child_files_json:
            child_files = json.loads(Path(args.bootstrap_child_files_json).read_text(encoding="utf-8"))
            result = build_bootstrap_child_result(result, child_files)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0 if result.get("qualified") is True else 2
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        if args.bootstrap_child_request_json:
            error = {
                "contract": {"name": "BOOTSTRAP_CHILD", "version": 1},
                "qualified": False,
                "status": "BOOTSTRAP_CHILD_REQUEST_INVALID",
                "files": [],
                "error": {
                    "code": "BOOTSTRAP_CHILD_REQUEST_INVALID",
                    "stage": "child_request",
                    "message": str(exc)[:240],
                },
            }
        else:
            error = {
                "qualified": False,
                "status": "GATEWAY_INSTANCE_UNCONFIGURED",
                "stage": "operator_configuration",
                "message": str(exc)[:240],
            }
        print(json.dumps(error, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
