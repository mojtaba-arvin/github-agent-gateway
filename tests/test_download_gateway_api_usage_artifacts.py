from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import download_gateway_api_usage_artifacts as downloader


def artifact(
    artifact_id: int,
    *,
    name: str | None = None,
    size: int = 100,
    expired: bool = False,
    run_id: int = 1000,
    created_at: str = "2026-12-20T00:00:00Z",
) -> dict:
    return {
        "id": artifact_id,
        "name": name or f"gateway-api-usage-123-{run_id}",
        "size_in_bytes": size,
        "expired": expired,
        "created_at": created_at,
        "workflow_run": {"id": run_id},
    }


class ArtifactInventoryTests(unittest.TestCase):
    def test_inventory_keeps_only_recent_bounded_usage_artifacts(self):
        payload = {
            "artifacts": [
                artifact(1, name="gateway-api-usage-12-1001"),
                artifact(2, name="other-workflow-artifact"),
                artifact(3, expired=True),
                artifact(4, size=downloader.MAX_ARTIFACT_BYTES + 1),
                artifact(5, run_id=0),
                artifact(6, name="gateway-admission-candidates-456"),
            ]
        }
        with patch.object(downloader, "_gh", return_value=json.dumps(payload)):
            result = downloader.list_usage_artifacts("owner/repo")
        self.assertEqual(len(result), 2)
        usage = next(item for item in result if item["kind"] == "usage")
        candidate = next(item for item in result if item["kind"] == "candidate")
        self.assertEqual(usage["artifact_id"], 1)
        self.assertEqual(usage["artifact_name"], "gateway-api-usage-12-1001")
        self.assertEqual(candidate["artifact_name"], "gateway-admission-candidates-456")


    def test_inventory_paginates_past_unrelated_recent_artifacts(self):
        first_page = [
            artifact(index, name="unrelated-artifact", run_id=2000 + index)
            for index in range(1, downloader.ARTIFACT_PAGE_SIZE + 1)
        ]
        second_page = [
            artifact(201, name="gateway-api-usage-201-2201", run_id=2201),
            artifact(202, name="gateway-admission-candidates-202", run_id=2202),
        ]
        calls = []

        def fake_gh(args):
            calls.append(args)
            page = int(args[1].rsplit("page=", 1)[1])
            return json.dumps({"artifacts": first_page if page == 1 else second_page})

        with patch.object(downloader, "_gh", side_effect=fake_gh):
            result = downloader.list_usage_artifacts("owner/repo")
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0][1].endswith("page=1"))
        self.assertTrue(calls[1][1].endswith("page=2"))
        self.assertEqual({item["artifact_id"] for item in result}, {201, 202})

    def test_inventory_page_scan_is_bounded_and_reported(self):
        page = [
            artifact(index, name="unrelated-artifact", run_id=3000 + index)
            for index in range(1, downloader.ARTIFACT_PAGE_SIZE + 1)
        ]
        calls = []

        def fake_gh(args):
            calls.append(args)
            return json.dumps({"artifacts": page})

        with tempfile.TemporaryDirectory() as temp, patch.object(downloader, "MAX_ARTIFACT_PAGES", 3), patch.object(
            downloader, "_gh", side_effect=fake_gh,
        ):
            result = downloader.download_usage_artifacts("owner/repo", Path(temp))
        self.assertEqual(len(calls), 3)
        self.assertEqual(result["inventory_pages_scanned"], 3)
        self.assertTrue(result["inventory_truncated"])

    def test_inventory_rejects_invalid_repository_identity(self):
        with self.assertRaisesRegex(ValueError, "repository identity"):
            downloader.list_usage_artifacts("owner/private/repo")

    def test_inventory_is_bounded_by_count_and_total_bytes(self):
        payload = {
            "artifacts": [
                artifact(index, size=downloader.MAX_ARTIFACT_BYTES, run_id=1000 + index)
                for index in range(1, 101)
            ]
        }
        with patch.object(downloader, "_gh", return_value=json.dumps(payload)):
            result = downloader.list_usage_artifacts("owner/repo")
        self.assertEqual(len(result), downloader.MAX_TOTAL_BYTES // downloader.MAX_ARTIFACT_BYTES)
        self.assertLessEqual(sum(item["size_in_bytes"] for item in result), downloader.MAX_TOTAL_BYTES)


class ArtifactDownloadTests(unittest.TestCase):
    def test_download_uses_exact_artifact_name_but_does_not_publish_it(self):
        payload = {"artifacts": [artifact(11, name="gateway-api-usage-456-789")]}
        calls = []

        def fake_gh(args):
            calls.append(args)
            if args[0] == "api":
                return json.dumps(payload)
            destination = Path(args[args.index("--dir") + 1])
            (destination / "gateway-api-usage.json").write_text(
                json.dumps({"schema_version": 3}), encoding="utf-8",
            )
            return ""

        with tempfile.TemporaryDirectory() as temp, patch.object(downloader, "_gh", side_effect=fake_gh):
            result = downloader.download_usage_artifacts("owner/repo", Path(temp))
        download_call = next(item for item in calls if item[0] == "run")
        self.assertEqual(download_call[download_call.index("--name") + 1], "gateway-api-usage-456-789")
        self.assertTrue(result["artifacts"][0]["downloaded"])
        self.assertNotIn("artifact_name", result["artifacts"][0])

    def test_latest_candidate_artifact_is_copied_to_stable_path(self):
        payload = {
            "artifacts": [
                artifact(21, name="gateway-api-usage-21-900"),
                artifact(22, name="gateway-admission-candidates-901",
                         created_at="2026-12-20T00:02:00Z"),
                artifact(23, name="gateway-admission-candidates-899",
                         created_at="2026-12-19T23:59:00Z"),
            ]
        }
        calls = []

        def fake_gh(args):
            calls.append(args)
            if args[0] == "api":
                return json.dumps(payload)
            destination = Path(args[args.index("--dir") + 1])
            name = args[args.index("--name") + 1]
            filename = (
                "gateway-admission-candidates.json"
                if name.startswith("gateway-admission-candidates-")
                else "gateway-api-usage.json"
            )
            (destination / filename).write_text(
                json.dumps({"schema_version": 1}), encoding="utf-8",
            )
            return ""

        with tempfile.TemporaryDirectory() as temp, patch.object(downloader, "_gh", side_effect=fake_gh):
            result = downloader.download_usage_artifacts("owner/repo", Path(temp))
            latest = Path(temp) / "candidates" / "latest.json"
            self.assertTrue(latest.is_file())
            self.assertTrue(result["candidate_artifact_downloaded"])
            candidate_calls = [
                call for call in calls
                if call[0] == "run" and call[call.index("--name") + 1].startswith("gateway-admission-candidates-")
            ]
            self.assertEqual(len(candidate_calls), 1)
            self.assertEqual(candidate_calls[0][candidate_calls[0].index("--name") + 1],
                             "gateway-admission-candidates-901")
            self.assertNotIn("artifact_name", result["artifacts"][-1])
            self.assertNotIn("gateway-admission-candidates-901", json.dumps(result))

    def test_requested_candidate_artifact_is_pinned_instead_of_newer_latest(self):
        payload = {
            "artifacts": [
                artifact(22, name="gateway-admission-candidates-901",
                         created_at="2026-12-20T00:02:00Z"),
                artifact(23, name="gateway-admission-candidates-899",
                         created_at="2026-12-19T23:59:00Z"),
            ]
        }
        calls = []

        def fake_gh(args):
            calls.append(args)
            if args[0] == "api":
                return json.dumps(payload)
            destination = Path(args[args.index("--dir") + 1])
            (destination / "gateway-admission-candidates.json").write_text(
                json.dumps({"artifact_id": 23}), encoding="utf-8",
            )
            return ""

        with tempfile.TemporaryDirectory() as temp, patch.object(downloader, "_gh", side_effect=fake_gh):
            result = downloader.download_usage_artifacts(
                "owner/repo", Path(temp), candidate_artifact_id=23,
            )
            latest = json.loads((Path(temp) / "candidates" / "latest.json").read_text())
        candidate_calls = [
            call for call in calls
            if call[0] == "run" and call[call.index("--name") + 1].startswith("gateway-admission-candidates-")
        ]
        self.assertEqual(len(candidate_calls), 1)
        self.assertEqual(candidate_calls[0][candidate_calls[0].index("--name") + 1],
                         "gateway-admission-candidates-899")
        self.assertEqual(latest["artifact_id"], 23)
        self.assertTrue(result["candidate_artifact_downloaded"])
        self.assertEqual(result["artifacts"][-1]["artifact_id"], 23)

    def test_requested_candidate_artifact_must_exist_in_bounded_unexpired_inventory(self):
        payload = {"artifacts": [artifact(22, name="gateway-admission-candidates-901")]}
        with patch.object(downloader, "_gh", return_value=json.dumps(payload)):
            with self.assertRaisesRegex(ValueError, "requested candidate artifact ID"):
                downloader.list_usage_artifacts("owner/repo", candidate_artifact_id=99)

    def test_failed_or_malformed_artifact_download_is_skipped(self):
        payload = {"artifacts": [artifact(12)]}

        def fake_gh(args):
            if args[0] == "api":
                return json.dumps(payload)
            destination = Path(args[args.index("--dir") + 1])
            (destination / "unexpected.json").write_text("{}", encoding="utf-8")
            return ""

        with tempfile.TemporaryDirectory() as temp, patch.object(downloader, "_gh", side_effect=fake_gh):
            result = downloader.download_usage_artifacts("owner/repo", Path(temp))
            self.assertFalse(result["artifacts"][0]["downloaded"])
            self.assertEqual(list(Path(temp).rglob("*.json")), [])

    def test_cli_download_failure_does_not_emit_artifact_name_in_manifest(self):
        payload = {"artifacts": [artifact(13, name="gateway-api-usage-999-888")]}

        def fake_gh(args):
            if args[0] == "api":
                return json.dumps(payload)
            raise subprocess.CalledProcessError(1, ["gh", *args])

        with tempfile.TemporaryDirectory() as temp, patch.object(downloader, "_gh", side_effect=fake_gh):
            result = downloader.download_usage_artifacts("owner/repo", Path(temp))
        self.assertFalse(result["artifacts"][0]["downloaded"])
        self.assertNotIn("gateway-api-usage-999-888", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
