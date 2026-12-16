"""Deterministic tests for exact-head CI formatter patch application."""
from __future__ import annotations

import base64
import hashlib
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway.api_contract import MARKER, parse_request
from gateway.api_executor import (
    TaskError,
    _apply_ci_patch_artifact,
    _parse_ci_patch_metadata,
    _validate_ci_patch_paths,
    _verify_ci_patch_readback,
)

REPOSITORY = "mojtaba-arvin/ai-service-marketplace"
HEAD = "a" * 40
PATCH = """diff --git a/apps/mobile-customer/lib/src/app.dart b/apps/mobile-customer/lib/src/app.dart
--- a/apps/mobile-customer/lib/src/app.dart
+++ b/apps/mobile-customer/lib/src/app.dart
@@ -1 +1 @@
-old
+new
""".encode()
METADATA = (
    "pull_request=889\n"
    f"head_sha={HEAD}\n"
    "head_branch=work/issue-338-execution\n"
    "workflow_run_id=49741457708\n"
).encode()


def request(*, overrides=None, request_id="gateway-20261216-7136-889"):
    params = {
        "pull_number": 889,
        "expected_head_sha": HEAD,
        "expected_branch": "work/issue-338-execution",
        "artifact_id": 16972322624,
        "artifact_run_id": 49741859035,
        "artifact_name": "dart-format-pr-889-run-49741457708",
        "expected_source_run_id": 49741457708,
        "patch_sha256": hashlib.sha256(PATCH).hexdigest(),
        "metadata_sha256": hashlib.sha256(METADATA).hexdigest(),
        "allowed_path_prefix": "apps/mobile-customer/",
    }
    params.update(overrides or {})
    payload = {
        "schema_version": 1,
        "request_id": request_id,
        "operation": "rest.pull_requests.apply_artifact_patch",
        "target": {"repository": REPOSITORY},
        "params": params,
    }
    import json
    return parse_request(MARKER + "\n" + json.dumps(payload))


class ArtifactMetadataAndPathTests(unittest.TestCase):
    def test_exact_metadata_fields_are_parsed(self):
        parsed = _parse_ci_patch_metadata(METADATA)
        self.assertEqual(parsed["pull_request"], "889")
        self.assertEqual(parsed["head_sha"], HEAD)
        self.assertEqual(parsed["head_branch"], "work/issue-338-execution")
        self.assertEqual(parsed["workflow_run_id"], "49741457708")

    def test_duplicate_or_extra_metadata_fields_are_rejected(self):
        with self.assertRaises(TaskError):
            _parse_ci_patch_metadata(METADATA + b"pull_request=890\n")
        with self.assertRaises(TaskError):
            _parse_ci_patch_metadata(METADATA + b"unexpected=value\n")

    def test_only_existing_dart_files_under_the_explicit_prefix_are_allowed(self):
        self.assertEqual(
            _validate_ci_patch_paths(PATCH, "apps/mobile-customer/"),
            ["apps/mobile-customer/lib/src/app.dart"],
        )
        with self.assertRaises(TaskError):
            _validate_ci_patch_paths(PATCH, "apps/mobile-pro/")

    def test_path_traversal_and_malformed_patch_are_rejected(self):
        traversal = PATCH.replace(
            b"apps/mobile-customer/lib/src/app.dart",
            b"apps/mobile-customer/../mobile-pro/lib/app.dart",
        )
        with self.assertRaises(TaskError):
            _validate_ci_patch_paths(traversal, "apps/mobile-customer/")
        with self.assertRaises(TaskError):
            _validate_ci_patch_paths(b"not a unified diff", "apps/mobile-customer/")


