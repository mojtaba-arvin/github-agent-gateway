from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import unittest

from unittest.mock import patch

from gateway.instance import (
    GATEWAY_IDENTITY_MISMATCH,
    GATEWAY_INSTANCE_NOT_FOUND,
    GATEWAY_INSTANCE_UNCONFIGURED,
    GATEWAY_INSTALLATION_NOT_VERIFIED,
    GATEWAY_PERMISSION_INSUFFICIENT,
    GATEWAY_REF_NOT_VERIFIED,
    GATEWAY_SKILL_VERSION_MISMATCH,
    GATEWAY_VISIBILITY_NOT_ALLOWED,
    build_bootstrap_adoption_child_result,
    build_bootstrap_child_result,
    discover_gateway_instance,
    qualify_gateway_instance,
    verify_qualification_attestation,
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
    "source_evidence": {"skill_sha256": "a" * 64, "capability_catalog_sha256": "b" * 64, "routing_document_sha256": "c" * 64},
    "target_repository": {"id": 98765, "full_name": "target/project", "visibility": "private"},
    "target_installation": {
        "installed": True,
        "app_id": 67890,
        "installation_id": 444,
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

    def test_insufficient_app_permission_is_distinct(self):
        self.assertEqual(
            qualify_gateway_instance(CONFIG, EVIDENCE, required_permissions={"administration": "write"})["status"],
            GATEWAY_PERMISSION_INSUFFICIENT,
        )

    def test_permission_scope_must_be_explicit(self):
        self.assertEqual(qualify_gateway_instance(CONFIG, EVIDENCE)["status"], GATEWAY_PERMISSION_INSUFFICIENT)

    @patch("gateway.instance._read_text_file")
    @patch("gateway.instance._api_get")
    def test_live_discovery_uses_protected_token_mint_permissions_without_jwt_only_endpoint(self, api_get, read_text):
        def get(path, token):
            if path == "/repositories/12345":
                return ({"id": 12345, "full_name": "operator/gateway", "visibility": "private"}, {})
            if path == "/repos/operator/gateway":
                return ({"id": 12345, "full_name": "operator/gateway"}, {})
            if path == "/repos/operator/gateway/commits/" + "a" * 40:
                return ({"sha": "a" * 40}, {})
            if path == "/repos/target/project":
                return ({"id": 98765, "full_name": "target/project", "visibility": "private"}, {})
            raise AssertionError("unexpected discovery GET " + path)
        api_get.side_effect = get
        read_text.side_effect = ["1.2.3", "# canonical skill", '{"capabilities":[]}', "# routing document"]
        result = discover_gateway_instance(
            CONFIG, "target/project",
            gateway_token="gateway-read-token",
            target_app_token="target-installation-token",
            required_permissions={"contents": "read", "administration": "read"},
            target_app_id=67890,
            target_installation_id=444,
            expected_target_repository_id=98765,
        )
        self.assertTrue(result["qualified"])
        self.assertEqual(result["installation"]["app_id"], 67890)
        self.assertEqual(result["installation"]["installation_id"], 444)
        calls = [call.args[0] for call in api_get.call_args_list]
        self.assertNotIn("/installation", calls)
        self.assertNotIn("/installation/repositories?per_page=100", calls)
        self.assertIn("/repos/target/project", calls)
        self.assertEqual(result["installation"]["permissions"], {
            "metadata": "read", "contents": "read", "administration": "read",
        })
        self.assertEqual(result["source"]["skill"]["path"], "skills/github-agent-gateway/SKILL.md")
        self.assertEqual(result["source"]["capability_catalog"]["path"], "docs/reference/gateway/github-app-capabilities.json")
        self.assertEqual(result["source"]["routing_document"]["path"], ".github/agent-capabilities.md")
        self.assertTrue(verify_qualification_attestation(result["attestation"]))

    @patch("gateway.instance._read_text_file")
    @patch("gateway.instance._api_get")
    def test_live_discovery_uses_exact_target_token_without_installation_wide_listing(self, api_get, read_text):
        def get(path, token):
            if path == "/repositories/12345":
                return ({"id": 12345, "full_name": "operator/gateway", "visibility": "private"}, {})
            if path == "/repos/operator/gateway":
                return ({"id": 12345, "full_name": "operator/gateway"}, {})
            if path == "/repos/operator/gateway/commits/" + "a" * 40:
                return ({"sha": "a" * 40}, {})
            if path == "/repos/target/project":
                return ({"id": 98765, "full_name": "target/project", "visibility": "private"}, {})
            raise AssertionError("unexpected discovery GET " + path)
        api_get.side_effect = get
        read_text.side_effect = ["1.2.3", "# canonical skill", '{"capabilities":[]}', "# routing document"]
        result = discover_gateway_instance(
            CONFIG, "target/project",
            gateway_token="gateway-read-token",
            target_app_token="target-installation-token",
            required_permissions={"administration": "read"},
            target_app_id=67890,
            target_installation_id=444,
            expected_target_repository_id=98765,
        )
        self.assertTrue(result["qualified"])
        calls = [call.args[0] for call in api_get.call_args_list]
        self.assertNotIn("/installation", calls)
        self.assertNotIn("/installation/repositories?per_page=100", calls)
        target_calls = [call for call in api_get.call_args_list if call.args[0] == "/repos/target/project"]
        self.assertEqual(len(target_calls), 1)
        self.assertEqual(target_calls[0].args[1], "target-installation-token")

    @patch("gateway.instance._read_text_file")
    @patch("gateway.instance._api_get")
    def test_live_discovery_rejects_bootstrap_target_id_mismatch_before_installation_scope(self, api_get, read_text):
        def get(path, token):
            if path == "/repositories/12345":
                return ({"id": 12345, "full_name": "operator/gateway", "visibility": "private"}, {})
            if path == "/repos/operator/gateway":
                return ({"id": 12345, "full_name": "operator/gateway"}, {})
            if path == "/repos/operator/gateway/commits/" + "a" * 40:
                return ({"sha": "a" * 40}, {})
            if path == "/installation":
                return ({"id": 444, "app_id": 67890, "permissions": {"metadata": "read", "contents": "read"}}, {})
            if path == "/repos/target/project":
                return ({"id": 98765, "full_name": "target/project", "visibility": "private"}, {})
            raise AssertionError("unexpected discovery GET " + path)
        api_get.side_effect = get
        read_text.side_effect = ["1.2.3", "# canonical skill", '{"capabilities":[]}', "# routing document"]
        result = discover_gateway_instance(
            CONFIG, "target/project",
            gateway_token="gateway-read-token",
            target_app_token="target-installation-token",
            required_permissions={"contents": "read"},
            target_app_id=67890,
            target_installation_id=444,
            expected_target_repository_id=11111,
        )
        self.assertEqual(result["status"], GATEWAY_IDENTITY_MISMATCH)
        self.assertEqual(result["stage"], "target_identity")
        self.assertNotIn("/installation/repositories?per_page=100", [call.args[0] for call in api_get.call_args_list])

    def test_live_discovery_rejects_mismatched_workflow_app_id_before_network(self):
        with patch("gateway.instance._api_get") as api_get:
            result = discover_gateway_instance(
                CONFIG, "target/project",
                gateway_token="gateway-read-token",
                target_app_token="target-installation-token",
                required_permissions={"contents": "read"},
                target_app_id=99999,
                target_installation_id=444,
            )
        self.assertEqual(result["status"], GATEWAY_INSTALLATION_NOT_VERIFIED)
        api_get.assert_not_called()

    def test_missing_installation_id_fails_closed(self):
        evidence = {**EVIDENCE, "target_installation": {key: value for key, value in EVIDENCE["target_installation"].items() if key != "installation_id"}}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_INSTALLATION_NOT_VERIFIED)

    def test_missing_source_digest_fails_closed(self):
        evidence = {key: value for key, value in EVIDENCE.items() if key != "source_evidence"}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence, required_permissions={"contents": "read"})["status"], GATEWAY_REF_NOT_VERIFIED)

    def test_gateway_sha_and_skill_version_are_independently_verified(self):
        evidence = {**EVIDENCE, "gateway_commit": {"sha": "b" * 40}}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_REF_NOT_VERIFIED)
        evidence = {**EVIDENCE, "gateway_skill_version": "9.9.9"}
        self.assertEqual(qualify_gateway_instance(CONFIG, evidence)["status"], GATEWAY_SKILL_VERSION_MISMATCH)

    def test_bootstrap_child_returns_plan_only_and_never_owns_pr_lifecycle(self):
        qualified = qualify_gateway_instance(CONFIG, EVIDENCE, required_permissions={"contents": "write"})
        contents = {
            ".github/agent-gateway.json": "{}",
            ".github/agent-gateway-skill.json": '{"version":"1.2.3"}',
            ".github/agent-capabilities.md": "# capability catalog",
        }
        files = [
            {"path": path, "content": content, "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest()}
            for path, content in contents.items()
        ]
        plan = build_bootstrap_child_result(qualified, files)
        self.assertEqual(plan["contract"], {"name": "BOOTSTRAP_CHILD", "version": 1})
        self.assertEqual(plan["status"], "PREVIEW_PLAN_READY")
        self.assertTrue(verify_qualification_attestation(plan["attestation"]))
        self.assertEqual(plan["files_digest"]["algorithm"], "sha256")
        self.assertEqual({item["path"] for item in plan["files"]}, set(contents))
        self.assertIs(plan["execution"]["creates_pull_request"], False)
        self.assertIs(plan["execution"]["merges"], False)

        tampered = {**plan["attestation"], "target": {**plan["attestation"]["target"], "repository_id": 1}}
        self.assertFalse(verify_qualification_attestation(tampered))

    def test_bootstrap_child_propagates_qualification_failure_without_files(self):
        result = build_bootstrap_child_result(
            {"qualified": False, "status": GATEWAY_INSTANCE_UNCONFIGURED},
            [],
        )
        self.assertEqual(result["status"], GATEWAY_INSTANCE_UNCONFIGURED)
        self.assertEqual(result["files"], [])
        self.assertEqual(result["error"]["code"], GATEWAY_INSTANCE_UNCONFIGURED)
        self.assertEqual(result["error"]["stage"], "qualification")

    def test_bootstrap_child_rejects_non_gateway_paths_and_invalid_digest(self):
        qualified = qualify_gateway_instance(CONFIG, EVIDENCE, required_permissions={"contents": "read"})
        invalid_path = build_bootstrap_child_result(qualified, [{"path": "README.md", "content": "x", "sha256": "d" * 64}])
        self.assertEqual(invalid_path["status"], "BOOTSTRAP_CHILD_FILES_INVALID")
        self.assertEqual(invalid_path["error"]["stage"], "child_files")
        invalid_digest = build_bootstrap_child_result(qualified, [{"path": ".github/x", "content": "x", "sha256": "bad"}])
        self.assertEqual(invalid_digest["status"], "BOOTSTRAP_CHILD_FILES_INVALID")
        incomplete = build_bootstrap_child_result(qualified, [{"path": ".github/agent-gateway.json", "content": "{}", "sha256": hashlib.sha256(b"{}").hexdigest()}])
        self.assertEqual(incomplete["error"]["code"], "BOOTSTRAP_CHILD_FILES_INVALID")

        tampered = {**qualified["attestation"], "target": {**qualified["attestation"]["target"], "repository_id": 1}}
        invalid_attestation = build_bootstrap_child_result({**qualified, "attestation": tampered}, [])
        self.assertEqual(invalid_attestation["status"], "BOOTSTRAP_CHILD_ATTESTATION_INVALID")


    def _bootstrap_adoption_child_inputs(self):
        qualified = qualify_gateway_instance(CONFIG, EVIDENCE, required_permissions={"contents": "read"})
        gateway_source = {
            "repository": "operator/gateway-renamed",
            "commit": "a" * 40,
            "repository_id": 12345,
            "visibility": "private",
            "app_id": 67890,
            "version": "1.2.3",
        }
        target = {
            "repository": "target/project",
            "default_branch": "main",
            "destination_base_sha": "d" * 40,
            "repository_id": 98765,
            "visibility": "private",
        }
        raw_files = [
            (".github/agent-gateway.json", "templates/target-agent-gateway.json", b'{"gateway_ref":"pin"}'),
            (".github/agent-gateway-skill.json", "templates/target-agent-skill.json", b'{"version":"1.2.3"}'),
            (".github/agent-capabilities.md", ".github/agent-capabilities.md", b"# capability catalog\n"),
        ]
        source_files = [
            {
                "path": path, "source_path": source_path, "owner": "externally-managed",
                "mode": "100644", "content": content,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
            for path, source_path, content in raw_files
        ]
        child_files = [
            {
                "path": item["path"], "mode": item["mode"],
                "content": item["content"].decode("utf-8"), "sha256": item["sha256"],
            }
            for item in source_files
        ]
        child_plan = build_bootstrap_child_result(qualified, child_files)
        return qualified, gateway_source, target, source_files, child_plan

    def test_bootstrap_adoption_child_envelope_matches_pinned_parent_contract(self):
        qualified, gateway_source, target, source_files, child_plan = self._bootstrap_adoption_child_inputs()
        result = build_bootstrap_adoption_child_result(
            qualified, child_plan, source_files,
            gateway_source=gateway_source, target=target,
            required_permissions={"contents": "read"},
        )
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["mode"], "BOOTSTRAP_CHILD")
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["qualification"]["required_permissions"], {"contents": "read"})
        self.assertEqual(result["source_qualification"]["status"], "VERIFIED")
        self.assertEqual(result["target_scope"]["installation_id"], qualified["installation"]["installation_id"])
        self.assertEqual(result["target"]["destination_base_sha"], target["destination_base_sha"])
        self.assertEqual({item["path"] for item in result["files"]}, {
            ".github/agent-gateway.json",
            ".github/agent-gateway-skill.json",
            ".github/agent-capabilities.md",
        })
        for item in result["files"]:
            source = next(value for value in source_files if value["path"] == item["path"])
            self.assertEqual(item["source_path"], source["source_path"])
            self.assertEqual(item["owner"], "externally-managed")
            self.assertEqual(base64.b64decode(item["content_base64"]), source["content"])
            self.assertEqual(item["sha256"], source["sha256"])
        self.assertEqual(result["execution"], {
            "creates_issue": False, "creates_branch": False, "creates_commit": False,
            "creates_pull_request": False, "starts_workflow": False, "merges": False,
        })
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "bootstrap-adoption-child-v1.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        self.assertEqual(schema["properties"]["status"]["const"], "READY")
        self.assertEqual(schema["properties"]["mode"]["const"], "BOOTSTRAP_CHILD")
        self.assertEqual(schema["properties"]["files"]["minItems"], 3)
        self.assertEqual(schema["properties"]["files"]["maxItems"], 3)
        self.assertIn("qualification", schema["required"])
        self.assertIn("target_scope", schema["required"])

    def test_bootstrap_adoption_child_accepts_consumer_template_source_path(self):
        qualified, gateway_source, target, source_files, child_plan = self._bootstrap_adoption_child_inputs()
        consumer_source_files = [dict(item) for item in source_files]
        capabilities = next(
            item for item in consumer_source_files if item["path"] == ".github/agent-capabilities.md"
        )
        capabilities["source_path"] = "templates/agent-capabilities.md"
        result = build_bootstrap_adoption_child_result(
            qualified, child_plan, consumer_source_files,
            gateway_source=gateway_source, target=target,
            required_permissions={"contents": "read"},
        )
        self.assertEqual(result["status"], "READY")
        output = next(item for item in result["files"] if item["path"] == ".github/agent-capabilities.md")
        self.assertEqual(output["source_path"], "templates/agent-capabilities.md")

        invalid_source_files = [dict(item) for item in consumer_source_files]
        invalid_capabilities = next(
            item for item in invalid_source_files if item["path"] == ".github/agent-capabilities.md"
        )
        invalid_capabilities["source_path"] = "templates/unapproved-capabilities.md"
        with self.assertRaises(ValueError):
            build_bootstrap_adoption_child_result(
                qualified, child_plan, invalid_source_files,
                gateway_source=gateway_source, target=target,
                required_permissions={"contents": "read"},
            )

    def test_bootstrap_adoption_child_rejects_digest_identity_and_permission_drift(self):
        qualified, gateway_source, target, source_files, child_plan = self._bootstrap_adoption_child_inputs()
        bad_digest = {**child_plan, "files_digest": {"algorithm": "sha256", "value": "0" * 64}}
        with self.assertRaises(ValueError):
            build_bootstrap_adoption_child_result(
                qualified, bad_digest, source_files,
                gateway_source=gateway_source, target=target,
                required_permissions={"contents": "read"},
            )
        wrong_target = {**target, "repository_id": 1}
        with self.assertRaises(ValueError):
            build_bootstrap_adoption_child_result(
                qualified, child_plan, source_files,
                gateway_source=gateway_source, target=wrong_target,
                required_permissions={"contents": "read"},
            )
        with self.assertRaises(ValueError):
            build_bootstrap_adoption_child_result(
                qualified, child_plan, source_files,
                gateway_source=gateway_source, target=target,
                required_permissions={"contents": "write"},
            )


if __name__ == "__main__":
    unittest.main()
