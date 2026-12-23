from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from io import BytesIO

from scripts.recover_operation_artifact import (
    parse_journal,
    request_payload,
    semantic_readback_matches,
)
from gateway.operation_recovery import RecoveryJournalError

REPOSITORY = "owner/target"


class OperationArtifactRecoveryTests(unittest.TestCase):
    def test_request_payload_requires_exact_gateway_marker(self):
        payload = {"request_id": "gateway-test", "target": {"repository": REPOSITORY}}
        body = "gateway-request:v1\n" + json.dumps(payload)
        self.assertEqual(request_payload(body), payload)
        with self.assertRaises(RecoveryJournalError):
            request_payload("not-a-gateway-request\n" + json.dumps(payload))

    def test_parse_journal_rejects_empty_malformed_and_oversized_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "journal.jsonl"
            path.write_text("", encoding="utf-8")
            with self.assertRaises(RecoveryJournalError):
                parse_journal(path)
            path.write_text("{bad json}\n", encoding="utf-8")
            with self.assertRaises(RecoveryJournalError):
                parse_journal(path)
            path.write_bytes(b"{}" * (2 * 1024 * 1024))
            with self.assertRaises(RecoveryJournalError):
                parse_journal(path)

    def test_semantic_readback_rechecks_exact_target_projection(self):
        observed = {"name": "release", "color": "ff0000"}
        encoded = json.dumps(observed, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        response = BytesIO(json.dumps(observed).encode())
        response.status = 200
        response.geturl = lambda: "https://api.github.com/repos/owner/target/labels/release"
        semantic = {
            "readback_path": "/repos/owner/target/labels/release",
            "fields": ["name", "color"],
            "projection_sha256": digest,
        }
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen", return_value=response):
            self.assertTrue(semantic_readback_matches("token", REPOSITORY, semantic))

    def test_semantic_readback_does_not_accept_cross_repository_or_changed_state(self):
        semantic = {
            "readback_path": "/repos/other/repo/labels/release",
            "fields": ["name"],
            "projection_sha256": "a" * 64,
        }
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen") as urlopen:
            self.assertFalse(semantic_readback_matches("token", REPOSITORY, semantic))
            urlopen.assert_not_called()

    def test_semantic_readback_supports_nested_verified_fields(self):
        observed = {"ref": "refs/heads/topic", "object": {"sha": "b" * 40}}
        projection = {"ref": observed["ref"], "object.sha": observed["object"]["sha"]}
        encoded = json.dumps(projection, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        response = BytesIO(json.dumps(observed).encode())
        response.status = 200
        response.geturl = lambda: "https://api.github.com/repos/owner/target/git/ref/heads/topic"
        semantic = {
            "readback_path": "/repos/owner/target/git/ref/heads/topic",
            "fields": ["ref", "object.sha"],
            "projection_sha256": hashlib.sha256(encoded).hexdigest(),
        }
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen", return_value=response):
            self.assertTrue(semantic_readback_matches("token", REPOSITORY, semantic))

    def test_semantic_readback_rejects_changed_current_projection(self):
        observed = {"name": "different", "color": "ff0000"}
        response = BytesIO(json.dumps(observed).encode())
        response.status = 200
        response.geturl = lambda: "https://api.github.com/repos/owner/target/labels/release"
        semantic = {
            "readback_path": "/repos/owner/target/labels/release",
            "fields": ["name", "color"],
            "projection_sha256": "a" * 64,
        }
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen", return_value=response):
            self.assertFalse(semantic_readback_matches("token", REPOSITORY, semantic))

    def test_delete_semantic_readback_rejects_404_from_untrusted_host(self):
        semantic = {
            "readback_path": "/repos/owner/target/git/ref/heads/old-branch",
            "fields": ["deleted"],
            "projection_sha256": hashlib.sha256(b'{"deleted":true}').hexdigest(),
        }
        error = HTTPError(
            "https://evil.invalid/repos/owner/target/git/ref/heads/old-branch",
            404, "Not Found", {}, BytesIO(b"{}"),
        )
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen", side_effect=error):
            self.assertFalse(semantic_readback_matches("token", REPOSITORY, semantic))

    def test_delete_semantic_readback_rejects_404_for_a_different_path(self):
        semantic = {
            "readback_path": "/repos/owner/target/git/ref/heads/old-branch",
            "fields": ["deleted"],
            "projection_sha256": hashlib.sha256(b'{"deleted":true}').hexdigest(),
        }
        error = HTTPError(
            "https://api.github.com/repos/owner/target/git/ref/heads/another-branch",
            404, "Not Found", {}, BytesIO(b"{}"),
        )
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen", side_effect=error):
            self.assertFalse(semantic_readback_matches("token", REPOSITORY, semantic))

    def test_delete_semantic_readback_accepts_only_exact_404(self):
        semantic = {
            "readback_path": "/repos/owner/target/git/ref/heads/old-branch",
            "fields": ["deleted"],
            "projection_sha256": hashlib.sha256(b'{"deleted":true}').hexdigest(),
        }
        error = HTTPError(
            "https://api.github.com/repos/owner/target/git/ref/heads/old-branch",
            404, "Not Found", {}, BytesIO(b"{}"),
        )
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen", side_effect=error):
            self.assertTrue(semantic_readback_matches("token", REPOSITORY, semantic))


if __name__ == "__main__":
    unittest.main()
