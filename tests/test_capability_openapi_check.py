from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts" / "check_capability_openapi.py"


class CapabilityOpenAPICheckTests(unittest.TestCase):
    def run_check(self, catalog: dict, openapi: dict) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as directory:
            catalog_path = Path(directory) / "catalog.json"
            openapi_path = Path(directory) / "openapi.json"
            catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
            openapi_path.write_text(json.dumps(openapi), encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(SCRIPT), "--catalog", str(catalog_path), "--openapi", str(openapi_path)],
                capture_output=True, text=True, timeout=10, check=False,
            )

    def fixture(self):
        return {
            "schema_version": 1,
            "endpoints": [{
                "capability_id": "GH-003", "api_kind": "rest", "method": "GET",
                "path": "/repos/{owner}/{repo}/issues", "permission": "issues:read",
                "status": "live_verified", "official_docs": "https://docs.github.com/en/rest/issues/issues",
            }],
            "non_exposed_families": [{
                "family": "Packages", "status": "not_exposed", "official_docs": "https://docs.github.com/en/rest/packages",
            }],
            "graphql": {"endpoint": "https://api.github.com/graphql"},
        }

    def test_catalog_matches_published_openapi_path_and_method(self):
        spec = {"paths": {"/repos/{owner}/{repo}/issues": {"get": {}}}}
        result = self.run_check(self.fixture(), spec)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Validated 1 REST endpoint records", result.stdout)

    def test_catalog_fails_when_endpoint_or_method_drifts(self):
        spec = {"paths": {"/repos/{owner}/{repo}/issues": {"post": {}}}}
        result = self.run_check(self.fixture(), spec)
        self.assertEqual(result.returncode, 1)
        self.assertIn("absent from the current GitHub OpenAPI spec", result.stderr)

    def test_catalog_requires_official_docs_and_permission(self):
        catalog = self.fixture()
        catalog["endpoints"][0]["official_docs"] = "https://example.invalid"
        catalog["endpoints"][0]["permission"] = ""
        result = self.run_check(catalog, {"paths": {"/repos/{owner}/{repo}/issues": {"get": {}}}})
        self.assertEqual(result.returncode, 1)
        self.assertIn("official GitHub documentation URL", result.stderr)
        self.assertIn("permission requirement", result.stderr)


if __name__ == "__main__":
    unittest.main()
