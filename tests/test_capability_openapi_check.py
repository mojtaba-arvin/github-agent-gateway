from __future__ import annotations

import json
import io
import urllib.error
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts" / "check_capability_openapi.py"
sys.path.insert(0, str(ROOT / "scripts"))
import check_capability_openapi as checker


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

    def test_remote_openapi_get_retries_transient_503(self):
        calls = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self, limit=-1):
                return b'{"paths": {}}'

        def urlopen(request, timeout):
            calls.append((request.full_url, timeout))
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    request.full_url, 503, "Backend.max_conn reached", {}, io.BytesIO(b"")
                )
            return Response()

        with (
            mock.patch.object(checker.urllib.request, "urlopen", side_effect=urlopen),
            mock.patch.object(checker.time, "sleep") as sleep,
        ):
            self.assertEqual(checker.load_openapi(None), {"paths": {}})

        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(checker.RETRY_BACKOFF_SECONDS[0])

    def test_remote_openapi_get_does_not_retry_permanent_404(self):
        def urlopen(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO(b""))

        with (
            mock.patch.object(checker.urllib.request, "urlopen", side_effect=urlopen) as call,
            mock.patch.object(checker.time, "sleep") as sleep,
        ):
            with self.assertRaises(urllib.error.HTTPError):
                checker.load_openapi(None)

        self.assertEqual(call.call_count, 1)
        sleep.assert_not_called()

    def test_remote_openapi_get_bounds_retry_after(self):
        calls = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self, limit=-1):
                return b'{"paths": {}}'

        def urlopen(request, timeout):
            calls.append(request.full_url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    request.full_url, 503, "Unavailable", {"Retry-After": "3600"}, io.BytesIO(b"")
                )
            return Response()

        with (
            mock.patch.object(checker.urllib.request, "urlopen", side_effect=urlopen),
            mock.patch.object(checker.time, "sleep") as sleep,
        ):
            self.assertEqual(checker.load_openapi(None), {"paths": {}})

        sleep.assert_called_once_with(checker.MAX_RETRY_AFTER_SECONDS)

    def test_remote_openapi_get_stops_after_bounded_attempts(self):
        calls = []

        def urlopen(request, timeout):
            calls.append(request.full_url)
            raise urllib.error.HTTPError(request.full_url, 503, "Unavailable", {}, io.BytesIO(b""))

        with (
            mock.patch.object(checker.urllib.request, "urlopen", side_effect=urlopen),
            mock.patch.object(checker.time, "sleep") as sleep,
        ):
            with self.assertRaises(urllib.error.HTTPError):
                checker.load_openapi(None)

        self.assertEqual(len(calls), checker.MAX_GET_ATTEMPTS)
        self.assertEqual(sleep.call_count, checker.MAX_GET_ATTEMPTS - 1)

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
