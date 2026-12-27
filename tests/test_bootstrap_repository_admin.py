from __future__ import annotations

import base64
import json
import unittest
from types import SimpleNamespace

from gateway.api_executor import GitHubAPIError
from gateway.bootstrap_repository_admin import execute
from gateway.bootstrap_repository_admin_apply import (
    BRANCH_NAME_POLICY_VALIDATOR_BLOB_SHA,
    BRANCH_NAME_POLICY_WORKFLOW_BLOB_SHA,
    BRANCH_NAME_VALIDATOR_PATTERN,
)

MERGE_SHA = "a" * 40
GATEWAY_SHA = "b" * 40


class AuditClient:
    def __init__(self, permissions=None):
        self.permissions = permissions or {"contents": "write", "pull_requests": "read", "administration": "read"}
        manifest = {
            "repository": "mojtaba-arvin/resilient-delivery",
            "schema_version": 2,
            "repository_administration": {"desired": {
                "allow_auto_merge": True, "delete_branch_on_merge": True,
                "merge_methods": "PRESERVE_EXISTING", "rulesets": "PRESERVE_EXISTING",
            }},
        }
        self.manifest = base64.b64encode(json.dumps(manifest).encode()).decode()

    def request(self, method, path):
        return ({"id": 55, "app_id": 77, "permissions": self.permissions}, {})

    def get(self, path):
        if path.endswith("/pulls/12"):
            return {"state": "closed", "merged": True, "merge_commit_sha": MERGE_SHA,
                    "base": {"ref": "main", "repo": {"full_name": "mojtaba-arvin/resilient-delivery"}}}
        if path.endswith("/commits/" + MERGE_SHA):
            return {"sha": MERGE_SHA}
        if "/contents/bootstrap-manifest.json?" in path:
            return {"encoding": "base64", "content": self.manifest, "sha": "c" * 40}
        if "/contents/.github/workflows/branch-name-enforcement.yml?" in path:
            workflow = (
                "name: Branch name enforcement\n"
                "on:\n  create:\n"
                "permissions:\n  contents: read\n"
                "jobs:\n  enforce:\n    permissions:\n      contents: write\n"
                "      - name: Checkout the default branch policy\n"
                "        persist-credentials: false\n"
                "      - name: Remove non-canonical branch refs\n"
                "        run: python3 scripts/enforce_branch_name.py\n"
            ).encode()
            return {"encoding": "base64", "content": base64.b64encode(workflow).decode(), "sha": BRANCH_NAME_POLICY_WORKFLOW_BLOB_SHA}
        if "/contents/scripts/enforce_branch_name.py?" in path:
            validator = (
                "import re\n"
                "BRANCH_NAME_RE = re.compile(\n"
                f"    {BRANCH_NAME_VALIDATOR_PATTERN!r}\n"
                ")\n"
                "def valid_branch_name(name):\n"
                "    return name == \"main\" or BRANCH_NAME_RE.fullmatch(name) is not None\n"
            ).encode()
            return {"encoding": "base64", "content": base64.b64encode(validator).decode(), "sha": BRANCH_NAME_POLICY_VALIDATOR_BLOB_SHA}
        if path.endswith("/protection"):
            raise GitHubAPIError(404, "Branch protection not configured")
        raise AssertionError(path)

    def paginate(self, path):
        return [{"id": 4, "name": "required-checks", "enforcement": "active", "rules": []}]


def request():
    return SimpleNamespace(request_id="audit-request-01",
        repository="mojtaba-arvin/resilient-delivery",
        params={"merged_pr_number": 12, "merge_sha": MERGE_SHA})


