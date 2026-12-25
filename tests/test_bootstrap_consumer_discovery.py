from __future__ import annotations

import base64
import io
import json
import unittest
import urllib.error

from scripts.discover_bootstrap_consumers import (
    DiscoveryError,
    GitHub,
    classify_manifest,
    discover,
)


GATEWAY = "mojtaba-arvin/github-agent-gateway"
GATEWAY_ID = 123456
APP_ID = 6081322
COMMIT = "a" * 40


class Response:
    def __init__(self, payload, headers=None):
        self.payload = json.dumps(payload).encode("utf-8")
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.payload[:limit]


def repo(repository_id, name, *, visibility="public", private=False, archived=False):
    return {
        "id": repository_id,
        "full_name": name,
        "visibility": visibility,
        "private": private,
        "archived": archived,
        "disabled": False,
        "default_branch": "main",
    }


def manifest(name, *, schema=2):
    if schema == 1:
        return {"schema_version": 1, "repository": name, "default_branch": "main"}
    return {
        "schema_version": 2,
        "repository": name,
        "default_branch": "main",
        "profile": "standard-agent",
        "creation": {},
        "bootstrap": {},
        "gateway": {
            "repository": GATEWAY,
            "repository_id": GATEWAY_ID,
            "app_id": APP_ID,
            "visibility": "public",
            "commit": "b" * 40,
            "skill_version": "0.3.3",
        },
        "identity": {},
        "desired_state": {
            "components": {
                "github-repository-bootstrap": {
                    "repository": "mojtaba-arvin/github-repository-bootstrap",
                    "version": "1.0.3",
                    "channel": "stable",
                    "commit": COMMIT,
                    "contracts": {},
                },
                "github-agent-gateway": {
                    "repository": GATEWAY,
                    "version": "0.3.3",
                    "channel": "stable",
                    "commit": "b" * 40,
                    "contracts": {},
                },
            },
            "managed_paths": {},
        },
        "observed_state": {},
        "applied_state": {},
        "migration_state": {},
        "verification": {},
        "template_provenance": {},
        "template_distribution": {},
    }


def manifest_response(value):
    encoded = base64.b64encode(json.dumps(value).encode("utf-8")).decode("ascii")
    return {"encoding": "base64", "content": encoded}


