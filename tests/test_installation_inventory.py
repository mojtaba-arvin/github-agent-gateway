from __future__ import annotations

import io
import json
import unittest
import urllib.error

from gateway.installation_inventory import (
    InstallationInventoryError,
    fetch_public_installation_inventory,
)


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.payload[:limit]


class InstallationInventoryTests(unittest.TestCase):
    def page(self, repositories, total_count):
        return {"total_count": total_count, "repositories": repositories}

    def repository(self, name, *, private=False, visibility="public"):
        return {"full_name": name, "private": private, "visibility": visibility}

    def test_paginates_complete_inventory_and_returns_only_public_repositories(self):
        requests = []
        first_page = [self.repository(f"owner/public-{index:03d}") for index in range(1, 101)]
        first_page[0] = self.repository("owner/private-one", private=True, visibility="private")
        pages = {
            1: self.page(first_page, 101),
            2: self.page([self.repository("owner/public-101")], 101),
        }

        def opener(request, timeout):
            requests.append(request)
            page = int(request.full_url.rsplit("=", 1)[1])
            return Response(pages[page])

        inventory = fetch_public_installation_inventory("app-token", opener=opener)
        self.assertTrue(inventory.complete)
        self.assertEqual(inventory.total_count, 101)
        self.assertEqual(inventory.fetched_count, 101)
        self.assertEqual(len(inventory.repositories), 100)
        self.assertIn("owner/public-101", inventory.repositories)
        self.assertEqual(len(requests), 2)
        self.assertTrue(all(request.get_header("Authorization") == "Bearer app-token" for request in requests))

    def test_accepts_empty_complete_installation(self):
        inventory = fetch_public_installation_inventory(
            "app-token",
            opener=lambda request, timeout: Response(self.page([], 0)),
        )
        self.assertTrue(inventory.complete)
        self.assertEqual(inventory.repositories, ())

    def test_rejects_truncated_inventory(self):
        with self.assertRaisesRegex(InstallationInventoryError, "ended before total_count"):
            fetch_public_installation_inventory(
                "app-token",
                opener=lambda request, timeout: Response(self.page([
                    self.repository("owner/public-one")
                ], 2)),
            )

    def test_rejects_inconsistent_totals_between_pages(self):
        def opener(request, timeout):
            page = int(request.full_url.rsplit("=", 1)[1])
            if page == 1:
                return Response(self.page([self.repository(f"owner/public-{i}") for i in range(100)], 101))
            return Response(self.page([self.repository("owner/public-last")], 102))

        with self.assertRaisesRegex(InstallationInventoryError, "changed while pagination"):
            fetch_public_installation_inventory("app-token", opener=opener)

    def test_rejects_duplicate_repository_identity(self):
        def opener(request, timeout):
            page = int(request.full_url.rsplit("=", 1)[1])
            repos = [self.repository("owner/public-one")] * (100 if page == 1 else 1)
            return Response(self.page(repos, 101))

        with self.assertRaisesRegex(InstallationInventoryError, "duplicate repository"):
            fetch_public_installation_inventory("app-token", opener=opener)

    def test_rejects_conflicting_visibility_fields(self):
        with self.assertRaisesRegex(InstallationInventoryError, "visibility fields conflict"):
            fetch_public_installation_inventory(
                "app-token",
                opener=lambda request, timeout: Response(self.page([
                    self.repository("owner/public-one", private=True, visibility="public")
                ], 1)),
            )

    def test_rejects_incomplete_repository_metadata(self):
        with self.assertRaisesRegex(InstallationInventoryError, "incomplete repository metadata"):
            fetch_public_installation_inventory(
                "app-token",
                opener=lambda request, timeout: Response(self.page([
                    {"full_name": "owner/public-one", "visibility": "public"}
                ], 1)),
            )

    def test_rejects_inventory_above_completeness_bound(self):
        with self.assertRaisesRegex(InstallationInventoryError, "configured completeness bound"):
            fetch_public_installation_inventory(
                "app-token",
                opener=lambda request, timeout: self.fail("must reject before issuing an API request"),
                max_repositories=10,
            )

    def test_rejects_missing_token(self):
        with self.assertRaisesRegex(InstallationInventoryError, "token is unavailable"):
            fetch_public_installation_inventory("")


if __name__ == "__main__":
    unittest.main()