class ApplyArtifactPatchGuardTests(unittest.TestCase):
    def pull(self, *, head=HEAD, branch="work/issue-338-execution"):
        return {
            "number": 889,
            "state": "open",
            "merged": False,
            "head": {
                "sha": head,
                "ref": branch,
                "repo": {"full_name": REPOSITORY},
            },
            "base": {"ref": "main"},
            "body": "## AI assistance\nMaintainer-directed AI-assisted work.\n<!-- maintainer-directed-ai-work -->",
        }

    def _identity_policy_response(self):
        policy = "\n".join([
            "# Commit identity and attribution policy", "",
            "For maintainer-directed AI-assisted work, use the following Git author identity only after confirming that the exact email is verified on the maintainer's GitHub account:",
            "", "- Name: " + chr(96) + "Mojtaba Arvin" + chr(96),
            "- Email: " + chr(96) + "m.arvin@live.com" + chr(96), "",
        ])
        encoded = base64.b64encode(policy.encode()).decode()
        return {"encoding": "base64", "content": encoded[:40] + "\n" + encoded[40:]}

    def _candidate_commit(self, req, prior_request_id=None, sha="b" * 40):
        prior_request_id = prior_request_id or req.request_id
        message = (
            "chore(mobile): apply exact-head formatter artifact\n\n"
            + "Gateway-Request-ID: " + prior_request_id + "\n"
            + "Artifact-SHA256: " + req.params["patch_sha256"]
        )
        identity = {"name": "Mojtaba Arvin", "email": "m.arvin@live.com"}
        return {
            "sha": sha,
            "commit": {"message": message, "author": identity, "committer": identity},
            "parents": [{"sha": req.params["expected_head_sha"]}],
            "files": [{"filename": "apps/mobile-customer/lib/src/app.dart", "status": "modified"}],
        }

    def _recovery_client(self, req, prior_request_id=None, checks=None):
        candidate = self._candidate_commit(req, prior_request_id)
        current_sha = candidate["sha"]
        class Client:
            def get(inner, path):
                if path.endswith("/pulls/889"):
                    return ApplyArtifactPatchGuardTests.pull(self, head=current_sha)
                if path == "/repos/" + REPOSITORY:
                    return {"default_branch": "main"}
                if "/compare/" in path:
                    return {"ahead_by": 1, "behind_by": 0, "commits": [candidate]}
                if path.endswith("/commits/" + current_sha):
                    return candidate
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    return ApplyArtifactPatchGuardTests._identity_policy_response(self)
                if path.endswith("/git/ref/heads/work/issue-338-execution"):
                    return {"object": {"sha": current_sha}}
                raise AssertionError(path)

            def paginate(inner, path):
                return checks or [{"name": "Check Dart formatting", "status": "completed", "conclusion": "success"}]
        return Client()

    def test_duplicate_request_is_idempotent_when_head_commit_has_both_markers(self):
        req = request()
        result = _apply_ci_patch_artifact(
            self._recovery_client(req), req, "app-token",
            actor_id=6056661, actor_login="mojtaba-arvin",
        )
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["already_applied"])
        self.assertTrue(result["data"]["commit_parent_verified"])
        self.assertTrue(result["data"]["commit_identity_verified"])

    def test_ambiguous_write_retry_recovers_for_prior_request_with_same_exact_artifact(self):
        req = request(request_id="gateway-20261216-7136-recovery-889")
        prior_id = "aimarketplace-format-pr889-retry-20261216-01"
        result = _apply_ci_patch_artifact(
            self._recovery_client(req, prior_request_id=prior_id), req, "app-token",
            actor_id=6056661, actor_login="mojtaba-arvin",
        )
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["already_applied"])
        self.assertTrue(result["data"]["recovered_from_ambiguous_write"])
        self.assertEqual(result["data"]["applied_request_id"], prior_id)

    def test_ambiguous_write_recovery_reports_downstream_check_failures_as_partial(self):
        req = request(request_id="gateway-20261216-7136-recovery-889")
        prior_id = "aimarketplace-format-pr889-retry-20261216-01"
        checks = [{"name": "Analyze Flutter app", "status": "completed", "conclusion": "failure"}]
        result = _apply_ci_patch_artifact(
            self._recovery_client(req, prior_request_id=prior_id, checks=checks), req, "app-token",
            actor_id=6056661, actor_login="mojtaba-arvin",
        )
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["data"]["patch_applied"])
        self.assertTrue(result["data"]["checks_terminal"])


    def test_stale_head_without_matching_request_marker_fails_closed(self):
        req = request()

        class Client:
            def get(self, path):
                if path.endswith("/pulls/889"):
                    return ApplyArtifactPatchGuardTests.pull(self, head="b" * 40)
                if path == "/repos/" + REPOSITORY:
                    return {"default_branch": "main"}
                if "/compare/" in path:
                    return {"ahead_by": 1, "behind_by": 0, "commits": [{
                        "sha": "b" * 40,
                        "commit": {"message": "unrelated commit"},
                        "parents": [{"sha": HEAD}],
                    }]}
                raise AssertionError(path)

        result = _apply_ci_patch_artifact(Client(), req, "app-token", actor_id=6056661, actor_login="mojtaba-arvin")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "STALE_HEAD")

    def test_wrong_pr_branch_is_rejected_before_artifact_download(self):
        req = request()

        class Client:
            def get(self, path):
                if path.endswith("/pulls/889"):
                    return ApplyArtifactPatchGuardTests.pull(self, branch="wrong-branch")
                raise AssertionError("artifact must not be downloaded")

        with self.assertRaises(TaskError):
            _apply_ci_patch_artifact(Client(), req, "app-token")

    def test_non_force_push_conflict_is_reported_without_retry_or_force(self):
        req = request()
        new_sha = "c" * 40
        git_calls = []

        class Client:
            def get(self, path):
                if path.endswith("/pulls/889"):
                    return ApplyArtifactPatchGuardTests.pull(self)
                if path == "/repos/" + REPOSITORY:
                    return {"default_branch": "main"}
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    policy = "\n".join(["# Commit identity and attribution policy", "", "For maintainer-directed AI-assisted work, use the following Git author identity only after confirming that the exact email is verified on the maintainer's GitHub account:", "", "- Name: " + chr(96) + "Mojtaba Arvin" + chr(96), "- Email: " + chr(96) + "m.arvin@live.com" + chr(96), ""])
                    encoded = base64.b64encode(policy.encode()).decode()
                    return {"encoding": "base64", "content": encoded[:40] + "\n" + encoded[40:]}
                if "/actions/runs/" in path:
                    return {
                        "repository": {"full_name": REPOSITORY},
                        "status": "completed",
                        "conclusion": "success",
                        "head_sha": "d" * 40,
                    }
                raise AssertionError(path)

            def paginate(self, path):
                return [{
                    "id": req.params["artifact_id"],
                    "name": req.params["artifact_name"],
                    "expired": False,
                    "size_in_bytes": 1000,
                }]

        def fake_run(command, **kwargs):
            if command[0] == "gh":
                root = Path(command[-1])
                root.mkdir(parents=True, exist_ok=True)
                (root / "dart-format.patch").write_bytes(PATCH)
                (root / "metadata.txt").write_bytes(METADATA)
                return subprocess.CompletedProcess(command, 0, "", "")
            git_calls.append(command)
            if command[1] == "clone":
                Path(command[-1]).mkdir(parents=True, exist_ok=True)
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[1:3] == ["rev-parse", "HEAD"]:
                count = sum(1 for item in git_calls if item[1:3] == ["rev-parse", "HEAD"])
                return subprocess.CompletedProcess(command, 0, HEAD if count == 1 else new_sha, "")
            if command[1:3] == ["diff", "--name-only"]:
                return subprocess.CompletedProcess(command, 0, "apps/mobile-customer/lib/src/app.dart", "")
            if command[1:3] == ["push", "origin"]:
                raise subprocess.CalledProcessError(1, command, output="", stderr="non-fast-forward")
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch("gateway.api_executor.subprocess.run", side_effect=fake_run):
            with self.assertRaises(TaskError):
                _apply_ci_patch_artifact(Client(), req, "app-token", actor_id=6056661, actor_login="mojtaba-arvin")
        push = next(item for item in git_calls if item[1:3] == ["push", "origin"])
        commit = next(item for item in git_calls if item[1:2] == ["commit"])
        self.assertIn("chore(mobile): apply exact-head formatter artifact", commit)
        self.assertNotIn("--force", push)
        self.assertIn("HEAD:refs/heads/work/issue-338-execution", push)


