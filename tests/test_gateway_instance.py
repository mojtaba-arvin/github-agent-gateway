from __future__ import annotations

import hashlib
import unittest

from gateway.instance import (
    GATEWAY_IDENTITY_MISMATCH,
    GATEWAY_INSTANCE_NOT_FOUND,
    GATEWAY_INSTANCE_UNCONFIGURED,
    GATEWAY_INSTALLATION_NOT_VERIFIED,
    GATEWAY_PERMISSION_INSUFFICIENT,
    GATEWAY_REF_NOT_VERIFIED,
    GATEWAY_SKILL_VERSION_MISMATCH,
    GATEWAY_VISIBILITY_NOT_ALLOWED,
    build_bootstrap_child_result,
    qualify_gateway_instance,
)

CONFIG = {
    "schema_version": 1,
    "gateway_repository": "operator/gateway",
    "gateway_repository_id": 12345,
    "gateway_app_id": 67890,
    "gateway_ref": "a" * 40,
    "gateway_visibility": "private",
    "gateway_skill_version": "1.2.3",
}

EVIDENCE = {
    "gateway_repository": {"id": 12345, "full_name": "operator/gateway-renamed", "visibility": "private"},
    "gateway_locator_resolution": {"id": 12345, "full_name": "operator/gateway-renamed"},
    "gateway_commit": {"sha": "a" * 40},
    "gateway_skill_version": "1.2.3",
    "target_repository": {"id": 98765, "full_name": "target/project", "visibility": "private"},
    "target_installation": {
        "installed": True,
        "installation_id": 45678,
        "app_id": 67890,
        "repository_id": 98765,
        "permissions": {"contents": "write", "issues": "read"},
    },
}


