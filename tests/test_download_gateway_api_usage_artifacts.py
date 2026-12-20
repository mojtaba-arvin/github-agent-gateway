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
            ]
        }
        with patch.object(downloader, "_gh", return_value=json.dumps(payload)):
            result = downloader.list_usage_artifacts("owner/repo")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["artifact_id"], 1)
        self.assertEqual(result[0]["artifact_name"], "gateway-api-usage-12-1001")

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
            self.assertEqual(list(Path(temp).rglob("*")), [])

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