class BootstrapConsumerDiscoveryTests(unittest.TestCase):
    def test_classifies_current_manifest_only_when_gateway_and_component_identity_match(self):
        value = classify_manifest(
            manifest("owner/consumer"),
            repository="owner/consumer",
            default_branch="main",
            gateway_repository=GATEWAY,
            gateway_repository_id=GATEWAY_ID,
            app_id=APP_ID,
            repository_id=9,
        )
        self.assertEqual(value["bootstrap_version"], "1.0.3")
        self.assertEqual(value["owner"], "owner")
        self.assertEqual(value["repository_name"], "consumer")
        self.assertFalse(value["migration_required"])
        self.assertEqual(value["update_policy"]["auto_merge"], "when_required_checks_pass")

    def test_respects_destination_opt_out_and_auto_merge_restriction(self):
        value = manifest("owner/consumer")
        value["update_policy"] = {
            "contract_version": 1, "enabled": False, "auto_merge": "never",
            "update_channels": ["compatible"], "require_required_checks": True,
            "require_exact_preview_apply_binding": True,
        }
        result = classify_manifest(value, repository="owner/consumer", default_branch="main",
            gateway_repository=GATEWAY, gateway_repository_id=GATEWAY_ID,
            app_id=APP_ID, repository_id=9)
        self.assertFalse(result["update_policy"]["enabled"])
        self.assertEqual(result["update_policy"]["auto_merge"], "never")

    def test_rejects_malformed_destination_update_policy(self):
        value = manifest("owner/consumer")
        value["update_policy"] = {"contract_version": 1, "enabled": "yes"}
        self.assertIsNone(classify_manifest(value, repository="owner/consumer", default_branch="main",
            gateway_repository=GATEWAY, gateway_repository_id=GATEWAY_ID,
            app_id=APP_ID, repository_id=9))

    def test_rejects_manifest_for_another_gateway_instance(self):
        value = manifest("owner/consumer")
        value["gateway"]["repository_id"] += 1
        self.assertIsNone(classify_manifest(
            value,
            repository="owner/consumer",
            default_branch="main",
            gateway_repository=GATEWAY,
            gateway_repository_id=GATEWAY_ID,
            app_id=APP_ID,
            repository_id=9,
        ))

    def test_classifies_supported_legacy_manifest_for_migration(self):
        value = classify_manifest(
            manifest("owner/legacy", schema=1),
            repository="owner/legacy",
            default_branch="main",
            gateway_repository=GATEWAY,
            gateway_repository_id=GATEWAY_ID,
            app_id=APP_ID,
            repository_id=10,
        )
        self.assertTrue(value["migration_required"])
        self.assertIsNone(value["bootstrap_version"])
        self.assertEqual(value["update_policy"]["auto_merge"], "never")

    def test_legacy_manifest_respects_an_explicit_valid_update_policy(self):
        value = manifest("owner/legacy", schema=1)
        value["update_policy"] = {
            "contract_version": 1, "enabled": True, "auto_merge": "when_required_checks_pass",
            "update_channels": ["compatible"], "require_required_checks": True,
            "require_exact_preview_apply_binding": True,
        }
        result = classify_manifest(value, repository="owner/legacy", default_branch="main",
            gateway_repository=GATEWAY, gateway_repository_id=GATEWAY_ID,
            app_id=APP_ID, repository_id=10)
        self.assertEqual(result["update_policy"], value["update_policy"])

    def test_malformed_legacy_update_policy_is_not_enrolled(self):
        value = manifest("owner/legacy", schema=1)
        value["update_policy"] = {"contract_version": 1, "enabled": False}
        self.assertIsNone(classify_manifest(value, repository="owner/legacy", default_branch="main",
            gateway_repository=GATEWAY, gateway_repository_id=GATEWAY_ID,
            app_id=APP_ID, repository_id=10))

    def test_rejects_wrong_repository_branch_or_unsupported_schema(self):
        for value, name, branch in (
            (manifest("owner/other"), "owner/consumer", "main"),
            (manifest("owner/consumer"), "owner/consumer", "develop"),
            ({**manifest("owner/consumer"), "schema_version": 3}, "owner/consumer", "main"),
        ):
            self.assertIsNone(classify_manifest(
                value,
                repository=name,
                default_branch=branch,
                gateway_repository=GATEWAY,
                gateway_repository_id=GATEWAY_ID,
                app_id=APP_ID,
                repository_id=9,
            ))

    def test_installation_pagination_requires_exact_complete_inventory(self):
        calls = []
        pages = iter([
            Response(
                {"total_count": 2, "repositories": [repo(1, "owner/one")]},
                {"Link": '<https://api.github.com/installation/repositories?per_page=100&page=2>; rel="next"'},
            ),
            Response({"total_count": 2, "repositories": [repo(2, "owner/two")]}),
        ])

        def opener(request, timeout):
            calls.append(request.full_url)
            return next(pages)

        result = GitHub("app-token", opener=opener).installation_repositories()
        self.assertEqual([item["id"] for item in result], [1, 2])
        self.assertEqual(len(calls), 2)

    def test_installation_pagination_rejects_truncated_or_duplicate_inventory(self):
        for payload in (
            {"total_count": 2, "repositories": [repo(1, "owner/one")]},
            {"total_count": 2, "repositories": [repo(1, "owner/one"), repo(1, "owner/duplicate")]},
        ):
            gh = GitHub("app-token", opener=lambda *a, **k: Response(payload))
            with self.assertRaises(DiscoveryError):
                gh.installation_repositories()

    def test_discovery_uses_manifest_enrollment_across_all_installation_visibility_classes(self):
        inventory = [
            repo(1, "owner/consumer"),
            repo(2, "owner/private", visibility="private", private=True),
            repo(3, "owner/internal", visibility="internal", private=True),
            repo(4, "owner/archived", archived=True),
            repo(5, "owner/legacy"),
        ]
        payloads = iter([
            Response({"total_count": len(inventory), "repositories": inventory}),
            Response(manifest_response(manifest("owner/consumer"))),
            Response(manifest_response(manifest("owner/private"))),
            Response(manifest_response(manifest("owner/internal"))),
            Response(manifest_response(manifest("owner/legacy", schema=1))),
        ])
        requested = []

        def opener(request, timeout):
            requested.append(request.full_url)
            return next(payloads)

        result = discover(
            GitHub("app-token", opener=opener),
            gateway_repository=GATEWAY,
            gateway_repository_id=GATEWAY_ID,
            app_id=APP_ID,
        )
        self.assertEqual([x["repository"] for x in result["enrolled"]], [
            "owner/consumer", "owner/internal", "owner/private",
        ])
        self.assertEqual(result["enrolled"][0]["owner"], "owner")
        self.assertEqual(result["enrolled"][0]["repository_name"], "consumer")
        self.assertEqual(
            {x["repository"]: x["visibility"] for x in result["enrolled"]},
            {"owner/consumer": "public", "owner/private": "private", "owner/internal": "internal"},
        )
        self.assertEqual([x["repository"] for x in result["legacy_migration_candidates"]], ["owner/legacy"])
        self.assertEqual(result["inspected_active_repository_count"], 4)
        self.assertTrue(any("owner/private" in url for url in requested))
        self.assertTrue(any("owner/internal" in url for url in requested))
        self.assertFalse(any("owner/archived" in url for url in requested))

    def test_missing_manifest_is_not_an_enrollment_signal(self):
        inventory = [repo(1, "owner/no-manifest")]
        payloads = iter([
            Response({"total_count": 1, "repositories": inventory}),
            urllib.error.HTTPError("https://api.github.com/", 404, "Not Found", {}, io.BytesIO()),
        ])

        def opener(request, timeout):
            item = next(payloads)
            if isinstance(item, Exception):
                raise item
            return item

        result = discover(
            GitHub("app-token", opener=opener),
            gateway_repository=GATEWAY,
            gateway_repository_id=GATEWAY_ID,
            app_id=APP_ID,
        )
        self.assertEqual(result["enrolled"], [])
        self.assertEqual(result["legacy_migration_candidates"], [])

    def test_unknown_inventory_permissions_fail_closed(self):
        def forbidden(*args, **kwargs):
            raise urllib.error.HTTPError("https://api.github.com/", 403, "Forbidden", {}, io.BytesIO())

        with self.assertRaises(DiscoveryError):
            GitHub("app-token", opener=forbidden).installation_repositories()


if __name__ == "__main__":
    unittest.main()