class GatewayInstanceQualificationTests(unittest.TestCase):
    def test_unconfigured_operator_input_fails_without_guessing(self):
        result = qualify_gateway_instance({
            "schema_version": 1, "gateway_repository": None,
            "gateway_repository_id": None, "gateway_ref": None,
            "gateway_visibility": None, "gateway_skill_version": None,
        }, {})
        self.assertEqual(result["status"], GATEWAY_INSTANCE_UNCONFIGURED)
        self.assertFalse(result["qualified"])

    def test_missing_live_repository_evidence_is_structured(self):
        self.assertEqual(qualify_gateway_instance(CONFIG, {})["status"], GATEWAY_INSTANCE_NOT_FOUND)

    def test_repository_id_is_authoritative_across_rename_or_transfer(self):
        result = qualify_gateway_instance(CONFIG, EVIDENCE, required_permissions={"contents": "write"})
        self.assertTrue(result["qualified"])
        self.assertEqual(result["gateway"]["repository_id"], 12345)
        self.assertEqual(result["gateway"]["repository"], "operator/gateway-renamed")

    def test_repository_id_mismatch_fails_closed(self):
        evidence = {**EVIDENCE, "gateway_repository": {**EVIDENCE["gateway_repository"], "id": 54321}}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_IDENTITY_MISMATCH)

    def test_stale_locator_must_redirect_to_the_same_repository_id(self):
        evidence = {**EVIDENCE, "gateway_locator_resolution": {"id": 54321, "full_name": "other/repository"}}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_IDENTITY_MISMATCH)

    def test_gateway_visibility_must_match_live_metadata(self):
        evidence = {**EVIDENCE, "gateway_repository": {**EVIDENCE["gateway_repository"], "visibility": "public"}}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_VISIBILITY_NOT_ALLOWED)

    def test_public_gateway_rejects_private_or_internal_targets(self):
        config = {**CONFIG, "gateway_visibility": "public"}
        for visibility in ("private", "internal"):
            evidence = {
                **EVIDENCE,
                "gateway_repository": {**EVIDENCE["gateway_repository"], "visibility": "public"},
                "target_repository": {**EVIDENCE["target_repository"], "visibility": visibility},
            }
            self.assertEqual(qualify_gateway_instance(config, evidence)["status"], GATEWAY_VISIBILITY_NOT_ALLOWED)

    def test_unknown_target_visibility_fails_closed(self):
        evidence = {**EVIDENCE, "target_repository": {**EVIDENCE["target_repository"], "visibility": None}}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_VISIBILITY_NOT_ALLOWED)

    def test_missing_app_installation_fails_before_qualification(self):
        evidence = {**EVIDENCE, "target_installation": None}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_INSTALLATION_NOT_VERIFIED)

    def test_installation_for_different_app_fails(self):
        evidence = {**EVIDENCE, "target_installation": {**EVIDENCE["target_installation"], "app_id": 99999}}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_INSTALLATION_NOT_VERIFIED)

    def test_installation_for_different_target_fails(self):
        evidence = {**EVIDENCE, "target_installation": {**EVIDENCE["target_installation"], "repository_id": 111}}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_INSTALLATION_NOT_VERIFIED)

    def test_missing_workflow_installation_id_fails_closed(self):
        installation = dict(EVIDENCE["target_installation"])
        installation.pop("installation_id")
        evidence = {**EVIDENCE, "target_installation": installation}
        self.assertEqual(
            qualify_gateway_instance(CONFIG, evidence, required_permissions={"contents": "write"})["status"],
            GATEWAY_INSTALLATION_NOT_VERIFIED,
        )

    def test_verified_installation_id_is_returned_as_non_secret_audit_metadata(self):
        result = qualify_gateway_instance(CONFIG, EVIDENCE, required_permissions={"contents": "write"})
        self.assertTrue(result["qualified"])
        self.assertEqual(result["installation"]["installation_id"], 45678)
        self.assertEqual(result["installation"]["permissions"], {"contents": "write"})

    def test_insufficient_app_permission_is_distinct(self):
        self.assertEqual(
            qualify_gateway_instance(CONFIG, EVIDENCE, required_permissions={"administration": "write"})["status"],
            GATEWAY_PERMISSION_INSUFFICIENT,
        )

    def test_permission_scope_must_be_explicit(self):
        self.assertEqual(qualify_gateway_instance(CONFIG, EVIDENCE)["status"], GATEWAY_PERMISSION_INSUFFICIENT)

    def test_gateway_sha_and_skill_version_are_independently_verified(self):
        evidence = {**EVIDENCE, "gateway_commit": {"sha": "b" * 40}}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_REF_NOT_VERIFIED)
        evidence = {**EVIDENCE, "gateway_skill_version": "9.9.9"}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_SKILL_VERSION_MISMATCH)

    def test_bootstrap_child_returns_plan_only_and_never_owns_pr_lifecycle(self):
        qualified = qualify_gateway_instance(CONFIG, EVIDENCE, required_permissions={"contents": "write"})
        plan = build_bootstrap_child_result(qualified, [{
            "path": ".github/agent-gateway.json",
            "content": "{}",
            "sha256": hashlib.sha256(b"{}").hexdigest(),
        }])
        self.assertEqual(plan["status"], "PREVIEW_PLAN_READY")
        self.assertIs(plan["execution"]["creates_pull_request"], False)
        self.assertIs(plan["execution"]["merges"], False)

    def test_bootstrap_child_propagates_qualification_failure_without_files(self):
        result = build_bootstrap_child_result(
            {"qualified": False, "status": GATEWAY_INSTANCE_UNCONFIGURED},
            [],
        )
        self.assertEqual(result["status"], GATEWAY_INSTANCE_UNCONFIGURED)
        self.assertEqual(result["files"], [])

    def test_bootstrap_child_rejects_non_gateway_paths_and_invalid_digest(self):
        qualified = qualify_gateway_instance(CONFIG, EVIDENCE, required_permissions={"contents": "read"})
        with self.assertRaises(ValueError):
            build_bootstrap_child_result(qualified, [{"path": "README.md", "content": "x", "sha256": "d" * 64}])
        with self.assertRaises(ValueError):
            build_bootstrap_child_result(qualified, [{"path": ".github/x", "content": "x", "sha256": "bad"}])


if __name__ == "__main__":
    unittest.main()
