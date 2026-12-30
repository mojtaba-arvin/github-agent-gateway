from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import unittest

from gateway.branch_policy import (
    AI_SERVICE_MARKETPLACE_POLICY,
    BranchPolicyError,
    match_target_branch_policy,
    verify_target_branch_policy_source,
)

REPOSITORY = "mojtaba-arvin/ai-service-marketplace"
FIXTURE = Path(__file__).parent / "fixtures" / "ai-service-marketplace-validate_branch_name.py"


class TargetBranchPolicyMatchingTests(unittest.TestCase):
    def test_only_new_consumer_policy_rules_are_supported_for_creation(self):
        cases = {
            "work/issue-12-execution": "issue-execution",
            "work/issue-12-recovery-2": "issue-recovery",
            "docs/issue-12-acceptance": "documentation-acceptance",
            "chore/issue-12-bootstrap-update-012345abcdef": "generated-bootstrap-update",
            "chore/issue-12-template-update-012345abcdef": "generated-bootstrap-update",
            "feat/issue-12-bootstrap-adoption-012345abcdef": "generated-bootstrap-adoption",
        }
        for branch_name, expected_rule in cases.items():
            with self.subTest(branch_name=branch_name):
                evidence = match_target_branch_policy(
                    REPOSITORY, branch_name, AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha
                )
                self.assertEqual(evidence["matched_rule_id"], expected_rule)
                self.assertEqual(evidence["source_path"], "scripts/validate_branch_name.py")
                self.assertEqual(evidence["source_blob_sha"], AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha)

    def test_reserved_legacy_and_default_refs_are_not_new_branch_names(self):
        for branch_name in (
            "main",
            "ci/issue-581-maintainer-authorized-workflow-change-path",
            "chore/issue-962-template-update-0-2-23",
            "docs/issue-1019-accept-price-004",
            "work/issue-12-execution-extra",
            "work/issue-0-execution",
            "docs/issue-12-acceptance-extra",
        ):
            with self.subTest(branch_name=branch_name), self.assertRaises(BranchPolicyError):
                match_target_branch_policy(
                    REPOSITORY, branch_name, AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha
                )

    def test_exact_source_blob_pin_is_required(self):
        for expected in (None, "", "0" * 40, AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha.upper()):
            with self.subTest(expected=expected), self.assertRaises(BranchPolicyError):
                match_target_branch_policy(REPOSITORY, "work/issue-12-execution", expected)

    def test_fixture_is_the_exact_pinned_git_blob(self):
        source = FIXTURE.read_bytes()
        git_blob = b"blob " + str(len(source)).encode("ascii") + b"\0" + source
        self.assertEqual(
            hashlib.sha1(git_blob, usedforsecurity=False).hexdigest(),
            AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha,
        )


class TargetBranchPolicySourceVerificationTests(unittest.TestCase):
    def setUp(self):
        self.source = FIXTURE.read_bytes()
        self.calls = []

    def request_json(self, path):
        self.calls.append(path)
        if path == f"/repos/{REPOSITORY}":
            return {"full_name": REPOSITORY, "default_branch": "main", "private": False}
        if path == f"/repos/{REPOSITORY}/contents/scripts/validate_branch_name.py?ref=main":
            return {
                "type": "file",
                "encoding": "base64",
                "sha": AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha,
                "content": base64.b64encode(self.source).decode("ascii"),
            }
        raise AssertionError(f"unexpected GitHub API path: {path}")

    def test_live_source_is_verified_and_exact_rule_is_returned(self):
        evidence = verify_target_branch_policy_source(
            REPOSITORY,
            "docs/issue-123-acceptance",
            AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha,
            request_json=self.request_json,
        )
        self.assertEqual(self.calls, [
            f"/repos/{REPOSITORY}",
            f"/repos/{REPOSITORY}/contents/scripts/validate_branch_name.py?ref=main",
        ])
        self.assertTrue(evidence["verified"])
        self.assertEqual(evidence["source_ref"], "main")
        self.assertEqual(evidence["matched_rule_id"], "documentation-acceptance")
        self.assertEqual(evidence["branch_name"], "docs/issue-123-acceptance")

    def test_changed_source_fails_closed_before_branch_creation(self):
        def changed_source(path):
            if path == f"/repos/{REPOSITORY}":
                return {"full_name": REPOSITORY, "default_branch": "main", "private": False}
            return {
                "type": "file",
                "encoding": "base64",
                "sha": "0" * 40,
                "content": base64.b64encode(b"changed").decode("ascii"),
            }

        with self.assertRaisesRegex(BranchPolicyError, "does not match the pinned blob"):
            verify_target_branch_policy_source(
                REPOSITORY,
                "work/issue-123-execution",
                AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha,
                request_json=changed_source,
            )

    def test_unavailable_source_fails_closed(self):
        def unavailable(_path):
            raise RuntimeError("unavailable")

        with self.assertRaisesRegex(BranchPolicyError, "could not be established"):
            verify_target_branch_policy_source(
                REPOSITORY,
                "work/issue-123-execution",
                AI_SERVICE_MARKETPLACE_POLICY.source_blob_sha,
                request_json=unavailable,
            )


if __name__ == "__main__":
    unittest.main()