class BootstrapRepositoryAdminTests(unittest.TestCase):
    def test_audit_emits_normalized_evidence(self):
        result = execute(request(), client=AuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main",
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "allow_auto_merge": True, "delete_branch_on_merge": True, "allow_merge_commit": True,
                "allow_rebase_merge": True, "allow_squash_merge": True},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=GATEWAY_SHA)
        data = result["data"]
        self.assertEqual((data["audit_status"], data["status"]), ("OBSERVED", "MATCH"))
        self.assertTrue(data["settings"]["allow_auto_merge"])
        self.assertEqual(data["branch_protection_state"], "NOT_CONFIGURED")
        self.assertEqual(data["branch_enforcement"]["status"], "POST_CREATE_CLEANUP_VERIFIED")
        self.assertFalse(data["branch_enforcement"]["pre_create_blocking"])
        self.assertEqual(data["rulesets"], "PRESERVED")
        self.assertEqual(data["gateway_sha"], GATEWAY_SHA)
        self.assertEqual(len(data["rulesets_sha256"]), 64)
        self.assertEqual(data["manifest_blob_sha"], "c" * 40)
        self.assertFalse(data["mutation_performed"])
        self.assertFalse(data["gh024_requested"])

    def test_post_create_guard_requires_exact_pinned_source_blobs(self):
        class MismatchedGuardAuditClient(AuditClient):
            def get(self, path):
                result = super().get(path)
                if "/contents/.github/workflows/branch-name-enforcement.yml?" in path:
                    result["sha"] = "0" * 40
                return result

        result = execute(request(), client=MismatchedGuardAuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main",
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "allow_auto_merge": True, "delete_branch_on_merge": True, "allow_merge_commit": True,
                "allow_rebase_merge": True, "allow_squash_merge": True},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=GATEWAY_SHA)
        self.assertEqual(result["data"]["branch_enforcement"]["status"], "NOT_CONFIGURED")
        self.assertFalse(result["data"]["branch_enforcement"]["pinned_blob_shas_verified"])

    def test_audit_accepts_line_wrapped_contents_api_base64(self):
        class WrappedContentsAuditClient(AuditClient):
            def get(self, path):
                result = super().get(path)
                if "/contents/.github/workflows/branch-name-enforcement.yml?" in path or "/contents/scripts/enforce_branch_name.py?" in path:
                    encoded = result["content"]
                    result["content"] = "\\r\\n".join(
                        encoded[index:index + 64] for index in range(0, len(encoded), 64)
                    ) + "\\r\\n"
                return result

        result = execute(request(), client=WrappedContentsAuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main",
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "allow_auto_merge": True, "delete_branch_on_merge": True, "allow_merge_commit": True,
                "allow_rebase_merge": True, "allow_squash_merge": True},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=GATEWAY_SHA)
        data = result["data"]
        self.assertEqual(data["branch_enforcement"]["status"], "POST_CREATE_CLEANUP_VERIFIED")
        self.assertTrue(data["branch_enforcement"]["pinned_blob_shas_verified"])
        self.assertEqual(data["status"], "MATCH")

    def test_invalid_contents_api_base64_fails_closed(self):
        class InvalidBase64AuditClient(AuditClient):
            def get(self, path):
                result = super().get(path)
                if "/contents/.github/workflows/branch-name-enforcement.yml?" in path:
                    result["content"] = "%%%not-base64%%%"
                return result

        result = execute(request(), client=InvalidBase64AuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main",
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "allow_auto_merge": True, "delete_branch_on_merge": True, "allow_merge_commit": True,
                "allow_rebase_merge": True, "allow_squash_merge": True},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=GATEWAY_SHA)
        self.assertEqual(result["data"]["branch_enforcement"]["status"], "NOT_CONFIGURED")
        self.assertEqual(result["data"]["branch_enforcement"]["error_type"], "Error")

    def test_missing_guard_file_fails_closed(self):
        class MissingGuardAuditClient(AuditClient):
            def get(self, path):
                if "/contents/.github/workflows/branch-name-enforcement.yml?" in path:
                    raise GitHubAPIError(404, "Guard workflow not found")
                return super().get(path)

        result = execute(request(), client=MissingGuardAuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main",
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "allow_auto_merge": True, "delete_branch_on_merge": True, "allow_merge_commit": True,
                "allow_rebase_merge": True, "allow_squash_merge": True},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=GATEWAY_SHA)
        self.assertEqual(result["data"]["branch_enforcement"]["status"], "NOT_CONFIGURED")
        self.assertEqual(result["data"]["branch_enforcement"]["error_type"], "GitHubAPIError")

    def test_forbidden_repository_admin_read_is_reported(self):
        class ForbiddenAuditClient(AuditClient):
            def paginate(self, path):
                raise GitHubAPIError(403, "Administration read denied")
        result = execute(request(), client=ForbiddenAuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main",
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "allow_auto_merge": True, "delete_branch_on_merge": True, "allow_merge_commit": True,
                "allow_rebase_merge": True, "allow_squash_merge": True},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=GATEWAY_SHA)
        self.assertEqual(result["data"]["status"], "FORBIDDEN")
        self.assertEqual(result["data"]["reason"], "ADMINISTRATION_READ_FAILED")

    def test_missing_gateway_sha_is_unknown(self):
        result = execute(request(), client=AuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main"},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=None)
        self.assertEqual(result["data"]["status"], "UNKNOWN")
        self.assertEqual(result["data"]["reason"], "GATEWAY_SOURCE_SHA_UNAVAILABLE")



    def test_audit_accepts_valid_merged_pr_into_non_default_branch(self):
        class DevelopMergeAuditClient(AuditClient):
            def get(self, path):
                result = super().get(path)
                if path.endswith("/pulls/12"):
                    result["base"]["ref"] = "develop"
                return result
        result = execute(request(), client=DevelopMergeAuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main",
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "allow_auto_merge": True, "delete_branch_on_merge": True, "allow_merge_commit": True,
                "allow_rebase_merge": True, "allow_squash_merge": True},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=GATEWAY_SHA)
        data = result["data"]
        self.assertEqual((data["audit_status"], data["status"]), ("OBSERVED", "MATCH"))
        self.assertEqual(data["default_branch"], "main")
        self.assertEqual(data["merged_pr_base_branch"], "develop")


    def test_incomplete_repository_settings_read_is_unknown_even_for_legacy_manifest(self):
        class LegacyManifestAuditClient(AuditClient):
            def __init__(self):
                super().__init__()
                manifest = {
                    "repository": "mojtaba-arvin/resilient-delivery",
                    "schema_version": 2,
                    "repository_administration": {"desired": None},
                }
                self.manifest = base64.b64encode(json.dumps(manifest).encode()).decode()

        result = execute(request(), client=LegacyManifestAuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main",
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "allow_auto_merge": None, "delete_branch_on_merge": True, "allow_merge_commit": True,
                "allow_rebase_merge": True, "allow_squash_merge": True},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=GATEWAY_SHA)
        data = result["data"]
        self.assertEqual((data["audit_status"], data["status"]), ("UNKNOWN", "UNKNOWN"))
        self.assertEqual(data["reason"], "INCOMPLETE_REPOSITORY_SETTINGS_READ")
        self.assertIsNone(data["desired"])
        self.assertIsNone(data["observed"]["settings"]["allow_auto_merge"])

    def test_complete_settings_read_with_legacy_manifest_is_not_configured(self):
        class LegacyManifestAuditClient(AuditClient):
            def __init__(self):
                super().__init__()
                manifest = {
                    "repository": "mojtaba-arvin/resilient-delivery",
                    "schema_version": 2,
                    "repository_administration": {"desired": None},
                }
                self.manifest = base64.b64encode(json.dumps(manifest).encode()).decode()

        result = execute(request(), client=LegacyManifestAuditClient(),
            target_info={"full_name": "mojtaba-arvin/resilient-delivery", "id": 123, "default_branch": "main",
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "allow_auto_merge": True, "delete_branch_on_merge": False, "allow_merge_commit": True,
                "allow_rebase_merge": True, "allow_squash_merge": True},
            repository_id=123, target_app_id=77, target_installation_id=55, gateway_sha=GATEWAY_SHA)
        data = result["data"]
        self.assertEqual((data["audit_status"], data["status"]), ("NOT_CONFIGURED", "NOT_CONFIGURED"))
        self.assertEqual(data["reason"], "LEGACY_MANIFEST_HAS_NO_REPOSITORY_ADMINISTRATION_CONTRACT")
        self.assertIsNone(data["desired"])
        self.assertTrue(all(type(value) is bool for value in data["observed"]["settings"].values()))


if __name__ == "__main__":
    unittest.main()
