from __future__ import annotations

import hashlib
import io
import json
import unittest
from pathlib import Path
import urllib.error
from unittest.mock import patch

from gateway.operation_recovery import RecoveryJournalError
from scripts.recover_operation_artifact import download_mutation_journal, semantic_readback_matches


class SemanticReadbackTests(unittest.TestCase):
    def setUp(self):
        self.path = "/repos/owner/target/git/ref/heads/old"
        self.semantic = {
            "readback_path": self.path,
            "fields": ["deleted"],
            "projection_sha256": hashlib.sha256(b'{"deleted":true}').hexdigest(),
        }

    def test_exact_api_404_is_accepted_as_delete_evidence(self):
        error = urllib.error.HTTPError(
            "https://api.github.com" + self.path,
            404, "Not Found", {}, io.BytesIO(b'{"message":"Not Found"}'),
        )
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen", side_effect=error):
            self.assertTrue(semantic_readback_matches("token", "owner/target", self.semantic))

    def test_404_from_different_path_is_not_delete_evidence(self):
        error = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/target/git/ref/heads/other",
            404, "Not Found", {}, io.BytesIO(b'{"message":"Not Found"}'),
        )
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen", side_effect=error):
            self.assertFalse(semantic_readback_matches("token", "owner/target", self.semantic))

    def test_404_from_untrusted_host_is_not_delete_evidence(self):
        error = urllib.error.HTTPError(
            "https://example.invalid" + self.path,
            404, "Not Found", {}, io.BytesIO(b'{"message":"Not Found"}'),
        )
        with patch("scripts.recover_operation_artifact.urllib.request.urlopen", side_effect=error):
            self.assertFalse(semantic_readback_matches("token", "owner/target", self.semantic))



class MutationArtifactDownloadTests(unittest.TestCase):
    def test_download_returns_validated_records_and_digest_after_temp_cleanup(self):
        repository = "mojtaba-arvin/github-agent-gateway"
        artifact_name = "gateway-mutation-journal-15167-51736091401"
        record = {"schema_version": 1, "event": "mutation_started", "mutation": {"sequence": 1}}
        raw = (json.dumps(record, sort_keys=True) + "\\n").encode("utf-8")

        def fake_run(command, **kwargs):
            root = Path(command[command.index("--dir") + 1])
            artifact_dir = root / artifact_name
            artifact_dir.mkdir(parents=True)
            (artifact_dir / "gateway-execution-journal.jsonl").write_bytes(raw)

        with patch("scripts.recover_operation_artifact.subprocess.run", side_effect=fake_run):
            records, digest = download_mutation_journal(51736091401, repository, artifact_name)

        self.assertEqual(records, [record])
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())

    def test_download_fails_closed_when_artifact_has_no_journal(self):
        def fake_run(command, **kwargs):
            Path(command[command.index("--dir") + 1]).mkdir(parents=True, exist_ok=True)

        with patch("scripts.recover_operation_artifact.subprocess.run", side_effect=fake_run):
            with self.assertRaises(RecoveryJournalError):
                download_mutation_journal(
                    51736091401,
                    "mojtaba-arvin/github-agent-gateway",
                    "gateway-mutation-journal-15167-51736091401",
                )


if __name__ == "__main__":
    unittest.main()