class ApplyArtifactPatchReadbackTests(unittest.TestCase):
    def test_waits_for_pr_head_to_catch_up_after_successful_branch_push(self):
        new_sha = "c" * 40
        ref_path = "/repos/" + REPOSITORY + "/git/ref/heads/work%2Fissue-338-execution"

        class Client:
            def __init__(self):
                self.ref_reads = 0
                self.pull_reads = 0

            def get(self, path):
                if path == ref_path:
                    self.ref_reads += 1
                    return {"object": {"sha": new_sha if self.ref_reads >= 2 else HEAD}}
                if path.endswith("/pulls/889"):
                    self.pull_reads += 1
                    return ApplyArtifactPatchGuardTests().pull(head=new_sha if self.pull_reads >= 3 else HEAD)
                raise AssertionError(path)

        client = Client()
        with patch("gateway.api_executor.time.sleep"):
            result = _verify_ci_patch_readback(client, "/repos/" + REPOSITORY + "/pulls/889", ref_path, "work/issue-338-execution", HEAD, new_sha)
        self.assertEqual(result["head"]["sha"], new_sha)
        self.assertGreaterEqual(client.ref_reads, 3)
        self.assertGreaterEqual(client.pull_reads, 3)

    def test_rejects_unexpected_branch_movement_after_push(self):
        ref_path = "/repos/" + REPOSITORY + "/git/ref/heads/work%2Fissue-338-execution"

        class Client:
            def get(self, path):
                if path == ref_path:
                    return {"object": {"sha": "d" * 40}}
                if path.endswith("/pulls/889"):
                    return ApplyArtifactPatchGuardTests().pull(head="d" * 40)
                raise AssertionError(path)

        with self.assertRaises(TaskError):
            _verify_ci_patch_readback(Client(), "/repos/" + REPOSITORY + "/pulls/889", ref_path, "work/issue-338-execution", HEAD, "c" * 40)


class ApplyArtifactPatchContractTests(unittest.TestCase):
    def test_operation_requests_only_the_required_scoped_permissions(self):
        req = request()
        self.assertEqual(req.permissions, {
            "actions": "read",
            "checks": "read",
            "contents": "write",
            "pull_requests": "read",
        })

    def test_contract_rejects_bad_digest_wrong_prefix_and_wrong_artifact_name(self):
        with self.assertRaises(TaskError):
            request(overrides={"patch_sha256": "not-a-digest"})
        with self.assertRaises(TaskError):
            request(overrides={"allowed_path_prefix": "apps/mobile-pro/"})
        with self.assertRaises(TaskError):
            request(overrides={"artifact_name": "wrong-artifact"})
