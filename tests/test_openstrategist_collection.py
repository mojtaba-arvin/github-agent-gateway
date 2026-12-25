from __future__ import annotations

import unittest
import urllib.error
from email.message import Message
from unittest.mock import MagicMock, patch

from scripts import openstrategist_collection as collection


class FakeClient:
    def __init__(self, installations, repositories):
        self.installations = installations
        self.repositories = repositories
        self.calls = []

    def list_installations(self):
        return self.installations

    def list_installation_repositories(self, installation_id):
        self.calls.append(installation_id)
        result = self.repositories.get(installation_id, [])
        if isinstance(result, Exception):
            raise result
        return result


class OpenStrategistCollectionTests(unittest.TestCase):
    def test_inventory_contains_only_public_repositories_in_selected_installations(self):
        recent_push = (collection.datetime.now(collection.timezone.utc) - collection.timedelta(days=1)).isoformat()
        client = FakeClient(
            [
                {"id": 20, "account": {"login": "maintainer-b"}, "repository_selection": "selected"},
                {"id": 10, "account": {"login": "maintainer-a"}, "repository_selection": "all"},
                {"id": 30, "suspended_at": "2026-01-01T00:00:00Z"},
            ],
            {
                20: [
                    {"id": 200, "full_name": "maintainer-b/public-project", "private": False, "visibility": "public", "archived": False, "fork": False, "pushed_at": recent_push, "default_branch": "main"},
                    {"id": 201, "full_name": "maintainer-b/private-project", "private": True, "visibility": "private"},
                    {"id": 202, "full_name": "maintainer-b/internal-project", "private": False, "visibility": "internal"},
                    {"id": 203, "full_name": "maintainer-b/unknown-project", "private": False},
                ],
                10: [
                    {"id": 100, "full_name": "maintainer-a/another-project", "private": False, "visibility": "public", "archived": False, "fork": False, "pushed_at": recent_push, "default_branch": "trunk"},
                ],
            },
        )

        inventory = collection.discover_public_repositories(client)

        self.assertEqual(inventory["visibility_policy"], "public-and-recently-active-14-days-nonfork-nonarchived")
        self.assertEqual(inventory["repository_count"], 2)
        self.assertEqual(inventory["installation_count"], 2)
        self.assertEqual(inventory["active_installation_ids"], [10, 20])
        self.assertEqual(inventory["suspended_installation_ids"], [30])
        self.assertEqual(
            [repo["repository_id"] for item in inventory["installations"] for repo in item["repositories"]],
            [100, 200],
        )
        self.assertEqual(client.calls, [20, 10])
        self.assertNotIn("private-project", str(inventory))
        self.assertNotIn("internal-project", str(inventory))
        self.assertNotIn("unknown-project", str(inventory))

    def test_activity_policy_excludes_old_archived_fork_and_missing_push_timestamp(self):
        now = collection.datetime(2026, 12, 10, tzinfo=collection.timezone.utc)
        base = {"private": False, "visibility": "public", "archived": False, "fork": False,
                "pushed_at": "2026-12-09T00:00:00Z"}
        self.assertTrue(collection.is_recently_active_public_repository(base, now=now))
        self.assertTrue(collection.is_recently_active_public_repository(
            dict(base, pushed_at="2026-11-26T00:00:00Z"), now=now
        ))
        self.assertFalse(collection.is_recently_active_public_repository(
            dict(base, pushed_at="2026-11-25T23:59:59Z"), now=now
        ))
        self.assertFalse(collection.is_recently_active_public_repository(
            dict(base, archived=True), now=now
        ))
        self.assertFalse(collection.is_recently_active_public_repository(
            dict(base, fork=True), now=now
        ))
        self.assertFalse(collection.is_recently_active_public_repository(
            {key: value for key, value in base.items() if key != "pushed_at"}, now=now
        ))

    def test_inaccessible_installation_isolated_without_blocking_other_sources(self):
        recent_push = (collection.datetime.now(collection.timezone.utc) - collection.timedelta(days=1)).isoformat()
        client = FakeClient(
            [
                {"id": 11, "account": {"login": "owner-a"}},
                {"id": 22, "account": {"login": "owner-b"}},
            ],
            {
                11: collection.CollectionError("GitHub API rejected the request (HTTP 403)"),
                22: [
                    {"id": 220, "full_name": "owner-b/public-project", "private": False, "visibility": "public", "archived": False, "fork": False, "pushed_at": recent_push}
                ],
            },
        )
        inventory = collection.discover_public_repositories(client)
        self.assertEqual(inventory["unavailable_installation_ids"], [11])
        self.assertEqual(inventory["repository_count"], 1)
        self.assertEqual(inventory["active_installation_ids"], [11, 22])

    def test_discovery_reports_safe_installation_inventory_failure_code(self):
        client = FakeClient(
            [{"id": 11, "account": {"login": "owner-a"}}],
            {11: collection.CollectionError("GitHub API pagination exceeded the configured page limit (1)")},
        )
        inventory = collection.discover_public_repositories(client)
        self.assertEqual(inventory["active_installation_count"], 1)
        self.assertEqual(inventory["installation_count"], 0)
        self.assertEqual(inventory["unavailable_installation_count"], 1)
        self.assertEqual(
            inventory["unavailable_installation_errors"],
            [{"installation_id": 11, "failure_code": "installation_inventory_pagination_limit_reached"}],
        )

    def test_empty_installation_inventory_is_not_reported_as_unavailable(self):
        client = FakeClient(
            [{"id": 11, "account": {"login": "owner-a"}}],
            {11: []},
        )
        inventory = collection.discover_public_repositories(client)
        self.assertEqual(inventory["active_installation_count"], 1)
        self.assertEqual(inventory["installation_count"], 1)
        self.assertEqual(inventory["eligible_installation_count"], 0)
        self.assertEqual(inventory["unavailable_installation_count"], 0)
        self.assertEqual(inventory["repository_count"], 0)

    def test_suspended_installations_are_never_queried(self):
        client = FakeClient(
            [{"id": 9, "suspended_by": {"login": "admin"}}],
            {},
        )

        inventory = collection.discover_public_repositories(client)

        self.assertEqual(inventory["installation_count"], 0)
        self.assertEqual(client.calls, [])

    def test_invalid_installation_identity_fails_closed(self):
        client = FakeClient([{"id": "not-an-integer"}], {})

        with self.assertRaises(collection.CollectionError):
            collection.discover_public_repositories(client)

    def test_installation_limit_fails_closed(self):
        client = FakeClient([{"id": i + 1} for i in range(collection.MAX_INSTALLATIONS + 1)], {})

        with self.assertRaises(collection.CollectionError):
            collection.discover_public_repositories(client)

    def test_repository_limit_fails_closed(self):
        client = FakeClient(
            [{"id": 1}],
            {1: [
                {"id": i + 1, "full_name": f"owner/repo-{i}", "private": False, "visibility": "public"}
                for i in range(collection.MAX_REPOSITORIES + 1)
            ]},
        )

        with self.assertRaises(collection.CollectionError):
            collection.discover_public_repositories(client)

    def test_app_jwt_uses_short_lived_rs256_claims(self):
        with patch.object(collection, "jwt") as jwt_module:
            jwt_module.encode.return_value = "signed-app-jwt"
            token = collection.create_app_jwt("12345", "-----BEGIN PRIVATE KEY-----\\nprivate-key-material\\n-----END PRIVATE KEY-----", now=1_800_000_000)

        self.assertEqual(token, "signed-app-jwt")
        args, kwargs = jwt_module.encode.call_args
        self.assertEqual(args[0], {"iat": 1_799_999_940, "exp": 1_800_000_540, "iss": "12345"})
        self.assertEqual(kwargs["algorithm"], "RS256")
        self.assertNotIn("private-key-material", token)

    def test_app_jwt_normalizes_escaped_pem_newlines(self):
        escaped_pem = "-----BEGIN PRIVATE KEY-----\\nbase64-data\\n-----END PRIVATE KEY-----"
        with patch.object(collection, "jwt") as jwt_module:
            jwt_module.encode.return_value = "signed-app-jwt"
            collection.create_app_jwt("12345", escaped_pem, now=1_800_000_000)
        encoded_key = jwt_module.encode.call_args.args[1]
        self.assertEqual(encoded_key, "-----BEGIN PRIVATE KEY-----\nbase64-data\n-----END PRIVATE KEY-----")

    def test_app_jwt_reports_safe_crypto_error_type_without_secret(self):
        with patch.object(collection, "jwt") as jwt_module:
            jwt_module.encode.side_effect = ValueError("sensitive private key detail")
            with self.assertRaises(collection.CollectionError) as raised:
                collection.create_app_jwt("12345", "-----BEGIN PRIVATE KEY-----\nvalue\n-----END PRIVATE KEY-----")
        self.assertIn("crypto_error=ValueError", str(raised.exception))
        self.assertNotIn("sensitive private key detail", str(raised.exception))

    def test_app_jwt_rejects_non_pem_secret_before_signing(self):
        with patch.object(collection, "jwt") as jwt_module:
            with self.assertRaisesRegex(collection.CollectionError, "not PEM-formatted"):
                collection.create_app_jwt("12345", "not-a-private-key")
            jwt_module.encode.assert_not_called()

    def test_transient_server_failure_is_retried_once(self):
        headers = Message()
        error = urllib.error.HTTPError("https://api.github.com/rate_limit", 503, "Unavailable", headers, None)
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"ok": true}'
        response.headers.items.return_value = [("X-RateLimit-Remaining", "10")]
        client = collection.GitHubAppClient("test-token")
        with patch("scripts.openstrategist_collection.urllib.request.urlopen", side_effect=[error, response]) as request:
            with patch("scripts.openstrategist_collection.time.sleep") as sleep:
                payload, response_headers = client.request("GET", "/rate_limit")
        self.assertEqual(payload, {"ok": True})
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once()

    def test_records_each_retry_attempt_with_the_client_credential_class(self):
        headers = Message()
        error = urllib.error.HTTPError("https://api.github.com/rate_limit", 503, "Unavailable", headers, None)
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"ok": true}'
        response.status = 200
        response.headers.items.return_value = [("X-RateLimit-Remaining", "10")]
        client = collection.GitHubAppClient("test-token", credential_kind="app_jwt")
        with patch("scripts.openstrategist_collection.urllib.request.urlopen", side_effect=[error, response]):
            with patch.object(collection, "record_api_request") as record:
                with patch("scripts.openstrategist_collection.time.sleep"):
                    client.request("GET", "/app/installations")
        self.assertEqual(record.call_count, 2)
        self.assertEqual([call.kwargs["credential_kind"] for call in record.call_args_list], ["app_jwt", "app_jwt"])
        self.assertEqual([call.kwargs["status_code"] for call in record.call_args_list], [503, 200])

    def test_installation_repository_client_uses_installation_credential_class(self):
        client = collection.GitHubAppClient("app-jwt", credential_kind="app_jwt")
        with patch.object(client, "create_installation_token", return_value="installation-token"):
            with patch("scripts.openstrategist_collection.GitHubAppClient") as client_factory:
                client.list_installation_repositories(123)
        client_factory.assert_called_once_with(
            "installation-token", credential_kind="installation", timeout=20
        )
        client_factory.return_value.paginate.assert_called_once_with(
            "/installation/repositories?per_page=50",
            collection_key="repositories",
            max_pages=20,
        )

    def test_records_transport_failures_without_response_details(self):
        client = collection.GitHubAppClient("test-token", credential_kind="installation")
        with patch("scripts.openstrategist_collection.urllib.request.urlopen", side_effect=urllib.error.URLError("private transport detail")):
            with patch.object(collection, "record_api_request") as record:
                with patch("scripts.openstrategist_collection.time.sleep"):
                    with self.assertRaises(collection.CollectionError):
                        client.request("GET", "/installation/repositories")
        self.assertEqual(record.call_count, 2)
        self.assertTrue(all(call.kwargs["status_code"] is None for call in record.call_args_list))
        self.assertTrue(all(call.kwargs["credential_kind"] == "installation" for call in record.call_args_list))

    def test_installation_inventory_pagination_is_independent_of_source_page_cap(self):
        client = collection.GitHubAppClient("test-token")
        pages = [
            {"repositories": [{"id": number} for number in range(1, 51)]},
            {"repositories": [{"id": number} for number in range(51, 101)]},
            {"repositories": [{"id": number} for number in range(101, 121)]},
        ]
        headers = [
            {"link": '<https://api.github.com/installation/repositories?per_page=50&page=2>; rel="next"'},
            {"link": '<https://api.github.com/installation/repositories?per_page=50&page=3>; rel="next"'},
            {},
        ]
        with patch.object(collection, "MAX_PAGES", 1):
            with patch.object(client, "request_url", side_effect=list(zip(pages, headers))):
                items = client.paginate(
                    "/installation/repositories?per_page=50",
                    collection_key="repositories",
                    max_pages=20,
                )
        self.assertEqual(len(items), 120)
        self.assertEqual(items[0]["id"], 1)
        self.assertEqual(items[-1]["id"], 120)

    def test_pagination_rejects_an_invalid_explicit_page_limit(self):
        client = collection.GitHubAppClient("test-token")
        with self.assertRaises(collection.CollectionError):
            client.paginate("/app/installations?per_page=50", max_pages=21)

    def test_source_permissions_are_read_only(self):
        self.assertTrue(collection.SOURCE_PERMISSIONS)
        self.assertTrue(all(value == "read" for value in collection.SOURCE_PERMISSIONS.values()))
        self.assertEqual(collection.SOURCE_PERMISSIONS.get("checks"), "read")

    def test_invalid_app_configuration_is_rejected(self):
        with self.assertRaises(collection.CollectionError):
            collection.create_app_jwt("not-an-app-id", "key")
        with self.assertRaises(collection.CollectionError):
            collection.create_app_jwt("123", "")


if __name__ == "__main__":
    unittest.main()


def test_direct_collector_execution_bootstraps_repository_root_before_gateway_import():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "scripts/openstrategist_collection.py").read_text(encoding="utf-8")
    bootstrap = source.index("sys.path.insert(0, ROOT)")
    gateway_import = source.index("from gateway.api_cli")
    assert bootstrap < gateway_import
