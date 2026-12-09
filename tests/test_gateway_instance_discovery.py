from __future__ import annotations

import unittest
from unittest.mock import patch

from gateway.instance import (
    GATEWAY_INSTALLATION_NOT_VERIFIED,
    discover_gateway_instance,
)

CONFIG = {
    "schema_version": 1,
    "gateway_repository": "operator/gateway",
    "gateway_repository_id": 12345,
    "gateway_app_id": 67890,
    "gateway_ref": "a" * 40,
    "gateway_visibility": "private",
    "gateway_skill_version": "1.2.3",
}

GATEWAY = {"id": 12345, "full_name": "operator/gateway", "visibility": "private"}
TARGET = {"id": 98765, "full_name": "target/project", "visibility": "private"}


class GatewayInstanceDiscoveryTests(unittest.TestCase):
    def discover(self, *, app_id=67890, installation_id="45678", app_slug="operator-gateway"):
        calls = []

        def api_get(path, token):
            calls.append((path, token))
            if path == "/repositories/12345":
                return GATEWAY, {}
            if path == "/repos/operator/gateway":
                return GATEWAY, {}
            if path == "/repos/operator/gateway/commits/" + "a" * 40:
                return {"sha": "a" * 40}, {}
            if path == "/apps/operator-gateway":
                return {"id": app_id, "slug": "operator-gateway"}, {}
            if path == "/repos/target/project":
                return TARGET, {}
            if path == "/installation/repositories?per_page=100":
                return {"repositories": [{"id": 98765}]}, {}
            raise AssertionError(f"unexpected GitHub API path: {path}")

        with (
            patch("gateway.instance._api_get", side_effect=api_get),
            patch("gateway.instance._read_text_file", side_effect=lambda *args: "1.2.3" if args[1] == "VERSION" else "skill source"),
        ):
            result = discover_gateway_instance(
                CONFIG,
                "target/project",
                gateway_token="gateway-token",
                target_app_token="target-installation-token",
                target_app_slug=app_slug,
                target_installation_id=installation_id,
                required_permissions={"contents": "write", "issues": "write", "pull_requests": "write"},
            )
        return result, calls

    def test_uses_app_slug_lookup_and_installation_repositories_without_jwt_only_endpoint(self):
        result, calls = self.discover()
        self.assertTrue(result["qualified"])
        self.assertEqual(result["status"], "GATEWAY_INSTANCE_QUALIFIED")
        self.assertEqual(result["installation"]["installation_id"], 45678)
        self.assertEqual(result["installation"]["permissions"], {
            "contents": "write", "issues": "write", "pull_requests": "write",
        })
        self.assertIn(("/apps/operator-gateway", "gateway-token"), calls)
        self.assertIn(("/installation/repositories?per_page=100", "target-installation-token"), calls)
        self.assertIn(("/repos/target/project", "target-installation-token"), calls)
        self.assertFalse(any(path == "/installation" for path, _token in calls))

    def test_wrong_app_slug_identity_fails_closed(self):
        result, calls = self.discover(app_id=99999)
        self.assertFalse(result["qualified"])
        self.assertEqual(result["status"], GATEWAY_INSTALLATION_NOT_VERIFIED)
        self.assertEqual(result["stage"], "app_installation")
        self.assertFalse(any(path == "/installation" for path, _token in calls))

    def test_missing_installation_id_fails_before_discovery(self):
        result, calls = self.discover(installation_id=None)
        self.assertFalse(result["qualified"])
        self.assertEqual(result["status"], GATEWAY_INSTALLATION_NOT_VERIFIED)
        self.assertEqual(result["stage"], "app_installation")
        self.assertEqual(calls, [])

    def test_missing_app_slug_fails_before_discovery(self):
        result, calls = self.discover(app_slug="")
        self.assertFalse(result["qualified"])
        self.assertEqual(result["status"], GATEWAY_INSTALLATION_NOT_VERIFIED)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
