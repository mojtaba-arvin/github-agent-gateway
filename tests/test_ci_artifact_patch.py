from __future__ import annotations

import json
import unittest

from gateway.api_contract import MARKER, TaskError, parse_request, required_permissions_for_request
from gateway.api_executor import _parse_ci_patch_metadata, _validate_ci_patch_paths


class CIArtifactPatchContractTests(unittest.TestCase):
    def _params(self):
        return {
            "pull_number": 889,
            "expected_head_sha": "a" * 40,
            "expected_branch": "work/issue-338-execution",
            "artifact_id": 16972322624,
            "artifact_run_id": 49741859035,
            "artifact_name": "dart-format-pr-889-run-49741457708",
            "expected_source_run_id": 49741457708,
            "patch_sha256": "b" * 64,
            "metadata_sha256": "c" * 64,
            "allowed_path_prefix": "apps/mobile-customer/",
        }

    def _request(self, params=None):
        payload = {
            "schema_version": 1,
            "request_id": "gateway-20261216-ci-patch-0001",
            "operation": "rest.pull_requests.apply_artifact_patch",
            "target": {"repository": "mojtaba-arvin/ai-service-marketplace"},
            "params": params or self._params(),
        }
        return MARKER + "\n" + json.dumps(payload)

    def test_exact_mobile_patch_operation_and_minimum_permissions(self):
        request = parse_request(self._request())
        self.assertEqual(request.operation, "rest.pull_requests.apply_artifact_patch")
        self.assertEqual(required_permissions_for_request(request), {
            "actions": "read",
            "checks": "read",
            "contents": "write",
            "pull_requests": "read",
        })

    def test_rejects_artifact_identity_and_workspace_mismatches(self):
        cases = (
            {"pull_number": 892, "allowed_path_prefix": "apps/mobile-customer/"},
            {"allowed_path_prefix": "apps/"},
            {"artifact_name": "unrelated.zip"},
            {"expected_branch": "../main"},
            {"patch_sha256": "not-a-digest"},
        )
        for change in cases:
            params = {**self._params(), **change}
            with self.subTest(change=change), self.assertRaises(TaskError):
                parse_request(self._request(params))

    def test_metadata_binds_exact_pr_branch_head_and_source_run(self):
        raw = (
            b"pull_request=889\n"
            + b"head_sha=" + b"a" * 40 + b"\n"
            + b"head_branch=work/issue-338-execution\n"
            + b"workflow_run_id=49741457708\n"
        )
        metadata = _parse_ci_patch_metadata(raw)
        self.assertEqual(metadata["pull_request"], "889")
        self.assertEqual(metadata["head_branch"], "work/issue-338-execution")
        for invalid in (
            raw + b"pull_request=889\n",
            raw.replace(b"head_sha=", b"head_sha=\nhead_sha="),
            b"pull_request=889\nhead_sha=bad\n",
            b"pull_request=889\nhead_sha=a\nhead_branch=x\nworkflow_run_id=1\nextra=x\n",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(TaskError):
                _parse_ci_patch_metadata(invalid)

    def test_patch_paths_are_unique_dart_files_inside_exact_workspace(self):
        patch = (
            b"diff --git a/apps/mobile-customer/lib/session.dart b/apps/mobile-customer/lib/session.dart\n"
            b"index 1111111..2222222 100644\n"
            b"--- a/apps/mobile-customer/lib/session.dart\n"
            b"+++ b/apps/mobile-customer/lib/session.dart\n"
            b"@@ -1 +1 @@\n-old\n+new\n"
        )
        self.assertEqual(
            _validate_ci_patch_paths(patch, "apps/mobile-customer/"),
            ["apps/mobile-customer/lib/session.dart"],
        )

    def test_rejects_traversal_wrong_workspace_duplicate_and_non_dart_patch(self):
        samples = (
            b"diff --git a/apps/mobile-customer/../main.dart b/apps/mobile-customer/../main.dart\n",
            b"diff --git a/apps/mobile-pro/lib/main.dart b/apps/mobile-pro/lib/main.dart\n",
            (
                b"diff --git a/apps/mobile-customer/lib/a.dart b/apps/mobile-customer/lib/a.dart\n"
                b"diff --git a/apps/mobile-customer/lib/a.dart b/apps/mobile-customer/lib/a.dart\n"
            ),
            b"diff --git a/apps/mobile-customer/lib/a.txt b/apps/mobile-customer/lib/a.txt\n",
            b"GIT binary patch\ndiff --git a/apps/mobile-customer/lib/a.dart b/apps/mobile-customer/lib/a.dart\n",
            b"diff --git a/apps/mobile-customer/lib/a.dart b/apps/mobile-customer/lib/b.dart\n",
        )
        for patch in samples:
            with self.subTest(patch=patch), self.assertRaises(TaskError):
                _validate_ci_patch_paths(patch, "apps/mobile-customer/")


if __name__ == "__main__":
    unittest.main()
