#!/usr/bin/env python3
"""Check the Gateway endpoint inventory against GitHub's published REST OpenAPI paths."""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "docs/reference/gateway/github-api-endpoint-catalog.json"
OPENAPI_URL = "https://raw.githubusercontent.com/github/rest-api-description/main/descriptions/api.github.com/api.github.com.json"
MAX_SPEC_BYTES = 60 * 1024 * 1024


def load_openapi(path: Path | None) -> dict[str, Any]:
    if path is not None:
        raw = path.read_bytes()
    else:
        request = urllib.request.Request(
            OPENAPI_URL,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "github-agent-gateway-catalog-check"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read(MAX_SPEC_BYTES + 1)
    if len(raw) > MAX_SPEC_BYTES:
        raise ValueError("OpenAPI description exceeds the 60 MB safety limit")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("paths"), dict):
        raise ValueError("OpenAPI document has no paths object")
    return payload


def validate_catalog(catalog: dict[str, Any], openapi: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    endpoints = catalog.get("endpoints")
    if catalog.get("schema_version") != 1 or not isinstance(endpoints, list) or not endpoints:
        return ["catalog must have schema_version 1 and a non-empty endpoints array"]
    paths = openapi.get("paths", {})
    allowed_status = {"live_verified", "live_verified_artifact_path", "registered_not_live_verified", "planned"}
    seen: set[tuple[str, str, str]] = set()
    for index, endpoint in enumerate(endpoints):
        label = f"endpoints[{index}]"
        if not isinstance(endpoint, dict):
            errors.append(f"{label} must be an object")
            continue
        kind = endpoint.get("api_kind")
        method = endpoint.get("method")
        path = endpoint.get("path")
        permission = endpoint.get("permission")
        docs = endpoint.get("official_docs")
        status = endpoint.get("status")
        if kind != "rest":
            errors.append(f"{label} must describe a REST endpoint")
            continue
        if not isinstance(method, str) or method.lower() not in {"get", "post", "put", "patch", "delete"}:
            errors.append(f"{label} has an unsupported HTTP method")
        if not isinstance(path, str) or not path.startswith("/"):
            errors.append(f"{label} has an invalid absolute API path")
        elif isinstance(method, str) and method.lower() not in paths.get(path, {}):
            errors.append(f"{label} is absent from the current GitHub OpenAPI spec: {method} {path}")
        if not isinstance(permission, str) or not permission.strip():
            errors.append(f"{label} is missing the GitHub App permission requirement")
        if not isinstance(docs, str) or not docs.startswith("https://docs.github.com/"):
            errors.append(f"{label} is missing an official GitHub documentation URL")
        if status not in allowed_status:
            errors.append(f"{label} has an unknown acceptance status")
        key = (str(endpoint.get("capability_id")), str(method), str(path))
        if key in seen:
            errors.append(f"{label} duplicates {key}")
        seen.add(key)
    for index, family in enumerate(catalog.get("non_exposed_families", [])):
        if not isinstance(family, dict) or family.get("status") not in {"not_exposed", "separate_adapter"}:
            errors.append(f"non_exposed_families[{index}] needs an explicit exclusion status")
        elif not str(family.get("official_docs", "")).startswith("https://docs.github.com/"):
            errors.append(f"non_exposed_families[{index}] needs an official documentation URL")
    graphql = catalog.get("graphql")
    if not isinstance(graphql, dict) or graphql.get("endpoint") != "https://api.github.com/graphql":
        errors.append("catalog must describe the fixed GitHub GraphQL endpoint")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--openapi", type=Path, help="local GitHub REST OpenAPI JSON; omit to fetch the official current description")
    args = parser.parse_args(argv)
    try:
        catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
        openapi = load_openapi(args.openapi)
        errors = validate_catalog(catalog, openapi)
    except (OSError, ValueError, urllib.error.URLError, TimeoutError) as exc:
        print(f"Catalog drift check could not complete: {exc}", file=sys.stderr)
        return 2
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Validated {len(catalog['endpoints'])} REST endpoint records against GitHub's OpenAPI paths.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
