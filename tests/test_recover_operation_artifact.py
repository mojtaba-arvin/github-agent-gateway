from __future__ import annotations

import hashlib
import io
import unittest
import urllib.error
from unittest.mock import patch

from scripts.recover_operation_artifact import semantic_readback_matches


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


if __name__ == "__main__":
    unittest.main()
