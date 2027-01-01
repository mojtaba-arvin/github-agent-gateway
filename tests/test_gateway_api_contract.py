from __future__ import annotations

import json
import re
from pathlib import Path
import unittest

from gateway.api_contract import workflow_dispatch_idempotency_key, BOOTSTRAP_INITIAL_ADOPTION_APPLY_SOURCE_COMMITS, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT, BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT, BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT, BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT, BOOTSTRAP_LEGACY_SOURCE_COMMIT, BOOTSTRAP_SOURCE_COMMIT, BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS, CAPABILITY_TRANSPORTS, MARKER, OPERATIONS, PERMISSION_INPUTS, parse_request, permission_outputs, required_permissions_for_request, template_update_idempotency_key
from gateway.api_executor import GitHubAPIError, GitHubClient, TaskError, _run_name_contains_request_input, _workflow_declares_dispatch_input

REPOSITORY = "example-org/example-repo"
SHA = "a" * 40

def body(operation: str, params: dict, *, repository: str = REPOSITORY, request_id: str = "gateway-20261207-0001") -> str:
    payload = {
        "schema_version": 1,
        "request_id": request_id,
        "operation": operation,
        "target": {"repository": repository},
        "params": params,
    }
    return MARKER + "\n" + json.dumps(payload)

class GatewayRequestContractTests(unittest.TestCase):
    def test_gh021_uses_bootstrap_revision_with_optional_process_label(self):
        self.assertEqual(BOOTSTRAP_SOURCE_COMMIT, "b00b2acac7c59a15b074aa71c5a049b4d317ac7b")
        self.assertEqual(BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT, "052716a23467266e4e081dc3482a72f58100dde3")
        self.assertIn(BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_APPLY_SOURCE_COMMITS)
        self.assertIn(BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_APPLY_SOURCE_COMMITS)
        self.assertEqual(BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT, "1b409e11345615b2a363d42bc8df2fd6697b01ea")
        self.assertEqual(BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT, "55603992cf3fcc220fe5971596797dc6523fb47f")
        self.assertEqual(BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT, "9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e")
        self.assertEqual(BOOTSTRAP_LEGACY_SOURCE_COMMIT, "5a970416f0ad503f5f91aca231ab87ec5e30e6cb")
        self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, "5a30badfdba3ed268e0ccee7d67c653dbd9289eb")
        self.assertEqual(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, "5a30badfdba3ed268e0ccee7d67c653dbd9289eb")
        self.assertIn("9e297a267ea102606bc31cdea201d23c57e8c0a8", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("8b6f06de5f2eff53c1d1ed139a394e072af20885", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("ff348abf385b83321c51c683806499839613e701", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("f15d9003f51495a3998a972b7306a77f71852492", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("1eefd7daca9214dc1599807ba7b4048c9aa5fc3c", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("1b409e11345615b2a363d42bc8df2fd6697b01ea", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("55603992cf3fcc220fe5971596797dc6523fb47f", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("069145619687583c7f3bf0143cf6dc9c0007e9d5", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("ce6a95f57bb04c658e725558e0dcfad3318d522d", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertEqual(
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS - {BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT},
        )

    def test_template_update_schema_requires_existing_pr_for_compatibility_preview(self):
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/gateway-request-v1.schema.json").read_text(encoding="utf-8"))
        bootstrap = next(item for item in schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.adoption")
        preview = next(item for item in bootstrap["then"]["properties"]["params"]["oneOf"] if item.get("properties", {}).get("operation", {}).get("const") == "template_update_preview")
        policy = preview["allOf"][0]
        self.assertEqual(
            policy["if"]["properties"]["source_commit"]["not"]["enum"],
            [BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, "7176bfa1abe557fa8dedac64aa273c56201ea761"],
        )
        self.assertEqual(policy["then"]["required"], ["existing_pr"])

    def test_gh021_0_1_1_release_note_distinguishes_primary_and_compatibility_pins(self):
        root = Path(__file__).resolve().parents[1]
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        release = changelog.split("## [0.1.1] - 2026-12-19", 1)[1].split("\n## [", 1)[0]
        rc5 = changelog.split("## [0.1.1-rc.5]", 1)[1].split("\n## [", 1)[0]
        self.assertIn("primary GH-021 Template Update source", release)
        self.assertIn("72f917ac2071e26f844f4fe1925f4413095052fc", release)
        self.assertIn("47134b8ad0ead59fcb87e240bb7b8686db746754", release)
        self.assertIn("7bd2cdee2d3b89c762b50ed0cc1c8e611951138f", release)

    def test_gh021_release_note_keeps_frozen_source_separate_from_release_metadata(self):
        root = Path(__file__).resolve().parents[1]
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        release_014 = changelog.split("## [0.1.4] - 2026-12-19", 1)[1].split("\n## [", 1)[0]
        release_012 = changelog.split("## [0.1.2] - 2026-12-19", 1)[1].split("\n## [", 1)[0]
        rc5 = changelog.split("## [0.1.1-rc.5]", 1)[1].split("\n## [", 1)[0]
        self.assertIn("primary GH-021 Template Update source", release_014)
        self.assertIn("d353cfce18f9e16836dd86541a3119de4c73392a", release_014)
        self.assertIn("reviewed Bootstrap v0.2.1 functional source snapshot", release_014)
        self.assertIn("8d648c91cca290e0b238747093491fce6d87f764", release_014)
        self.assertIn("compatibility-only", release_014)
        self.assertIn("ef7512189ca516b2279925cfe361324f11c33aa6", release_014)
        self.assertIn("55535d6d903129dbbea218d9b4f1e005da16bf8f", release_014)
        self.assertIn("55535d6d903129dbbea218d9b4f1e005da16bf8f", release_012)
        self.assertIn("ef7512189ca516b2279925cfe361324f11c33aa6", release_012)
        self.assertIn("not an execution source", release_012)
        self.assertIn("compatibility-only GH-021 pins", rc5)
        self.assertIn("queue-lag warning", rc5)
        self.assertIn("active-queue", rc5)
        self.assertIn("7bd2cdee2d3b89c762b50ed0cc1c8e611951138f", rc5)
        self.assertIn("84514874908d5c7c8ef37d07a4058dd477c853fe", rc5)
        self.assertIn("653aa7f005ee95a56cbf709ace7608cde36ac82a", rc5)
        self.assertIn("f915df7610efad69b31a718ff2a5350e41de9617", rc5)
        self.assertIn("templates/agent-capabilities.md", rc5)
        self.assertIn("never copy the Gateway repository's self-document", rc5)
        self.assertNotIn("Approve the exact immutable Bootstrap source commit", rc5)

    def test_gh021_skill_resolves_primary_source_from_pinned_capability_catalog(self):
        root = Path(__file__).resolve().parents[1]
        skill = (root / "skills/github-agent-gateway/SKILL.md").read_text(encoding="utf-8")
        section = skill.split("## Bootstrap adoption: composite schema-v2 updates (GH-021)", 1)[1]
        section = section.split("\n## ", 1)[0]
        self.assertIn("docs/reference/gateway/github-app-capabilities.json", section)
        self.assertIn("preview.values.source_commit", section)
        self.assertIn("apply.values.source_commit", section)
        self.assertIn("accepted_source_commits", section)
        self.assertIn("1b409e11345615b2a363d42bc8df2fd6697b01ea", section)
        self.assertIn("55603992cf3fcc220fe5971596797dc6523fb47f compatibility-only", section)
        self.assertIn("9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e compatibility-only", section)
        self.assertIn("069145619687583c7f3bf0143cf6dc9c0007e9d5 compatibility-only", section)
        self.assertIn("ce6a95f57bb04c658e725558e0dcfad3318d522d compatibility-only", section)
        self.assertNotIn("55535d6d903129dbbea218d9b4f1e005da16bf8f", section)
        self.assertNotIn("ef7512189ca516b2279925cfe361324f11c33aa6", section)

        catalog = json.loads((root / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-021")
        template_update = capability["parameters"]["template_update"]
        primary = template_update["preview"]["values"]["source_commit"]
        self.assertEqual(primary, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)
        self.assertEqual(template_update["apply"]["values"]["source_commit"], primary)
        self.assertIn(primary, template_update["accepted_source_commits"])
        self.assertIn("ef7512189ca516b2279925cfe361324f11c33aa6", template_update["accepted_source_commits"])
        self.assertIn("55535d6d903129dbbea218d9b4f1e005da16bf8f", template_update["accepted_source_commits"])

        routing = (root / ".agents/skills/github-operation-routing/SKILL.md").read_text(encoding="utf-8")
        routing_section = routing.split("### Existing-adopter Template Update", 1)[1].split("\n## ", 1)[0]
        self.assertIn("docs/reference/gateway/github-app-capabilities.json", routing_section)
        self.assertIn("preview.values.source_commit", routing_section)
        self.assertIn("apply.values.source_commit", routing_section)
        self.assertNotIn("55535d6d903129dbbea218d9b4f1e005da16bf8f", routing_section)
        self.assertNotIn("ef7512189ca516b2279925cfe361324f11c33aa6", routing_section)

    def test_gh021_product_summary_and_source_comment_match_primary_pin(self):
        root = Path(__file__).resolve().parents[1]
        summary = (root / "docs/product/capabilities.md").read_text(encoding="utf-8")
        row = next(line for line in summary.splitlines() if line.startswith("| GH-021 |"))
        self.assertEqual(
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            "5a30badfdba3ed268e0ccee7d67c653dbd9289eb",
        )
        self.assertEqual(
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT,
        )
        self.assertIn(
            "7851d6633de8749b8567cd02bcc12e2fa36025fd",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "8c2fb383426f0c8123d285a7e80034011f2c8adf",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "2a4f666e054a3973f2c461c8621ea45b2e12068e",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "b00b2acac7c59a15b074aa71c5a049b4d317ac7b",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "b1fe300e15876651e47d5302eb70f2abca2c988c",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "b4832535dfa02725f0585025fc3cc428d3c0d104",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "944e2a687ca46dd47eab3f801056e1f9c04024bc",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "ce28d987559fa8225a08a7e8b2f1f96afce467cb",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "c1ea065304317d91d117c3d1da6080a5161f1417",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "75fb12ba67215479cb8a706900b64f2b5318c1fc",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "20bbb2863a341c8cf78095afef59fff6f3b9f6b7",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        self.assertIn(
            "876d8c1164c120be2a3c0fba8c6c67045ab32bc2",
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
        )
        for value in (
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            "Bootstrap v1.2.4",
            "b597471e79557b9aceb4545ac64dc3ffb994e4a2",
            "Gateway child version `0.8.3`",
            "e2735e19014b2be88633d346fc465056b153a3f2",
        ):
            self.assertIn(value, row)

        contract = (root / "gateway/api_contract.py").read_text(encoding="utf-8")
        source_comment = next(
            line for line in contract.splitlines()
            if "Immutable Bootstrap v1.2.4 release commit" in line
        )
        self.assertIn("b597471e79557b9aceb4545ac64dc3ffb994e4a2", source_comment)
        self.assertIn("prior v1.0.15 release remains compatibility-only", source_comment)
        self.assertIn("Gateway child v0.8.3 at e2735e19014b2be88633d346fc465056b153a3f2", source_comment)
        capability_catalog = json.loads((root / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in capability_catalog["capabilities"] if item["id"] == "GH-021")
        implementation_notes = capability["implementation_notes"]
        self.assertIn("existing-adopter Template Update uses immutable Bootstrap v1.1.3 release commit 944e2a687ca46dd47eab3f801056e1f9c04024bc", implementation_notes)
        self.assertIn("Current new-work Template Update source is immutable Bootstrap v1.1.3 release commit 944e2a687ca46dd47eab3f801056e1f9c04024bc", implementation_notes)
        self.assertIn("v1.0.15 source 9e297a267ea102606bc31cdea201d23c57e8c0a8 and v1.1.0 source 75fb12ba67215479cb8a706900b64f2b5318c1fc are compatibility-only", implementation_notes)
        self.assertNotIn("existing-adopter Template Update uses the immutable Bootstrap v0.2.20 release commit", implementation_notes)
        self.assertNotIn("Current new-work source is the immutable Bootstrap v0.2.20 release commit", implementation_notes)
        self.assertEqual(capability["parameters"]["template_update"]["gateway_child"], {
            "gateway_version": "0.8.3",
            "gateway_ref": "e2735e19014b2be88633d346fc465056b153a3f2",
        })
        branch_doc = (root / "docs/reference/gateway/bootstrap-branch-enforcement.md").read_text(encoding="utf-8")
        self.assertIn(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, branch_doc)
        self.assertIn(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, branch_doc)

    def test_gateway_failure_close_preserves_request_index_until_reconciliation(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        cleanup = workflow.split(
            "      - name: Close the source Issue after a deterministic terminal failure", 1
        )[1].split("\n      - name:", 1)[0]
        self.assertIn('"state=closed"', cleanup)
        self.assertNotIn("gateway-request", cleanup)
        quarantine = workflow.split(
            "      - name: Quarantine ambiguous atomic-claim failures", 1
        )[1].split("\n  privacy-cleanup:", 1)[0]
        self.assertNotIn("gateway-reconciliation-required", quarantine)
        self.assertIn("gateway-request", quarantine)

    def test_product_release_workflow_accepts_gateway_dispatch_correlation(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-product-release.yml").read_text(encoding="utf-8")
        self.assertIn("run-name: Gateway Product Release / ${{ inputs.gateway_request_id || inputs.tag }}", workflow)
        self.assertTrue(_run_name_contains_request_input(workflow, "gateway_request_id"))
        self.assertTrue(_workflow_declares_dispatch_input(workflow, "gateway_request_id"))

    def test_gh012_homepage_acceptance_is_explicitly_pending(self):
        root = Path(__file__).resolve().parents[1]
        catalog = json.loads((root / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-012")
        evidence = capability["live_e2e_evidence"]
        self.assertIn("rest.repository.metadata.update.homepage", evidence["pending_operations"])
        self.assertNotIn("rest.repository.metadata.update.homepage", evidence["verified_operations"])

    def test_gh024_live_acceptance_is_recorded_with_exact_target_evidence(self):
        root = Path(__file__).resolve().parents[1]
        catalog = json.loads((root / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-024")
        evidence = capability["live_e2e_evidence"]
        self.assertEqual(capability["status"], "live_e2e_verified")
        self.assertIn("rest.repository.auto_merge.update", evidence["verified_operations"])
        self.assertEqual(evidence["pending_operations"], ["rest.repository.auto_merge.update.delete_branch_on_merge"])
        self.assertEqual(evidence["evidence"][0]["source_issue"], 4846)
        self.assertEqual(evidence["evidence"][0]["apply_workflow_run"], 49099119042)
        self.assertTrue(evidence["evidence"][0]["verified"])
        for schema_path in ("schemas/gateway-request-v1.schema.json", "schemas/gateway-protocol-v1.schema.json"):
            schema = json.loads((root / schema_path).read_text(encoding="utf-8"))
            self.assertIn("rest.repository.auto_merge.update", schema["properties"]["operation"]["enum"])

    def test_gh029_contract_requires_exact_pull_request_head_and_merge_method(self):
        params = {
            "pull_number": 12,
            "expected_head_sha": SHA,
            "merge_method": "squash",
        }
        parsed = parse_request(body("rest.pull_requests.auto_merge.enable", params))
        self.assertEqual(parsed.permissions, {"contents": "write", "pull_requests": "write"})
        self.assertEqual(parsed.spec.capability_id, "GH-029")
        self.assertEqual(parsed.spec.required, frozenset(params))
        self.assertEqual(CAPABILITY_TRANSPORTS["GH-029"], ("rest.pull_requests.auto_merge.enable",))
        self.assertTrue(parsed.spec.high_risk)
        for invalid in (
            {**params, "pull_number": True},
            {**params, "pull_number": 0},
            {**params, "expected_head_sha": "A" * 40},
            {**params, "expected_head_sha": "not-a-sha"},
            {**params, "merge_method": "fast-forward"},
            {**params, "merge_method": []},
            {**params, "unexpected": True},
        ):
            with self.subTest(params=invalid), self.assertRaises(TaskError):
                parse_request(body("rest.pull_requests.auto_merge.enable", invalid))

    def test_gh024_parser_accepts_only_boolean_delete_branch_on_merge(self):
        parsed = parse_request(body("rest.repository.auto_merge.update", {
            "allow_auto_merge": True,
            "delete_branch_on_merge": True,
        }))
        self.assertTrue(parsed.params["delete_branch_on_merge"])
        with self.assertRaisesRegex(TaskError, "delete_branch_on_merge must be a boolean"):
            parse_request(body("rest.repository.auto_merge.update", {
                "allow_auto_merge": True,
                "delete_branch_on_merge": "true",
            }))

    def test_gh024_accepts_optional_delete_branch_on_merge_parameter(self):
        operation = OPERATIONS["rest.repository.auto_merge.update"]
        self.assertIn("delete_branch_on_merge", operation.optional)

    def test_gh024_repository_merge_settings_are_documented_in_canonical_skill(self):
        root = Path(__file__).resolve().parents[1]
        skill = (root / "skills/github-agent-gateway/SKILL.md").read_text(encoding="utf-8")
        catalog = json.loads((root / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-024")
        self.assertIn("rest.repository.auto_merge.update", capability["live_e2e_evidence"]["verified_operations"])
        self.assertIn("## Repository merge settings (GH-024)", skill)
        self.assertIn('"allow_auto_merge": true', skill)
        self.assertIn('"delete_branch_on_merge": true', skill)
        self.assertIn("administration:write", skill)
        self.assertIn("independent read-back", skill)
        self.assertIn("separate from enabling Auto-merge on an individual pull request", skill)
        self.assertIn("reviewed Skill/lock upgrade", skill)

    def test_gh027_parser_accepts_only_nonempty_allowlisted_boolean_merge_settings(self):
        parsed = parse_request(body("rest.repository.merge_settings.update", {
            "allow_merge_commit": False,
            "allow_rebase_merge": False,
            "allow_squash_merge": True,
            "delete_branch_on_merge": True,
        }))
        self.assertEqual(parsed.params["allow_squash_merge"], True)
        with self.assertRaisesRegex(TaskError, "requires at least one allowlisted setting"):
            parse_request(body("rest.repository.merge_settings.update", {}))
        with self.assertRaisesRegex(TaskError, "must be a boolean"):
            parse_request(body("rest.repository.merge_settings.update", {"allow_merge_commit": "false"}))
        with self.assertRaises(TaskError):
            parse_request(body("rest.repository.merge_settings.update", {"allow_update_branch": True}))
        with self.assertRaises(TaskError):
            parse_request(body("rest.repository.merge_settings.update", {"allow_auto_merge": True}))

    def test_gh027_requires_administration_write_and_is_separate_from_gh024(self):
        operation = OPERATIONS["rest.repository.merge_settings.update"]
        self.assertEqual(operation.capability_id, "GH-027")
        self.assertEqual(operation.permissions, {"administration": "write"})
        self.assertIn("rest.repository.auto_merge.update", OPERATIONS)
        self.assertEqual(CAPABILITY_TRANSPORTS["GH-027"], ("rest.repository.merge_settings.update",))

    def test_gh028_rate_limit_snapshot_is_read_only_metadata_scope(self):
        parsed = parse_request(body("rest.rate_limit.get", {}))
        self.assertEqual(parsed.spec.capability_id, "GH-028")
        self.assertEqual(parsed.spec.permissions, {"metadata": "read"})
        self.assertEqual(parsed.spec.required, frozenset())
        self.assertEqual(required_permissions_for_request(parsed), {"metadata": "read"})
        self.assertEqual(permission_outputs(parsed)["metadata"], "read")
        self.assertEqual(CAPABILITY_TRANSPORTS["GH-028"], ("rest.rate_limit.get",))

        root = Path(__file__).resolve().parents[1]
        for schema_path in ("schemas/gateway-request-v1.schema.json", "schemas/gateway-protocol-v1.schema.json"):
            schema = json.loads((root / schema_path).read_text(encoding="utf-8"))
            self.assertIn("rest.rate_limit.get", schema["properties"]["operation"]["enum"])

        catalog = json.loads((root / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-028")
        self.assertEqual(capability["required_permissions"], ["metadata:read"])
        self.assertEqual(capability["resource_scope"], "installation")
        self.assertIn("GET /rate_limit", capability["api_surface"])

        skill = (root / "skills/github-agent-gateway/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("## Installation rate-limit snapshot (GH-028)", skill)
        self.assertIn("rest.rate_limit.get", skill)

    def test_gateway_version_matches_target_skill_template_version(self):
        root = Path(__file__).resolve().parents[1]
        version = (root / "VERSION").read_text(encoding="utf-8").strip()
        template = json.loads((root / "templates" / "target-agent-skill.json").read_text(encoding="utf-8"))
        self.assertEqual(template["version"], version)

    def test_enabled_capabilities_have_registered_operations_and_sensitive_admin_is_excluded(self):
        self.assertEqual(set(CAPABILITY_TRANSPORTS), ({f"GH-{i:03d}" for i in range(1, 19)} - {"GH-011", "GH-015"}) | {"GH-019", "GH-020", "GH-021", "GH-022", "GH-023", "GH-024", "GH-025", "GH-026", "GH-027", "GH-028", "GH-029"})
        for capability_id, operations in CAPABILITY_TRANSPORTS.items():
            self.assertTrue(operations, capability_id)
            self.assertTrue(all(operation in OPERATIONS for operation in operations), capability_id)

    def test_generic_transport_capabilities_exclude_typed_resource_adapters(self):
        self.assertEqual(CAPABILITY_TRANSPORTS["GH-003"], ("rest.request",))
        self.assertEqual(CAPABILITY_TRANSPORTS["GH-004"], ("graphql.request",))
        self.assertTrue(all(name.startswith("rest.releases.") for name in CAPABILITY_TRANSPORTS["GH-008"]))
        self.assertTrue(all(name.startswith("graphql.projects.") for name in CAPABILITY_TRANSPORTS["GH-018"]))

    def test_bootstrap_adoption_preview_and_apply_use_exact_minimum_permissions(self):
        preview = parse_request(body("bootstrap.adoption", {
            "contract_version": 1,
            "operation": "preview",
            "source_commit": BOOTSTRAP_SOURCE_COMMIT,
            "profile": "standard-agent",
        }))
        apply = parse_request(body("bootstrap.adoption", {
            "contract_version": 1,
            "operation": "apply",
            "source_commit": BOOTSTRAP_SOURCE_COMMIT,
            "profile": "standard-agent",
            "destination_base_sha": SHA,
            "plan_digest": "b" * 64,
            "idempotency_key": "ai-marketplace-apply-20261210-01",
        }))
        apply_permissions = {
            "contents": "write",
            "workflows": "write",
            "issues": "write",
            "pull_requests": "write",
            "checks": "read",
        }
        self.assertEqual(required_permissions_for_request(preview), {"contents": "read", "issues": "read", "pull_requests": "read"})
        self.assertEqual(required_permissions_for_request(apply), apply_permissions)
        self.assertEqual(
            {key: value for key, value in permission_outputs(preview).items() if value},
            {"metadata": "read", "contents": "read", "issues": "read", "pull_requests": "read"},
        )
        self.assertEqual(
            {key: value for key, value in permission_outputs(apply).items() if value},
            {"metadata": "read", **apply_permissions},
        )

    def test_self_adoption_permission_modes_are_least_privilege(self):
        source = "5a30badfdba3ed268e0ccee7d67c653dbd9289eb"
        candidate = "c" * 40
        preview = parse_request(body("bootstrap.self_adoption", {
            "contract_version": 1,
            "operation": "preview",
            "source_commit": source,
            "candidate_commit": candidate,
        }, repository="mojtaba-arvin/github-repository-bootstrap"))
        apply = parse_request(body("bootstrap.self_adoption", {
            "contract_version": 1,
            "operation": "apply",
            "source_commit": source,
            "candidate_commit": candidate,
            "destination_base_sha": source,
            "plan_digest": "d" * 64,
            "idempotency_key": "self-adoption-apply-20261212-01",
        }, repository="mojtaba-arvin/github-repository-bootstrap"))

        self.assertEqual(required_permissions_for_request(preview), {"contents": "read"})
        self.assertEqual(
            {key: value for key, value in permission_outputs(preview).items() if value},
            {"metadata": "read", "contents": "read"},
        )
        self.assertEqual(
            required_permissions_for_request(apply),
            {"contents": "write", "pull_requests": "write"},
        )
        self.assertEqual(
            {key: value for key, value in permission_outputs(apply).items() if value},
            {"metadata": "read", "contents": "write", "pull_requests": "write"},
        )

    def test_bootstrap_adoption_apply_schema_accepts_the_actual_destination_base_sha(self):
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "gateway-request-v1.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        adoption = next(
            branch for branch in schema["allOf"]
            if branch.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.adoption"
        )
        apply = next(
            variant for variant in adoption["then"]["properties"]["params"]["oneOf"]
            if variant.get("properties", {}).get("operation", {}).get("const") == "apply"
        )
        destination_sha = apply["properties"]["destination_base_sha"]
        self.assertEqual(destination_sha.get("pattern"), "^[0-9a-f]{40}$")
        self.assertNotIn("const", destination_sha)
        self.assertEqual(apply["properties"]["source_commit"]["default"], BOOTSTRAP_SOURCE_COMMIT)
        self.assertEqual(set(apply["properties"]["source_commit"]["enum"]), {BOOTSTRAP_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT, "ff348abf385b83321c51c683806499839613e701", BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT, BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT, BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT, BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT, BOOTSTRAP_LEGACY_SOURCE_COMMIT})

    def test_gateway_instance_qualification_requires_explicit_complete_identity_and_permissions(self):
        config = {
            "schema_version": 1,
            "gateway_repository": "operator/gateway",
            "gateway_repository_id": 12345,
            "gateway_app_id": 67890,
            "gateway_ref": SHA,
            "gateway_visibility": "public",
            "gateway_skill_version": "0.1.0-rc.2",
        }
        parsed = parse_request(body("gateway.instance.qualify", {
            "instance_config": config,
            "required_permissions": {"contents": "read"},
        }))
        self.assertEqual(parsed.spec.capability_id, "GH-022")
        self.assertEqual(parsed.permissions, {"metadata": "read", "contents": "read"})
        self.assertFalse(parsed.spec.high_risk)

        workflow_write = parse_request(body("gateway.instance.qualify", {
            "instance_config": config,
            "required_permissions": {"contents": "write", "workflows": "write"},
        }))
        self.assertEqual(workflow_write.permissions, {"metadata": "read", "contents": "write", "workflows": "write"})
        self.assertEqual(required_permissions_for_request(workflow_write), {"metadata": "read", "contents": "write", "workflows": "write"})

        variables_read = parse_request(body("gateway.instance.qualify", {
            "instance_config": config,
            "required_permissions": {"actions_variables": "read"},
        }))
        self.assertEqual(variables_read.permissions, {"metadata": "read", "actions_variables": "read"})
        self.assertEqual(permission_outputs(variables_read)["actions_variables"], "read")
        variables_write = parse_request(body("gateway.instance.qualify", {
            "instance_config": config,
            "required_permissions": {"actions_variables": "write"},
        }))
        self.assertEqual(variables_write.permissions, {"metadata": "read", "actions_variables": "write"})
        self.assertEqual(permission_outputs(variables_write)["actions_variables"], "write")
        with self.assertRaises(TaskError):
            parse_request(body("gateway.instance.qualify", {
                "instance_config": config,
                "required_permissions": {"variables": "read"},
            }))

        invalid = [
            {"instance_config": {"schema_version": 1}, "required_permissions": {"contents": "read"}},
            {"instance_config": {**config, "gateway_app_id": 0}, "required_permissions": {"contents": "read"}},
            {"instance_config": config, "required_permissions": {}},
            {"instance_config": config, "required_permissions": {"unknown_permission": "read"}},
            {"instance_config": config, "required_permissions": {"contents": "admin"}},
            {"instance_config": config, "required_permissions": {"metadata": "write"}},
            {"instance_config": config, "required_permissions": {"contents": "read", "authorization": "write"}},
        ]
        for params in invalid:
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("gateway.instance.qualify", params))

    def test_gh022_schema_allowlist_includes_workflows_permission(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "schemas" / "gateway-request-v1.schema.json").read_text())
        qualify = next(
            item for item in schema["allOf"]
            if item.get("if", {}).get("properties", {}).get("operation", {}).get("const")
            == "gateway.instance.qualify"
        )
        allowed = qualify["then"]["properties"]["params"]["properties"]["required_permissions"]["propertyNames"]["enum"]
        self.assertIn("workflows", allowed)
        self.assertIn("actions_variables", allowed)
        self.assertNotIn("variables", allowed)

    def test_gh023_is_read_only_and_binds_personal_owner_to_target_locator(self):
        parsed = parse_request(body("rest.installation.repositories.list", {
            "owner_id": 6056661,
            "owner_login": "mojtaba-arvin",
            "observation_id": "gateway-20261210-run-01",
        }, repository="mojtaba-arvin/openstrategist"))
        self.assertEqual(parsed.spec.capability_id, "GH-023")
        self.assertEqual(parsed.permissions, {"metadata": "read"})
        self.assertFalse(parsed.spec.high_risk)
        self.assertEqual(required_permissions_for_request(parsed), {"metadata": "read"})
        invalid = [
            ({"owner_id": 0, "owner_login": "mojtaba-arvin", "observation_id": "run-0001"}, "mojtaba-arvin/openstrategist"),
            ({"owner_id": 6056661, "owner_login": "another-owner", "observation_id": "run-0001"}, "mojtaba-arvin/openstrategist"),
            ({"owner_id": 6056661, "owner_login": "mojtaba-arvin", "observation_id": "bad id"}, "mojtaba-arvin/openstrategist"),
            ({"owner_id": 6056661, "owner_login": "mojtaba-arvin", "observation_id": "run-0001", "include_private": True}, "mojtaba-arvin/openstrategist"),
            ({"owner_id": 6056661, "owner_login": "mojtaba-arvin", "observation_id": "run-0001"}, "another-owner/openstrategist"),
        ]
        for params, target in invalid:
            with self.subTest(params=params, target=target), self.assertRaises(TaskError):
                parse_request(body("rest.installation.repositories.list", params, repository=target))

    def test_gh023_observation_id_has_an_operation_specific_format_and_diagnostic(self):
        valid_values = (
            "openstrategist-portfolio-20261211-1742",
            "run_2026.12.11-1742",
        )
        for observation_id in valid_values:
            with self.subTest(observation_id=observation_id):
                parsed = parse_request(body("rest.installation.repositories.list", {
                    "owner_id": 6056661,
                    "owner_login": "mojtaba-arvin",
                    "observation_id": observation_id,
                }, repository="mojtaba-arvin/openstrategist"))
                self.assertEqual(parsed.params["observation_id"], observation_id)

        invalid_values = (
            "2026-12-11T15-42-00+04-00",
            "run 2026-12-11",
            "",
        )
        for observation_id in invalid_values:
            with self.subTest(observation_id=observation_id):
                with self.assertRaises(TaskError) as raised:
                    parse_request(body("rest.installation.repositories.list", {
                        "owner_id": 6056661,
                        "owner_login": "mojtaba-arvin",
                        "observation_id": observation_id,
                    }, repository="mojtaba-arvin/openstrategist"))
                self.assertEqual(raised.exception.field, "params.observation_id")
                self.assertEqual(raised.exception.code, "INVALID_IDENTIFIER_FORMAT")
                self.assertEqual(raised.exception.stage, "request_validation")

        with self.assertRaises(TaskError) as timestamp_error:
            parse_request(body("rest.installation.repositories.list", {
                "owner_id": 6056661,
                "owner_login": "mojtaba-arvin",
                "observation_id": "2026-12-11T15-42-00+04-00",
            }, repository="mojtaba-arvin/openstrategist"))
        self.assertEqual(timestamp_error.exception.args[0], "Contains unsupported character: +")

        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "gateway-request-v1.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        operation = next(
            branch for branch in schema["allOf"]
            if branch.get("if", {}).get("properties", {}).get("operation", {}).get("const")
            == "rest.installation.repositories.list"
        )
        observation_schema = operation["then"]["properties"]["params"]["properties"]["observation_id"]
        self.assertEqual(observation_schema["pattern"], "^[A-Za-z0-9._:-]{1,128}$")
        self.assertEqual(observation_schema["minLength"], 1)
        self.assertEqual(observation_schema["maxLength"], 128)

    def test_workflow_dispatch_requires_exact_correlation_input(self):
        parsed = parse_request(body("workflow.dispatch", {
            "workflow": "ci.yml",
            "ref": "main",
            "inputs": {"mode": "verify"},
            "request_id_input": "gateway_request_id",
        }))
        self.assertEqual(parsed.permissions, {"actions": "write", "contents": "read"})
        self.assertTrue(parsed.spec.high_risk is False)
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {}
            }))

    def test_workflow_dispatch_requires_a_bare_branch_or_tag_name(self):
        for invalid_ref in (
            SHA,
            "refs/heads/main",
            "refs/tags/v1.0.0",
            "main..next",
            "main//next",
            "/main",
            "main/",
            "main.lock",
            "main\\\\next",
        ):
            with self.subTest(ref=invalid_ref), self.assertRaisesRegex(TaskError, "branch or tag name"):
                parse_request(body("workflow.dispatch", {
                    "workflow": "ci.yml",
                    "ref": invalid_ref,
                    "inputs": {},
                    "request_id_input": "gateway_request_id",
                }))
        parsed = parse_request(body("workflow.dispatch", {
            "workflow": "ci.yml",
            "ref": "release/v0.8.2",
            "inputs": {},
            "request_id_input": "gateway_request_id",
        }))
        self.assertEqual(parsed.params["ref"], "release/v0.8.2")

    def test_workflow_dispatch_accepts_authenticated_source_context_selectors(self):
        parsed = parse_request(body("workflow.dispatch", {
            "workflow": "initialize-template.yml",
            "ref": "main",
            "inputs": {"gateway_permission_issue_number": "588"},
            "request_id_input": "gateway_request_id",
            "source_issue_number_input": "gateway_source_issue_number",
            "actor_id_input": "gateway_requester_id",
            "actor_login_input": "gateway_requester_login",
            "installation_id_input": "gateway_installation_id",
        }))
        self.assertEqual(parsed.permissions, {"actions": "write", "contents": "read"})
        for invalid in (
            {"source_issue_number_input": "gateway_source_issue_number"},
            {"source_issue_number_input": "gateway_source_issue_number", "actor_id_input": "gateway_requester_id"},
            {"source_issue_number_input": "gateway_request_id", "actor_id_input": "gateway_requester_id", "actor_login_input": "gateway_requester_login"},
            {"source_issue_number_input": "gateway_source_issue_number", "actor_id_input": "gateway_requester_id", "actor_login_input": "gateway_requester_login", "inputs": {"gateway_source_issue_number": "spoofed"}},
            {"installation_id_input": "gateway_installation_id"},
        ):
            params = {
                "workflow": "initialize-template.yml", "ref": SHA,
                "inputs": {}, "request_id_input": "gateway_request_id", **invalid,
            }
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("workflow.dispatch", params))

    def test_workflow_dispatch_idempotency_binds_injected_installation_selector(self):
        base = {
            "operation": "workflow.dispatch",
            "target": {"repository": REPOSITORY},
            "params": {
                "workflow": "trusted-bootstrap-repair.yml",
                "ref": "main",
                "inputs": {"task_body": "trusted-bootstrap-repair:v1"},
                "request_id_input": "gateway_request_id",
                "source_issue_number_input": "gateway_source_issue_number",
                "actor_id_input": "gateway_requester_id",
                "actor_login_input": "gateway_requester_login",
            },
        }
        without_selector = workflow_dispatch_idempotency_key(base)
        with_selector = json.loads(json.dumps(base))
        with_selector["params"]["installation_id_input"] = "gateway_installation_id"
        self.assertNotEqual(without_selector, workflow_dispatch_idempotency_key(with_selector))

    def test_workflow_dispatch_rejects_urls_and_credential_inputs(self):
        valid = {"ref": "main", "inputs": {}, "request_id_input": "gateway_request_id"}
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", {**valid, "workflow": "https://evil.invalid/ci.yml"}))
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {"deploy_token": "do-not-send"},
                "request_id_input": "gateway_request_id",
            }))

    def test_request_rejects_unknown_fields_duplicate_keys_and_arbitrary_transport(self):
        payload = {
            "schema_version": 1, "request_id": "gateway-20261207-0001",
            "operation": "rest.labels.list", "target": {"repository": REPOSITORY},
            "params": {"method": "DELETE", "url": "https://evil.invalid"},
        }
        with self.assertRaises(TaskError):
            parse_request(MARKER + "\n" + json.dumps(payload))
        duplicate = MARKER + '\n{"schema_version":1,"schema_version":1,"request_id":"gateway-20261207-0001","operation":"rest.labels.list","target":{"repository":"example-org/example-repo"},"params":{}}'
        with self.assertRaises(TaskError):
            parse_request(duplicate)

    def test_generic_graphql_accepts_repository_bound_read_query_and_rejects_mutations(self):
        query = "query RepoMeta($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { name } rateLimit { cost remaining } }"
        parsed = parse_request(body("graphql.request", {"query": query,
            "variables": {"owner": "example-org", "name": "example-repo"},
            "permissions": {"metadata": "read"}}))
        self.assertEqual(parsed.permissions, {"metadata": "read"})
        self.assertTrue(parsed.spec.graphql)
        invalid = [
            {"query": "mutation X { createIssue(input: {}) { issue { id } } }", "variables": {"owner": "example-org", "name": "example-repo"}, "permissions": {"issues": "read"}},
            {"query": "query X { viewer { login } }", "variables": {"owner": "example-org", "name": "example-repo"}, "permissions": {"metadata": "read"}},
            {"query": "query X($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { nodes { id } } }", "variables": {"owner": "other", "name": "example-repo"}, "permissions": {"contents": "read"}},
            {"query": "query X($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { nodes { id } } }", "variables": {"owner": "example-org", "name": "example-repo"}, "permissions": {"contents": "write"}},
            {"query": "query X($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { issues(first: 101) { nodes { id } } } }", "variables": {"owner": "example-org", "name": "example-repo"}, "permissions": {"issues": "read"}},
            {"query": "query X($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { issues(first: $page) { nodes { id } } } }", "variables": {"owner": "example-org", "name": "example-repo", "page": 101}, "permissions": {"issues": "read"}},
            {"query": "query X($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { id } }", "variables": {"owner": "example-org", "name": "example-repo", "filters": {"api_token": "x"}}, "permissions": {"metadata": "read"}},
            {"query": "query X($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { __schema { types { name } } } }", "variables": {"owner": "example-org", "name": "example-repo"}, "permissions": {"metadata": "read"}},
        ]
        for params in invalid:
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("graphql.request", params))

    def test_generic_graphql_enforces_connection_fanout_budget(self):
        nested = "query Bounded($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { issues(first: 100) { nodes { comments(first: 100) { nodes { id } } } } } }"
        params = {"query": nested, "variables": {"owner": "example-org", "name": "example-repo"},
                  "permissions": {"issues": "read"}}
        with self.assertRaisesRegex(TaskError, "5,000-node budget"):
            parse_request(body("graphql.request", params))

    def test_generic_graphql_rejects_too_many_connections_and_tokens(self):
        too_many = "query Bounded($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { issues(first: 10) { nodes { id } } pullRequests(first: 10) { nodes { id } } releases(first: 10) { nodes { id } } deployments(first: 10) { nodes { id } } } }"
        variables = {"owner": "example-org", "name": "example-repo"}
        with self.assertRaisesRegex(TaskError, "at most three"):
            parse_request(body("graphql.request", {"query": too_many, "variables": variables,
                "permissions": {"issues": "read"}}))
        many_fields = " ".join(f"field{i}" for i in range(1650))
        oversized = f"query Bounded($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ {many_fields} }} }}"
        with self.assertRaisesRegex(TaskError, "1,600-token"):
            parse_request(body("graphql.request", {"query": oversized, "variables": variables,
                "permissions": {"metadata": "read"}}))

    def test_generic_graphql_accepts_bounded_cursor_pagination_descriptor(self):
        query = "query RepoLabels($owner: String!, $name: String!, $first: Int!, $after: String) { repository(owner: $owner, name: $name) { labels(first: $first, after: $after) { nodes { name } pageInfo { hasNextPage endCursor } } } }"
        parsed = parse_request(body("graphql.request", {
            "query": query,
            "variables": {"owner": "example-org", "name": "example-repo", "first": 50, "after": None},
            "permissions": {"issues": "read"},
            "pagination": {"connection_path": ["repository", "labels"], "after_variable": "after",
                           "first_variable": "first", "max_pages": 5},
        }))
        self.assertIn("pagination", parsed.spec.optional)
        self.assertFalse(parsed.spec.graphql_mutation)

    def test_generic_graphql_rejects_unsafe_or_incomplete_pagination_descriptors(self):
        query = "query RepoLabels($owner: String!, $name: String!, $first: Int!, $after: String) { repository(owner: $owner, name: $name) { labels(first: $first, after: $after) { nodes { name } pageInfo { hasNextPage endCursor } } } }"
        base = {"query": query, "variables": {"owner": "example-org", "name": "example-repo", "first": 50, "after": None},
                "permissions": {"issues": "read"}}
        invalid = [
            {"connection_path": ["organization", "repositories"], "after_variable": "after", "first_variable": "first", "max_pages": 5},
            {"connection_path": ["repository", "labels"], "after_variable": "after", "first_variable": "first", "max_pages": 11},
            {"connection_path": ["repository", "labels"], "after_variable": "cursor", "first_variable": "first", "max_pages": 5},
            {"connection_path": ["repository", "labels"], "after_variable": "after", "first_variable": "first", "max_pages": 0},
        ]
        for descriptor in invalid:
            with self.subTest(descriptor=descriptor), self.assertRaises(TaskError):
                parse_request(body("graphql.request", {**base, "pagination": descriptor}))

    def test_generic_graphql_accepts_repository_bound_write_mutation(self):
        mutation = "mutation CreateIssue($repositoryId: ID!, $title: String!, $body: String!) { createIssue(input: {repositoryId: $repositoryId, title: $title, body: $body}) { issue { number title url } } }"
        parsed = parse_request(body("graphql.request", {
            "query": mutation,
            "variables": {"repositoryId": "MDEwOlJlcG9zaXRvcnkx", "title": "Gateway acceptance", "body": "temporary"},
            "permissions": {"issues": "write"},
        }))
        self.assertEqual(parsed.permissions, {"issues": "write"})
        self.assertTrue(parsed.spec.graphql)
        self.assertTrue(parsed.spec.graphql_mutation)
        self.assertTrue(parsed.spec.high_risk)

    def test_generic_graphql_create_ref_requires_canonical_branch_name(self):
        mutation = "mutation CreateRef($repositoryId: ID!, $name: String!, $oid: GitObjectID!) { createRef(input: {repositoryId: $repositoryId, name: $name, oid: $oid}) { ref { name } } }"
        base = {
            "query": mutation,
            "variables": {"repositoryId": "MDEwOlJlcG9zaXRvcnkx", "name": "refs/heads/feat/issue-14626", "oid": "a" * 40},
            "permissions": {"contents": "write"},
        }
        parsed = parse_request(body("graphql.request", base))
        self.assertEqual(parsed.permissions, {"contents": "write"})
        for name in (
            "refs/heads/docs/issue-1005-automatic-rollout",
            "refs/heads/feat/issue-0",
            "refs/heads/feat/issue-01",
            "refs/heads/feat/issue-123-extra",
            "refs/heads/feature/issue-123",
            "refs/heads/fix/issue-123-recovery-0",
            "refs/tags/v1.0",
        ):
            with self.subTest(name=name), self.assertRaises(TaskError):
                parse_request(body("graphql.request", {
                    **base, "variables": {**base["variables"], "name": name},
                }))

    def test_generic_graphql_mutations_fail_closed_without_repository_scope_or_write_permission(self):
        base = "mutation CreateIssue($repositoryId: ID!, $title: String!) { createIssue(input: {repositoryId: $repositoryId, title: $title}) { issue { number } } }"
        variables = {"repositoryId": "MDEwOlJlcG9zaXRvcnkx", "title": "temporary"}
        invalid = [
            {"query": base.replace("repositoryId: $repositoryId", "title: $title"),
             "variables": variables, "permissions": {"issues": "write"}},
            {"query": base, "variables": {**variables, "issueId": "MDU6SXNzdWU="},
             "permissions": {"issues": "write"}},
            {"query": base, "variables": variables, "permissions": {"issues": "read"}},
            {"query": base, "variables": variables, "permissions": {"organization_projects": "write"}},
        ]
        for params in invalid:
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("graphql.request", params))

    def test_generic_graphql_mutations_require_root_specific_minimum_permissions(self):
        mutation = "mutation CreateIssue($repositoryId: ID!, $title: String!) { createIssue(input: {repositoryId: $repositoryId, title: $title}) { issue { number } } }"
        variables = {"repositoryId": "MDEwOlJlcG9zaXRvcnkx", "title": "temporary"}
        with self.assertRaisesRegex(TaskError, "requires exactly"):
            parse_request(body("graphql.request", {
                "query": mutation, "variables": variables, "permissions": {"contents": "write"},
            }))
        pull_request = "mutation CreatePullRequest($repositoryId: ID!, $title: String!) { createPullRequest(input: {repositoryId: $repositoryId, title: $title, headRefName: \"feature/test\", baseRefName: \"main\"}) { pullRequest { number } } }"
        parsed = parse_request(body("graphql.request", {
            "query": pull_request, "variables": variables, "permissions": {"pull_requests": "write"},
        }))
        self.assertEqual(parsed.permissions, {"pull_requests": "write"})

    def test_generic_graphql_mutations_reject_unreviewed_dangerous_roots(self):
        mutation = "mutation DeleteRepository($repositoryId: ID!) { deleteRepository(input: {repositoryId: $repositoryId}) { clientMutationId } }"
        with self.assertRaisesRegex(TaskError, "not in the reviewed permission catalog"):
            parse_request(body("graphql.request", {
                "query": mutation,
                "variables": {"repositoryId": "MDEwOlJlcG9zaXRvcnkx"},
                "permissions": {"administration": "write"},
            }))

    def test_generic_graphql_mutations_reject_multiple_root_fields(self):
        mutation = "mutation Multi($repositoryId: ID!, $title: String!) { createIssue(input: {repositoryId: $repositoryId, title: $title}) { issue { number } } closeIssue(input: {repositoryId: $repositoryId}) { clientMutationId } }"
        with self.assertRaisesRegex(TaskError, "exactly one root"):
            parse_request(body("graphql.request", {
                "query": mutation,
                "variables": {"repositoryId": "MDEwOlJlcG9zaXRvcnkx", "title": "temporary"},
                "permissions": {"issues": "write"},
            }))

    def test_generic_rest_allows_only_valid_branch_ref_creation(self):
        parsed = parse_request(body("rest.request", {
            "method": "POST", "path": "/git/refs",
            "body": {"ref": "refs/heads/feat/issue-14626", "sha": "a" * 40},
        }))
        self.assertEqual(parsed.permissions, {"contents": "write"})
        self.assertTrue(parsed.spec.high_risk)
        for ref, sha in [
            ("refs/tags/v1.0", "a" * 40),
            ("refs/heads/../main", "a" * 40),
            ("refs/heads/bad", "not-a-full-sha"),
            ("refs/heads/docs/issue-1005-automatic-rollout", "a" * 40),
            ("refs/heads/feat/issue-0", "a" * 40),
            ("refs/heads/feat/issue-01", "a" * 40),
            ("refs/heads/feat/issue-123-extra", "a" * 40),
            ("refs/heads/feature/issue-123", "a" * 40),
            ("refs/heads/fix/issue-123-recovery-0", "a" * 40),
        ]:
            with self.subTest(ref=ref, sha=sha), self.assertRaises(TaskError):
                parse_request(body("rest.request", {
                    "method": "POST", "path": "/git/refs", "body": {"ref": ref, "sha": sha},
                }))

    def test_target_specific_branch_creation_requires_pinned_consumer_policy(self):
        target = "mojtaba-arvin/ai-service-marketplace"
        pin = "1c491eef3a34d8d7d9fc764909cfd3bbf7531bac"
        parsed = parse_request(body("rest.request", {
            "method": "POST",
            "path": "/git/refs",
            "body": {"ref": "refs/heads/work/issue-19336-execution", "sha": SHA},
            "expected_policy_blob_sha": pin,
        }, repository=target))
        self.assertEqual(parsed.permissions, {"contents": "write"})
        self.assertEqual(parsed.params["expected_policy_blob_sha"], pin)
        self.assertTrue(parsed.spec.high_risk)

        for params in (
            {
                "method": "POST", "path": "/git/refs",
                "body": {"ref": "refs/heads/work/issue-19336-execution", "sha": SHA},
            },
            {
                "method": "POST", "path": "/git/refs",
                "body": {"ref": "refs/heads/work/issue-19336-execution", "sha": SHA},
                "expected_policy_blob_sha": "0" * 40,
            },
        ):
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.request", params, repository=target))

        for branch_name in (
            "main",
            "ci/issue-581-maintainer-authorized-workflow-change-path",
            "chore/issue-962-template-update-0-2-23",
            "docs/issue-1019-accept-price-004",
            "work/issue-019336-execution",
        ):
            with self.subTest(branch_name=branch_name), self.assertRaises(TaskError):
                parse_request(body("rest.request", {
                    "method": "POST", "path": "/git/refs",
                    "body": {"ref": f"refs/heads/{branch_name}", "sha": SHA},
                    "expected_policy_blob_sha": pin,
                }, repository=target))

    def test_target_policy_pin_is_rejected_for_other_repositories_and_routes(self):
        pin = "1c491eef3a34d8d7d9fc764909cfd3bbf7531bac"
        with self.assertRaises(TaskError):
            parse_request(body("rest.request", {
                "method": "POST", "path": "/git/refs",
                "body": {"ref": "refs/heads/feat/issue-19336", "sha": SHA},
                "expected_policy_blob_sha": pin,
            }))
        with self.assertRaises(TaskError):
            parse_request(body("rest.request", {
                "method": "GET", "path": "/issues/19336",
                "expected_policy_blob_sha": pin,
            }, repository="mojtaba-arvin/ai-service-marketplace"))

    def test_generic_rest_workflow_file_updates_require_workflows_permission(self):
        workflow = parse_request(body("rest.request", {
            "method": "PUT",
            "path": "/contents/.github/workflows/template-update.yml",
            "body": {
                "message": "update workflow",
                "content": "YQ==",
                "sha": "a" * 40,
                "branch": "fix/template-update",
            },
        }))
        self.assertEqual(workflow.permissions, {"contents": "write", "workflows": "write"})

        ordinary_file = parse_request(body("rest.request", {
            "method": "PUT",
            "path": "/contents/README.md",
            "body": {
                "message": "update readme",
                "content": "YQ==",
                "sha": "a" * 40,
                "branch": "fix/template-update",
            },
        }))
        self.assertEqual(ordinary_file.permissions, {"contents": "write"})

    def test_generic_rest_allows_effective_collaborator_permission_lookup_with_metadata_read(self):
        parsed = parse_request(body("rest.request", {
            "method": "GET", "path": "/collaborators/example-user/permission",
        }))
        self.assertEqual(parsed.permissions, {"metadata": "read"})
        self.assertFalse(parsed.spec.collection)
        for username in ("", "../admin", "user/name", "user?x=1", "%2e%2e"):
            with self.subTest(username=username), self.assertRaises(TaskError):
                parse_request(body("rest.request", {
                    "method": "GET", "path": f"/collaborators/{username}/permission",
                }))

    def test_generic_rest_resolves_endpoint_permissions_and_rejects_arbitrary_routes(self):
        parsed = parse_request(body("rest.request", {"method": "GET", "path": "/deployments"}))
        self.assertEqual(parsed.permissions, {"deployments": "read"})
        self.assertTrue(parsed.spec.collection)
        suite = parse_request(body("rest.request", {"method": "GET", "path": "/check-suites/134340597358/check-runs"}))
        self.assertEqual(suite.permissions, {"checks": "read"})
        self.assertTrue(suite.spec.collection)
        status_write=parse_request(body("rest.deployment_statuses.create",{"deployment_id":2,"state":"inactive","description":"retired"}))
        self.assertEqual(status_write.permissions,{"deployments":"write"})
        self.assertTrue(status_write.spec.high_risk)
        delete=parse_request(body("rest.deployments.delete",{"deployment_id":2,"expected_sha":"a"*40,"expected_environment":"production"}))
        self.assertEqual(delete.permissions,{"deployments":"write"})
        for bad in ({"deployment_id":0,"state":"inactive"},{"deployment_id":2,"state":"unknown"},{"deployment_id":2,"state":"inactive","environment_url":"http://bad"}):
            with self.subTest(bad=bad), self.assertRaises(TaskError):
                parse_request(body("rest.deployment_statuses.create",bad))
        with self.assertRaises(TaskError):
            parse_request(body("rest.deployments.delete",{"deployment_id":2,"expected_sha":"bad","expected_environment":"production"}))
        create=parse_request(body("rest.deployments.create",{"ref":"main","environment":"gateway-smoke","auto_merge":False,"required_contexts":[]}))
        self.assertEqual(create.permissions,{"deployments":"write"})
        self.assertTrue(create.spec.high_risk)
        for bad in (
            {"ref":"main","environment":"gateway-smoke","required_contexts":[]},
            {"ref":"main","environment":"gateway-smoke","auto_merge":False,"required_contexts":[{}]},
            {"ref":"main","environment":"gateway-smoke","auto_merge":False,"required_contexts":[],"transient_environment":"yes"},
        ):
            with self.subTest(bad=bad), self.assertRaises(TaskError):
                parse_request(body("rest.deployments.create",bad))
        batch=parse_request(body("rest.deployments.cleanup",{"deployments":[{"deployment_id":2,"expected_sha":"a"*40,"expected_environment":"production"}]}))
        self.assertEqual(batch.permissions,{"deployments":"write"})
        self.assertTrue(batch.spec.high_risk)
        for items in (
            [{"deployment_id":2,"expected_sha":"a"*40,"expected_environment":"production"},{"deployment_id":2,"expected_sha":"a"*40,"expected_environment":"production"}],
            [{"deployment_id":2,"expected_sha":"bad","expected_environment":"production"}],
            [{"deployment_id":2,"expected_sha":"a"*40,"expected_environment":"production","extra":True}],
        ):
            with self.subTest(items=items), self.assertRaises(TaskError):
                parse_request(body("rest.deployments.cleanup",{"deployments":items}))
        write = parse_request(body("rest.request", {"method": "POST", "path": "/issues", "body": {"title": "test"}}))
        self.assertEqual(write.permissions, {"issues": "write"})
        self.assertTrue(write.spec.high_risk)
        for params in (
            {"method": "GET", "path": "https://evil.invalid"},
            {"method": "GET", "path": "/repos/other/repo/issues"},
            {"method": "DELETE", "path": "/issues/1"},
            {"method": "GET", "path": "/issues/../secrets"},
            {"method": "GET", "path": "/check-suites/0/check-runs"},
            {"method": "GET", "path": "/issues/%2e%2e/secrets"},
            {"method": "POST", "path": "/issues", "body": {"title": "x", "token": "secret"}},
            {"method": "GET", "path": "/issues", "query": {"access_token": "secret"}},
            {"method": "POST", "path": "/issues", "body": {"body": "missing title"}},
        ):
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.request", params))

    def branch_delete_params(self, **overrides):
        params = {
            "ref": "heads/fix/old",
            "expected_sha": SHA,
            "expected_default_branch_sha": SHA,
            "lifecycle_disposition": "DELETE",
            "lifecycle_evidence": f"Reviewed fix/old at {SHA}; unique commits preserved and no active dependencies remain.",
            "confirm_no_linked_issue_work": True,
        }
        params.update(overrides)
        return params

    def test_ref_delete_requires_sha_default_sha_and_explicit_lifecycle_disposition(self):
        for params in (
            {"ref": "heads/release-candidate"},
            self.branch_delete_params(expected_sha="not-a-sha"),
            self.branch_delete_params(expected_default_branch_sha="not-a-sha"),
            self.branch_delete_params(lifecycle_disposition="UNRESOLVED"),
            self.branch_delete_params(confirm_no_linked_issue_work=False),
            self.branch_delete_params(lifecycle_evidence="short"),
        ):
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.refs.delete", params))

    def test_ref_delete_contract_allows_gateway_to_derive_no_linked_work_from_live_preflight(self):
        params = self.branch_delete_params()
        params.pop("confirm_no_linked_issue_work")
        parsed = parse_request(body("rest.refs.delete", params))
        self.assertNotIn("confirm_no_linked_issue_work", parsed.params)

    def test_ref_delete_accepts_explicit_replacement_pr_proof_reference(self):
        params = self.branch_delete_params(
            lifecycle_evidence=(
                f"Exact target ref heads/fix/old at expected SHA {SHA}; "
                f"replacement PR #630 branch replacement-branch head {'9' * 40}."
            ),
            replacement_pr_number=630,
            replacement_pr_branch="replacement-branch",
            replacement_pr_head_sha="9" * 40,
        )
        parsed = parse_request(body("rest.refs.delete", params))
        self.assertEqual(parsed.params["replacement_pr_number"], 630)
        self.assertEqual(parsed.params["replacement_pr_branch"], "replacement-branch")
        self.assertEqual(parsed.params["replacement_pr_head_sha"], "9" * 40)

    def test_ref_delete_accepts_pinned_batch_authorization_reference(self):
        params = self.branch_delete_params(
            batch_authorization_issue_number=5322,
            batch_authorization_sha256="d" * 64,
            batch_authorization_default_branch="research/reboot-core",
        )
        parsed = parse_request(body("rest.refs.delete", params))
        self.assertEqual(parsed.params["batch_authorization_issue_number"], 5322)
        self.assertEqual(parsed.params["batch_authorization_sha256"], "d" * 64)
        self.assertEqual(parsed.params["batch_authorization_default_branch"], "research/reboot-core")

    def test_ref_delete_rejects_incomplete_or_invalid_batch_authorization_reference(self):
        for params in (
            self.branch_delete_params(batch_authorization_issue_number=5322),
            self.branch_delete_params(batch_authorization_sha256="d" * 64, batch_authorization_default_branch="main"),
            self.branch_delete_params(batch_authorization_issue_number=5322, batch_authorization_sha256="d" * 64),
            self.branch_delete_params(batch_authorization_issue_number=0, batch_authorization_sha256="d" * 64, batch_authorization_default_branch="main"),
            self.branch_delete_params(batch_authorization_issue_number=True, batch_authorization_sha256="d" * 64, batch_authorization_default_branch="main"),
            self.branch_delete_params(batch_authorization_issue_number=5322, batch_authorization_sha256="D" * 64, batch_authorization_default_branch="main"),
            self.branch_delete_params(batch_authorization_issue_number=5322, batch_authorization_sha256="short", batch_authorization_default_branch="main"),
            self.branch_delete_params(batch_authorization_issue_number=5322, batch_authorization_sha256="d" * 64, batch_authorization_default_branch="../main"),
            self.branch_delete_params(batch_authorization_issue_number=5322, batch_authorization_sha256="d" * 64, batch_authorization_default_branch="research/../main"),
            self.branch_delete_params(batch_authorization_issue_number=5322, batch_authorization_sha256="d" * 64, batch_authorization_default_branch="research//reboot-core"),
            self.branch_delete_params(batch_authorization_issue_number=5322, batch_authorization_sha256="d" * 64, batch_authorization_default_branch="research/.hidden"),
            self.branch_delete_params(batch_authorization_issue_number=5322, batch_authorization_sha256="d" * 64, batch_authorization_default_branch="research/reboot-core.lock"),
        ):
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.refs.delete", params))

    def test_ref_delete_schema_documents_pinned_batch_authorization_pair(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "schemas/gateway-request-v1.schema.json").read_text(encoding="utf-8"))
        serialized = json.dumps(schema)
        self.assertIn("batch_authorization_issue_number", serialized)
        self.assertIn("batch_authorization_sha256", serialized)
        self.assertIn("batch_authorization_default_branch", serialized)
        ref_delete = next(item for item in schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "rest.refs.delete")
        confirmation = ref_delete["then"]["properties"]["params"]["properties"]["confirm_no_linked_issue_work"]
        self.assertIs(confirmation.get("const"), True)
        self.assertIn('"dependentRequired"', serialized)

    def test_ref_delete_accepts_archive_proof_only_as_a_complete_pair(self):
        params = self.branch_delete_params(
            archive_tag="archive/issue-654-superseded-pr682-20261212",
            expected_archive_tag_sha="c" * 40,
        )
        parsed = parse_request(body("rest.refs.delete", params))
        self.assertEqual(parsed.params["archive_tag"], params["archive_tag"])
        self.assertEqual(parsed.params["expected_archive_tag_sha"], "c" * 40)

    def test_ref_delete_rejects_incomplete_or_unsafe_archive_proof(self):
        for params in (
            self.branch_delete_params(archive_tag="archive/issue-654"),
            self.branch_delete_params(expected_archive_tag_sha="c" * 40),
            self.branch_delete_params(archive_tag="release/v1.0", expected_archive_tag_sha="c" * 40),
            self.branch_delete_params(archive_tag="archive/", expected_archive_tag_sha="c" * 40),
            self.branch_delete_params(archive_tag="archive/../release", expected_archive_tag_sha="c" * 40),
            self.branch_delete_params(archive_tag="archive/issue-654", expected_archive_tag_sha="not-a-sha"),
        ):
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.refs.delete", params))

    def test_ref_delete_schema_documents_archive_tag_pair(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "schemas/gateway-request-v1.schema.json").read_text(encoding="utf-8"))
        self.assertIn("rest.refs.delete", json.dumps(schema))
        serialized = json.dumps(schema)
        self.assertIn("expected_archive_tag_sha", serialized)
        self.assertIn('"dependentRequired"', serialized)

    def test_ref_delete_accepts_policy_driven_discard_and_rejects_conflicting_confirmation(self):
        params = self.branch_delete_params()
        params["lifecycle_disposition"] = "DISCARD"
        parsed_without_prompt = parse_request(body("rest.refs.delete", params))
        self.assertEqual(parsed_without_prompt.params["lifecycle_disposition"], "DISCARD")
        params["confirm_unique_content_discard"] = False
        with self.assertRaises(TaskError):
            parse_request(body("rest.refs.delete", params))
        params["confirm_unique_content_discard"] = True
        parsed = parse_request(body("rest.refs.delete", params))
        self.assertEqual(parsed.params["lifecycle_disposition"], "DISCARD")
        self.assertTrue(parsed.params["confirm_unique_content_discard"])
        params["archive_tag"] = "archive/old-branch"
        params["expected_archive_tag_sha"] = "c" * 40
        with self.assertRaises(TaskError):
            parse_request(body("rest.refs.delete", params))

    def test_ref_delete_requests_permissions_for_complete_lifecycle_preflight(self):
        parsed = parse_request(body("rest.refs.delete", self.branch_delete_params()))
        self.assertEqual(parsed.permissions, {
            "contents": "write",
            "administration": "read",
            "pull_requests": "read",
            "issues": "read",
            "actions": "read",
        })

    def test_ref_delete_requires_only_a_safe_branch_ref(self):
        with self.assertRaises(TaskError):
            parse_request(body("rest.refs.delete", self.branch_delete_params(ref="tags/v1.0")))
        parsed_main = parse_request(body("rest.refs.delete", self.branch_delete_params(ref="heads/main")))
        self.assertEqual(parsed_main.permissions["contents"], "write")
        parsed = parse_request(body("rest.refs.delete", self.branch_delete_params()))
        self.assertEqual(parsed.permissions, {
            "contents": "write",
            "administration": "read",
            "pull_requests": "read",
            "issues": "read",
            "actions": "read",
        })
        self.assertTrue(parsed.spec.high_risk)

    def test_tag_delete_keeps_its_supported_expected_sha_precondition(self):
        with self.assertRaises(TaskError):
            parse_request(body("rest.tags.delete", {"tag": "v1.0", "expected_sha": "short"}))
        parsed = parse_request(body("rest.tags.delete", {"tag": "v1.0", "expected_sha": SHA}))
        self.assertEqual(parsed.params["expected_sha"], SHA)

    def test_environment_lifecycle_excludes_general_secret_and_variable_access(self):
        self.assertFalse(any("secrets" in name or "variables" in name for name in OPERATIONS))
        self.assertEqual(CAPABILITY_TRANSPORTS["GH-019"],(
            "rest.environments.list","rest.environments.get","rest.environments.create","rest.environments.update","rest.environments.delete"))
        self.assertEqual(parse_request(body("rest.environments.list",{})).permissions,{"actions":"read"})
        self.assertEqual(parse_request(body("rest.environments.get",{"environment_name":"staging"})).permissions,{"actions":"read"})
        deletion=parse_request(body("rest.environments.delete",{
            "environment_name":"stale-env","expected_updated_at":"2026-12-08T08:00:00Z",
            "expected_config_sha256":"a"*64,"confirm_delete_protection_rules":True,
            "confirm_delete_environment_secrets":True}))
        self.assertEqual(deletion.permissions,{"actions":"read","administration":"write","deployments":"read","contents":"read"})
        self.assertTrue(deletion.spec.high_risk)
        for bad in (
            {"environment_name":"stale-env","expected_updated_at":"2026-12-08T08:00:00Z","expected_config_sha256":"bad","confirm_delete_protection_rules":True,"confirm_delete_environment_secrets":True},
            {"environment_name":"stale-env","expected_updated_at":"2026-12-08T08:00:00Z","expected_config_sha256":"a"*64,"confirm_delete_protection_rules":True},
            {"environment_name":"stale-env","expected_updated_at":"2026-12-08T08:00:00Z","expected_config_sha256":"a"*64,"confirm_delete_protection_rules":True,"confirm_delete_environment_secrets":False},
        ):
            with self.subTest(bad=bad), self.assertRaises(TaskError):
                parse_request(body("rest.environments.delete",bad))

    def test_process_pause_capability_is_fixed_boolean_and_high_risk_for_set(self):
        self.assertEqual(CAPABILITY_TRANSPORTS["GH-025"], (
            "repository.process_pause.get", "repository.process_pause.set",
        ))
        inspected = parse_request(body("repository.process_pause.get", {}))
        self.assertEqual(inspected.permissions, {"actions_variables": "read"})
        self.assertEqual(permission_outputs(inspected)["actions_variables"], "read")
        self.assertFalse(inspected.spec.high_risk)
        updated = parse_request(body("repository.process_pause.set", {"value": True}))
        self.assertEqual(updated.permissions, {"actions_variables": "write"})
        self.assertEqual(permission_outputs(updated)["actions_variables"], "write")
        self.assertTrue(updated.spec.high_risk)
        for bad in ({"value": "true"}, {"value": 1}, {"value": None}, {"value": True, "name": "OTHER_VARIABLE"}):
            with self.subTest(bad=bad), self.assertRaises(TaskError):
                parse_request(body("repository.process_pause.set", bad))
        self.assertFalse(any(name.startswith("rest.actions.variables") for name in OPERATIONS))
        with self.assertRaises(TaskError):
            parse_request(body("rest.request", {"method": "GET", "path": "/actions/variables", "query": {}}))

    def test_environment_create_update_require_exact_protection_and_branch_policy_contract(self):
        common={
            "environment_name":"pypi","wait_timer":0,"prevent_self_review":False,
            "reviewers":[],"deployment_branch_policy":{"protected_branches":False,"custom_branch_policies":True},
            "branch_policies":[{"name":"main","type":"branch"},{"name":"v*","type":"tag"}],"can_admins_bypass":False,
        }
        created=parse_request(body("rest.environments.create",common))
        self.assertEqual(created.permissions,{"actions":"read","administration":"write"})
        self.assertTrue(created.spec.high_risk)
        updated=parse_request(body("rest.environments.update",{
            **common,"expected_updated_at":"2026-12-13T00:00:00Z",
            "expected_config_sha256":"a"*64,"expected_branch_policies":["main","v*"],
        }))
        self.assertEqual(updated.permissions,{"actions":"read","administration":"write"})
        self.assertTrue(updated.spec.high_risk)
        invalid=[
            {**common,"wait_timer":-1},
            {**common,"wait_timer":True},
            {**common,"prevent_self_review":"true"},
            {**common,"reviewers":[{"type":"User","id":0}]},
            {**common,"reviewers":[{"type":"Organization","id":3}]},
            {**common,"reviewers":[{"type":"User","id":3},{"type":"User","id":3}]},
            {**common,"deployment_branch_policy":{"protected_branches":True,"custom_branch_policies":True}},
            {**common,"branch_policies":[{"name":"main","type":"branch"},{"name":"main","type":"tag"}]},
            {**common,"branch_policies":[]},
            {**common,"can_admins_bypass":1},
        ]
        for params in invalid:
            with self.subTest(params=params),self.assertRaises(TaskError):
                parse_request(body("rest.environments.create",params))
        for bad in (
            {"expected_updated_at":"2026-12-13T00:00:00Z","expected_config_sha256":"bad","expected_branch_policies":[]},
            {"expected_updated_at":"2026-12-13T00:00:00Z","expected_config_sha256":"a"*64,"expected_branch_policies":["main","main"]},
        ):
            with self.subTest(bad=bad),self.assertRaises(TaskError):
                parse_request(body("rest.environments.update",{**common,**bad}))

    def test_release_asset_artifact_contract_is_bounded_and_minimum_permission(self):
        params = {
            "release_id": 7, "name": "release.tar.gz", "content_type": "application/gzip",
            "artifact_run_id": 123, "artifact_name": "release-bundle",
            "artifact_path": "dist/release.tar.gz", "sha256": "b" * 64,
        }
        request = parse_request(body("rest.releases.asset_upload_from_artifact", params))
        self.assertEqual(request.permissions, {"actions": "read", "contents": "write"})
        self.assertTrue(request.spec.high_risk)
        self.assertIn("rest.releases.asset_upload_from_artifact", CAPABILITY_TRANSPORTS["GH-008"])

    def test_release_asset_artifact_rejects_path_traversal_and_bad_digest(self):
        params = {
            "release_id": 7, "name": "release.tar.gz", "content_type": "application/gzip",
            "artifact_run_id": 123, "artifact_name": "release-bundle",
            "artifact_path": "../release.tar.gz", "sha256": "b" * 64,
        }
        with self.assertRaises(TaskError):
            parse_request(body("rest.releases.asset_upload_from_artifact", params))
        params["artifact_path"] = "dist/release.tar.gz"
        params["sha256"] = "not-a-digest"
        with self.assertRaises(TaskError):
            parse_request(body("rest.releases.asset_upload_from_artifact", params))

    def test_graphql_projects_must_match_repository_organization(self):
        with self.assertRaises(TaskError):
            parse_request(body("graphql.projects.list", {"organization": "other-org"}))
        parsed = parse_request(body("graphql.projects.list", {"organization": "example-org", "first": 20}))
        self.assertEqual(parsed.permissions, {"organization_projects": "read"})

    def test_label_names_accept_internal_spaces_and_keep_other_resource_rules_strict(self):
        created = parse_request(body("rest.labels.create", {"name": "Gateway Request", "color": "ededed"}))
        self.assertEqual(created.params["name"], "Gateway Request")
        updated = parse_request(body("rest.labels.update", {
            "name": "Gateway Request", "new_name": "Gateway Request v2",
        }))
        self.assertEqual(updated.params["new_name"], "Gateway Request v2")
        deleted = parse_request(body("rest.labels.delete", {"name": "Gateway Request"}))
        self.assertTrue(deleted.spec.high_risk)
        namespaced = parse_request(body("rest.labels.create", {"name": "kind:process", "color": "ededed"}))
        self.assertEqual(namespaced.params["name"], "kind:process")
        for invalid_name in (" Gateway Request", "Gateway Request ", "x" * 51):
            with self.subTest(name=invalid_name), self.assertRaises(TaskError):
                parse_request(body("rest.labels.delete", {"name": invalid_name}))
        with self.assertRaises(TaskError):
            parse_request(body("rest.tags.create", {
                "tag": "kind:process", "target_sha": SHA, "message": "test tag",
                "idempotency_key": "tag-create-20261214-03",
            }))

    def test_permission_selection_is_minimal_per_operation(self):
        self.assertEqual(parse_request(body("rest.labels.list", {})).permissions, {"issues": "read"})
        self.assertEqual(parse_request(body("rest.labels.create", {"name":"bug","color":"ff0000"})).permissions, {"issues":"write"})
        self.assertEqual(parse_request(body("rest.check_runs.list", {"sha":SHA})).permissions, {"checks":"read"})
        self.assertEqual(parse_request(body("rest.environments.list", {})).permissions,{"actions":"read"})

    def test_gh007_catalog_documents_conditional_release_tag_scope(self):
        root = Path(__file__).resolve().parents[1]
        catalog = json.loads(
            (root / "docs/reference/gateway/github-app-capabilities.json").read_text(
                encoding="utf-8"
            )
        )
        capability = next(
            item for item in catalog["capabilities"] if item["id"] == "GH-007"
        )
        self.assertEqual(
            capability["conditional_permissions"],
            [
                {
                    "when": "tag name starts with v",
                    "permissions": ["administration:write"],
                    "reason": (
                        "The target may protect refs/tags/v* with a RepositoryRole:admin "
                        "creation rule. The operation requests the installation's admin "
                        "scope for this tag namespace without adding a bypass actor or "
                        "changing the ruleset."
                    ),
                }
            ],
        )

    def test_release_tag_creation_requests_admin_scope_without_broadening_other_tags(self):
        release_tag = parse_request(body("rest.tags.create", {
            "tag": "v1.6.0", "target_sha": SHA, "message": "release",
            "idempotency_key": "tag-create-20261214-01",
        }))
        self.assertEqual(release_tag.permissions, {"contents": "write"})
        self.assertEqual(required_permissions_for_request(release_tag), {
            "contents": "write",
            "administration": "write",
        })
        outputs = permission_outputs(release_tag)
        self.assertEqual(outputs["contents"], "write")
        self.assertEqual(outputs["administration"], "write")

        ordinary_tag = parse_request(body("rest.tags.create", {
            "tag": "gateway-acceptance-20261211", "target_sha": SHA, "message": "acceptance",
            "idempotency_key": "tag-create-20261214-02",
        }))
        self.assertEqual(required_permissions_for_request(ordinary_tag), {
            "contents": "write",
        })


    def test_tag_and_release_creation_require_valid_idempotency_and_release_metadata(self):
        with self.assertRaises(TaskError):
            parse_request(body("rest.tags.create", {
                "tag": "gateway-test", "target_sha": SHA, "message": "test",
            }))
        with self.assertRaises(TaskError):
            parse_request(body("rest.tags.create", {
                "tag": "gateway-test", "target_sha": SHA, "message": "test",
                "idempotency_key": "short",
            }))
        valid = {
            "tag_name": "v1.2.3", "name": "v1.2.3",
            "body": "## [1.2.3] - 2026-12-14\\nRelease notes",
            "prerelease": False, "idempotency_key": "release-create-20261214-01",
        }
        self.assertEqual(parse_request(body("rest.releases.create", valid)).params["name"], "v1.2.3")
        with self.assertRaises(TaskError):
            parse_request(body("rest.releases.create", {**valid, "name": "Product-v1.2.3"}))
        with self.assertRaises(TaskError):
            parse_request(body("rest.releases.create", {**valid, "prerelease": "false"}))
        with self.assertRaises(TaskError):
            parse_request(body("rest.releases.create", {k:v for k,v in valid.items() if k != "idempotency_key"}))


    def test_orphaned_workflow_run_deletion_requires_exact_identity_and_is_high_risk(self):
        params = {
            "run_id": 123,
            "expected_head_branch": "fix/issue-136-pin-gateway-contracts",
            "expected_head_sha": SHA,
            "source_pull_request_number": 174,
        }
        request = parse_request(body("workflow.run.delete_orphaned", params))
        self.assertEqual(request.spec.capability_id, "GH-002")
        self.assertTrue(request.spec.high_risk)
        self.assertEqual(
            request.permissions,
            {"actions": "write", "pull_requests": "read", "contents": "read"},
        )
        self.assertIn("workflow.run.delete_orphaned", CAPABILITY_TRANSPORTS["GH-002"])

        for invalid in (
            {**params, "expected_head_branch": "main"},
            {**params, "expected_head_sha": "not-a-full-sha"},
            {**params, "source_pull_request_number": 0},
            {**params, "run_id": True},
        ):
            with self.assertRaises(TaskError):
                parse_request(body("workflow.run.delete_orphaned", invalid))

    def test_orphaned_workflow_run_deletion_schema_is_exact_and_high_risk(self):
        schema = json.loads(
            (Path(__file__).resolve().parents[1] / "schemas/gateway-request-v1.schema.json").read_text(encoding="utf-8")
        )
        self.assertIn("workflow.run.delete_orphaned", schema["properties"]["operation"]["enum"])
        condition = next(
            item for item in schema["allOf"]
            if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "workflow.run.delete_orphaned"
        )
        params_schema = condition["then"]["properties"]["params"]
        self.assertTrue(params_schema["additionalProperties"] is False)
        self.assertEqual(
            set(params_schema["required"]),
            {"run_id", "expected_head_branch", "expected_head_sha", "source_pull_request_number"},
        )

class GatewayTransportSafetyTests(unittest.TestCase):
    def test_client_rejects_untrusted_hosts_and_path_traversal(self):
        client = GitHubClient("test-token")
        with self.assertRaises(TaskError):
            client.request("GET", "/repos/a/b", host="https://evil.invalid")
        with self.assertRaises(TaskError):
            client.request("GET", "/repos/a/../b")

    def test_workflow_run_name_correlation_requires_the_exact_input(self):
        yaml_text = "run-name: maintenance / ${{ inputs.gateway_request_id }}\\non:\\n  workflow_dispatch:\\n"
        self.assertTrue(_run_name_contains_request_input(yaml_text, "gateway_request_id"))
        self.assertFalse(_run_name_contains_request_input(yaml_text, "other_request_id"))
        self.assertFalse(_run_name_contains_request_input("on:\\n  workflow_dispatch:\\n", "gateway_request_id"))
    def test_ruleset_mutations_include_explicit_delete_and_are_high_risk(self):
        delete_request = parse_request(body("rest.rulesets.delete", {"ruleset_id": 42}))
        self.assertEqual(delete_request.permissions, {"administration": "write"})
        self.assertTrue(delete_request.spec.high_risk)
        update_request = parse_request(body("rest.rulesets.update", {
            "ruleset_id": 42,
            "ruleset": {
                "name": "relaxed-policy",
                "target": "branch",
                "enforcement": "evaluate",
                "conditions": {},
                "rules": [],
            },
        }))
        self.assertTrue(update_request.spec.high_risk)

class ArtifactBackedReleaseUploadTests(unittest.TestCase):
    def _request(self, **overrides):
        params = {
            "release_id": 7, "name": "release.tar.gz", "content_type": "application/gzip",
            "artifact_run_id": 123, "artifact_name": "release-bundle",
            "artifact_path": "dist/release.tar.gz", "sha256": "b" * 64,
        }
        params.update(overrides)
        return parse_request(body("rest.releases.asset_upload_from_artifact", params))

    def test_artifact_payload_checks_repository_run_and_sha256(self):
        from pathlib import Path
        from unittest.mock import patch
        from gateway.api_executor import _artifact_payload
        import hashlib
        payload=b"release artifact"
        request=self._request(sha256=hashlib.sha256(payload).hexdigest())
        class Client:
            def get(self, path):
                return {"repository":{"full_name":REPOSITORY},"status":"completed",
                        "conclusion":"success","head_sha":SHA}
            def paginate(self, path):
                return [{"id":55,"name":"release-bundle","expired":False,"size_in_bytes":len(payload)}]
        def download(command, **kwargs):
            root=Path(command[-1])
            target=root/"dist"/"release.tar.gz"
            target.parent.mkdir(parents=True)
            target.write_bytes(payload)
        with patch("gateway.api_executor.subprocess.run", side_effect=download):
            raw, source=_artifact_payload(Client(),request,"app-token")
        self.assertEqual(raw,payload)
        self.assertEqual(source["sha256"],hashlib.sha256(payload).hexdigest())
        self.assertEqual(source["artifact_id"],55)

    def test_artifact_payload_rejects_cross_repository_and_expired_artifact(self):
        from gateway.api_executor import _artifact_payload, TaskError
        request=self._request()
        class CrossRepo:
            def get(self,path):
                return {"repository":{"full_name":"other-org/other-repo"},"status":"completed","conclusion":"success"}
            def paginate(self,path): return []
        with self.assertRaises(TaskError):
            _artifact_payload(CrossRepo(),request,"app-token")
        class Expired:
            def get(self,path):
                return {"repository":{"full_name":REPOSITORY},"status":"completed","conclusion":"success"}
            def paginate(self,path):
                return [{"id":55,"name":"release-bundle","expired":True,"size_in_bytes":12}]
        with self.assertRaises(TaskError):
            _artifact_payload(Expired(),request,"app-token")

    def test_artifact_payload_rejects_checksum_mismatch(self):
        from pathlib import Path
        from unittest.mock import patch
        from gateway.api_executor import _artifact_payload, TaskError
        request=self._request()
        class Client:
            def get(self,path):
                return {"repository":{"full_name":REPOSITORY},"status":"completed","conclusion":"success"}
            def paginate(self,path):
                return [{"id":55,"name":"release-bundle","expired":False,"size_in_bytes":12}]
        def download(command, **kwargs):
            target=Path(command[-1])/"dist"/"release.tar.gz"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"tampered")
        with patch("gateway.api_executor.subprocess.run", side_effect=download):
            with self.assertRaises(TaskError):
                _artifact_payload(Client(),request,"app-token")

    def test_pull_request_branch_update_requires_positive_number_and_full_lowercase_head_sha(self):
        params = {"pull_number": 12, "expected_head_sha": SHA}
        parsed = parse_request(body("rest.pull_requests.update_branch", params))
        self.assertEqual(parsed.permissions, {"pull_requests": "write", "contents": "write", "workflows": "write"})
        self.assertTrue(parsed.spec.high_risk)
        invalid = [
            {"pull_number": 0, "expected_head_sha": SHA},
            {"pull_number": True, "expected_head_sha": SHA},
            {"pull_number": 12, "expected_head_sha": "A" * 40},
            {"pull_number": 12, "expected_head_sha": "not-a-sha"},
        ]
        for params in invalid:
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.pull_requests.update_branch", params))

    def test_pull_request_branch_update_rejects_unknown_parameters(self):
        with self.assertRaises(TaskError):
            parse_request(body("rest.pull_requests.update_branch", {
                "pull_number": 12, "expected_head_sha": SHA, "base_branch": "main",
            }))

    def test_repository_metadata_update_accepts_only_boolean_template_flag(self):
        parsed = parse_request(body("rest.repository.metadata.update", {"is_template": True}))
        self.assertEqual(parsed.permissions, {"administration": "write"})
        self.assertEqual(parsed.spec.optional, frozenset({"description", "topics", "is_template", "homepage"}))
        self.assertTrue(parsed.spec.high_risk)
        for value in (None, "true", 1, 0, []):
            with self.subTest(value=value), self.assertRaises(TaskError):
                parse_request(body("rest.repository.metadata.update", {"is_template": value}))

    def test_repository_metadata_update_rejects_empty_and_unknown_fields(self):
        for params in ({}, {"private": True}, {"has_issues": False}):
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.repository.metadata.update", params))

    def test_repository_auto_merge_update_requires_exact_boolean_and_admin_permission(self):
        for value in (True, False):
            parsed = parse_request(body("rest.repository.auto_merge.update", {"allow_auto_merge": value}))
            self.assertEqual(parsed.permissions, {"administration": "write"})
            self.assertEqual(parsed.spec.required, frozenset({"allow_auto_merge"}))
            self.assertTrue(parsed.spec.high_risk)
        for params in ({}, {"allow_auto_merge": None}, {"allow_auto_merge": "true"},
                       {"allow_auto_merge": 1}, {"allow_auto_merge": False, "description": "unexpected"}):
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.repository.auto_merge.update", params))

    def test_repository_default_branch_update_requires_exact_preconditions_and_admin_permission(self):
        params = {
            "expected_current_default_branch": "research/reboot-core",
            "default_branch": "main",
            "expected_target_sha": SHA,
        }
        parsed = parse_request(body("rest.repository.default_branch.update", params))
        self.assertEqual(parsed.permissions, {"administration": "write"})
        self.assertEqual(parsed.spec.required, frozenset(params))
        self.assertTrue(parsed.spec.high_risk)
        self.assertEqual(CAPABILITY_TRANSPORTS["GH-026"], ("rest.repository.default_branch.update",))
        for invalid in (
            {},
            {**params, "expected_current_default_branch": "../main"},
            {**params, "expected_current_default_branch": "refs/heads/main"},
            {**params, "default_branch": "main//other"},
            {**params, "default_branch": "main/../other"},
            {**params, "default_branch": "main..other"},
            {**params, "default_branch": "branch."},
            {**params, "default_branch": "main/"},
            {**params, "expected_target_sha": "A" * 40},
            {**params, "expected_target_sha": "not-a-sha"},
            {**params, "private": True},
        ):
            with self.subTest(params=invalid), self.assertRaises(TaskError):
                parse_request(body("rest.repository.default_branch.update", invalid))

    def test_default_branch_operation_is_registered_in_both_protocol_schemas(self):
        root = Path(__file__).resolve().parents[1]
        for schema_path in ("schemas/gateway-request-v1.schema.json", "schemas/gateway-protocol-v1.schema.json"):
            schema = json.loads((root / schema_path).read_text(encoding="utf-8"))
            self.assertIn("rest.repository.default_branch.update", schema["properties"]["operation"]["enum"])

    def test_repository_metadata_update_accepts_homepage_field(self):
        parsed = parse_request(body("rest.repository.metadata.update", {
            "homepage": "https://example.com/project/",
        }))
        self.assertIn("homepage", parsed.spec.optional)
        self.assertEqual(parsed.permissions, {"administration": "write"})

    def test_repository_metadata_homepage_is_validated_and_read_back(self):
        from unittest.mock import patch
        from gateway.api_executor import execute

        request = parse_request(body("rest.repository.metadata.update", {
            "homepage": "https://example.com/project/",
        }))

        class Client:
            def __init__(self):
                self.homepage = None
                self.writes = []
            def get(self, path):
                if path == "/repos/example-org/example-repo":
                    return {"id": 123, "full_name": REPOSITORY, "homepage": self.homepage}
                if path.endswith("/topics"):
                    return {"names": []}
                raise AssertionError(path)
            def request(self, method, path, payload=None, **kwargs):
                self.writes.append((method, path, payload))
                self.homepage = payload["homepage"]
                return ({}, {})

        client = Client()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request, "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["verified_fields"], ["homepage"])
        self.assertEqual(client.homepage, "https://example.com/project/")
        self.assertEqual(client.writes, [("PATCH", "/repos/example-org/example-repo", {
            "homepage": "https://example.com/project/",
        })])

        for value in ("javascript:alert(1)", "ftp://example.com", "//example.com", "https://", "https://user:pass@example.com"):
            invalid = parse_request(body("rest.repository.metadata.update", {"homepage": value}))
            with patch("gateway.api_executor.GitHubClient", return_value=client):
                with self.subTest(value=value), self.assertRaises(TaskError):
                    execute(invalid, "app-token")




class PullRequestBranchUpdateExecutorTests(unittest.TestCase):
    def _request(self, expected_head_sha=SHA):
        return parse_request(body("rest.pull_requests.update_branch", {
            "pull_number": 7, "expected_head_sha": expected_head_sha,
        }))

    @staticmethod
    def _pull(head_sha=SHA, *, head_repository=REPOSITORY, state="open", merged=False):
        return {
            "number": 7, "state": state, "merged": merged,
            "head": {"sha": head_sha, "repo": {"full_name": head_repository}},
            "base": {"sha": "b" * 40, "ref": "main"},
        }

    def test_update_branch_polls_202_and_verifies_head_is_no_longer_behind(self):
        from unittest.mock import patch
        from gateway.api_executor import execute
        updated_sha = "c" * 40
        class Client:
            def __init__(self):
                self.pull_reads = 0
                self.compare_reads = 0
                self.writes = []
            def get(self, path):
                if path == "/repos/example-org/example-repo":
                    return {"id": 123, "full_name": REPOSITORY}
                if path.endswith("/pulls/7"):
                    self.pull_reads += 1
                    return PullRequestBranchUpdateExecutorTests._pull(
                        SHA if self.pull_reads == 1 else updated_sha
                    )
                if path.endswith("/git/ref/heads/main"):
                    # Deliberately differs from pull.base.sha ("b" * 40):
                    # the executor must resolve the live base branch tip.
                    return {"object": {"sha": "a" * 40}}
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    raise GitHubAPIError(404, "policy file not found")
                if "/compare/" in path:
                    self.compare_reads += 1
                    self.assert_live_base_path = path.startswith(
                        "/repos/example-org/example-repo/compare/" + "a" * 40 + "..."
                    )
                    return {"behind_by": 2 if self.compare_reads == 1 else 0}
                raise AssertionError(path)
            def request(self, method, path, payload=None, **kwargs):
                self.writes.append((method, path, payload, kwargs.get("retryable")))
                return ({"message": "Updating pull request branch."}, {})
        client = Client()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["head_sha"], updated_sha)
        self.assertTrue(client.assert_live_base_path)
        self.assertEqual(result["data"]["base_sha"], "a" * 40)
        self.assertEqual(client.writes, [("PUT", "/repos/example-org/example-repo/pulls/7/update-branch",
                                         {"expected_head_sha": SHA}, False)])

    def test_update_branch_preserves_sanitized_403_diagnostics_and_request_id(self):
        from unittest.mock import patch
        from gateway.api_executor import execute, GitHubAPIError
        class Client:
            def get(self, path):
                if path == "/repos/example-org/example-repo":
                    return {"id": 123, "full_name": REPOSITORY}
                if path.endswith("/pulls/7"):
                    return PullRequestBranchUpdateExecutorTests._pull()
                if path.endswith("/git/ref/heads/main"):
                    return {"object": {"sha": "a" * 40}}
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    raise GitHubAPIError(404, "policy file not found")
                if "/compare/" in path:
                    return {"behind_by": 1}
                raise AssertionError(path)
            def request(self, method, path, payload=None, **kwargs):
                raise GitHubAPIError(
                    403,
                    '{"message":"Resource not accessible by integration","documentation_url":"https://docs.github.com/rest"}',
                    {
                        "X-GitHub-Request-Id": "A1B2:3C4D:5E6F:7890",
                        "X-Accepted-GitHub-Permissions": "pull_requests=write, contents=write",
                    },
                    retry_safe=True,
                )
        with patch("gateway.api_executor.GitHubClient", return_value=Client()):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["http_status"], 403)
        self.assertEqual(result["data"]["github_message"], "Resource not accessible by integration")
        self.assertEqual(result["data"]["github_request_id"], "A1B2:3C4D:5E6F:7890")
        self.assertEqual(
            result["data"]["accepted_permissions"],
            "pull_requests=write, contents=write",
        )
        self.assertEqual(result["data"]["errors"][0]["code"], "FORBIDDEN")

    def test_update_branch_returns_partial_when_202_is_not_verified(self):
        from unittest.mock import patch
        from gateway.api_executor import execute
        class Client:
            def get(self, path):
                if path == "/repos/example-org/example-repo":
                    return {"id": 123, "full_name": REPOSITORY}
                if path.endswith("/pulls/7"):
                    return PullRequestBranchUpdateExecutorTests._pull()
                if path.endswith("/git/ref/heads/main"):
                    return {"object": {"sha": "a" * 40}}
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    raise GitHubAPIError(404, "policy file not found")
                if "/compare/" in path:
                    return {"behind_by": 1}
                raise AssertionError(path)
            def request(self, method, path, payload=None, **kwargs):
                self.retryable = kwargs.get("retryable")
                return ({"message": "Updating pull request branch."}, {})
        with patch("gateway.api_executor.GitHubClient", return_value=Client()), patch("gateway.api_executor.time.sleep"):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["data"]["verified"])

    def test_update_branch_rejects_fork_head_before_write(self):
        from unittest.mock import patch
        from gateway.api_executor import execute
        class Client:
            writes = 0
            def get(self, path):
                if path == "/repos/example-org/example-repo":
                    return {"id": 123, "full_name": REPOSITORY}
                return PullRequestBranchUpdateExecutorTests._pull(head_repository="fork-owner/example-repo")
            def request(self, *args, **kwargs):
                self.writes += 1
                raise AssertionError("must not write")
        client = Client()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "exact target repository"):
                execute(self._request(), "app-token")
        self.assertEqual(client.writes, 0)

    def test_update_branch_rejects_stale_head_without_write(self):
        from unittest.mock import patch
        from gateway.api_executor import execute
        class Client:
            writes = 0
            def get(self, path):
                if path == "/repos/example-org/example-repo":
                    return {"id": 123, "full_name": REPOSITORY}
                return PullRequestBranchUpdateExecutorTests._pull(head_sha="d" * 40)
            def request(self, *args, **kwargs):
                self.writes += 1
                raise AssertionError("must not write")
        client = Client()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "STALE_HEAD")
        self.assertEqual(client.writes, 0)

    def test_gh003_workflow_approval_permission_is_narrow_and_admin_scoped(self):
        read = parse_request(body("rest.request", {
            "method": "GET", "path": "/actions/permissions/workflow",
        }))
        self.assertEqual(read.permissions, {"administration": "read"})
        self.assertFalse(read.spec.high_risk)

        write = parse_request(body("rest.request", {
            "method": "PUT", "path": "/actions/permissions/workflow",
            "body": {"can_approve_pull_request_reviews": True},
        }))
        self.assertEqual(write.permissions, {"administration": "write"})
        self.assertTrue(write.spec.high_risk)

        invalid = [
            {"method": "PUT", "path": "/actions/permissions/workflow"},
            {"method": "PUT", "path": "/actions/permissions/workflow",
             "body": {"can_approve_pull_request_reviews": "true"}},
            {"method": "PUT", "path": "/actions/permissions/workflow",
             "body": {"can_approve_pull_request_reviews": True, "default_workflow_permissions": "write"}},
            {"method": "PATCH", "path": "/actions/permissions/workflow"},
            {"method": "GET", "path": "/actions/permissions/workflow/extra"},
        ]
        for params in invalid:
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.request", params))

    def test_generic_rest_immutable_release_policy_routes_are_exact_and_permission_scoped(self):
        read = parse_request(body("rest.request", {
            "method": "GET",
            "path": "/immutable-releases",
        }))
        self.assertEqual(read.permissions, {"administration": "read"})
        self.assertFalse(read.spec.high_risk)

        enable = parse_request(body("rest.request", {
            "method": "PUT",
            "path": "/immutable-releases",
        }))
        self.assertEqual(enable.permissions, {"administration": "write"})
        self.assertTrue(enable.spec.high_risk)

        invalid = [
            {"method": "POST", "path": "/immutable-releases"},
            {"method": "PUT", "path": "/immutable-releases", "body": {"enabled": True}},
            {"method": "GET", "path": "/immutable-releases/extra"},
            {"method": "DELETE", "path": "/immutable-releases"},
            {"method": "GET", "path": "/immutable-releases", "body": {}},
        ]
        for params in invalid:
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.request", params))


    def test_gh019_environment_create_update_are_registered_in_both_protocol_schemas(self):
        root = Path(__file__).resolve().parents[1]
        for schema_path in ("schemas/gateway-request-v1.schema.json", "schemas/gateway-protocol-v1.schema.json"):
            schema = json.loads((root / schema_path).read_text(encoding="utf-8"))
            for operation, extra_required in (
                ("rest.environments.create", set()),
                ("rest.environments.update", {"expected_updated_at", "expected_config_sha256", "expected_branch_policies"}),
            ):
                self.assertIn(operation, schema["properties"]["operation"]["enum"])
                contract = next(
                    item for item in schema["allOf"]
                    if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == operation
                )
                params = contract["then"]["properties"]["params"]
                self.assertFalse(params["additionalProperties"])
                required = set(params["required"])
                common = {"environment_name", "wait_timer", "prevent_self_review", "reviewers",
                          "deployment_branch_policy", "branch_policies", "can_admins_bypass"}
                self.assertTrue(common.issubset(required))
                self.assertEqual(required - common, extra_required)
                self.assertEqual(params["properties"]["deployment_branch_policy"]["oneOf"][0]["properties"]["protected_branches"]["const"], True)

class PagesEndpointTests(unittest.TestCase):
    def test_pages_site_creation_and_source_update_are_limited_to_github_actions(self):
        for method in ("POST", "PUT"):
            with self.subTest(method=method):
                parsed = parse_request(body("rest.request", {
                    "method": method,
                    "path": "/pages",
                    "body": {"build_type": "workflow"},
                }))
                self.assertEqual(parsed.permissions, {"pages": "write", "administration": "write"})
                self.assertTrue(parsed.spec.high_risk)
                self.assertEqual(PERMISSION_INPUTS["pages"], "pages")
                self.assertEqual(PERMISSION_INPUTS["actions_variables"], "actions-variables")

        custom_domain = parse_request(body("rest.request", {
            "method": "PUT", "path": "/pages",
            "body": {"build_type": "workflow", "cname": "agentnative.cv", "https_enforced": True},
        }))
        self.assertEqual(custom_domain.permissions, {"pages": "write", "administration": "write"})

        invalid = [
            {"method": "POST", "path": "/pages", "body": {"build_type": "workflow", "cname": "agentnative.cv"}},
            {"method": "PUT", "path": "/pages", "body": {"build_type": "workflow", "cname": "not a domain"}},
            {"method": "PUT", "path": "/pages", "body": {"build_type": "workflow", "https_enforced": "true"}},
            {"method": "POST", "path": "/pages", "body": {"build_type": "legacy"}},
            {"method": "POST", "path": "/pages", "body": {"build_type": "workflow", "source": {"branch": "main", "path": "/"}}},
            {"method": "PUT", "path": "/pages", "body": {"build_type": "legacy"}},
            {"method": "PUT", "path": "/pages", "body": {"build_type": "workflow", "source": {"branch": "main", "path": "/"}}},
            {"method": "GET", "path": "/pages"},
        ]
        for params in invalid:
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("rest.request", params))


class GatewaySelfPinTests(unittest.TestCase):
    def test_self_consumer_locator_and_lock_match_their_immutable_source_snapshot(self):
        root = Path(__file__).resolve().parents[1]
        config = json.loads((root / ".github/agent-gateway.json").read_text(encoding="utf-8"))
        lock = json.loads((root / ".github/agent-gateway-skill.json").read_text(encoding="utf-8"))
        source_ref = config["gateway_ref"]
        self.assertRegex(source_ref, r"^[0-9a-f]{40}$")
        self.assertEqual(lock["source"]["ref"], source_ref)
        self.assertEqual(lock["version"], config["gateway_skill_version"])
        self.assertRegex(lock["version"], r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
        target_lock = json.loads((root / "templates/target-agent-skill.json").read_text(encoding="utf-8"))
        self.assertEqual(target_lock["version"], (root / "VERSION").read_text(encoding="utf-8").strip())


class GitTagRefValidationTests(unittest.TestCase):
    def _create(self, tag):
        return parse_request(body("rest.tags.create", {
            "tag": tag, "target_sha": SHA, "message": "archive stale branch", "idempotency_key": "tag-create-20261214-99",
        }))

    def _delete(self, tag):
        return parse_request(body("rest.tags.delete", {
            "tag": tag, "expected_sha": SHA,
        }))

    def test_create_and_delete_accept_nested_archive_tag_refs(self):
        tag = "archive/branch-lifecycle/issue-781-stale-template-update-096f5ca04ec6"
        self.assertEqual(self._create(tag).params["tag"], tag)
        self.assertEqual(self._delete(tag).params["tag"], tag)

    def test_accepts_valid_git_tag_names(self):
        for tag in ("v1.2.3", "release_candidate", "archive/topic/name", "a/b-c.d_1", "a/LOCK"):
            with self.subTest(tag=tag):
                self._create(tag)

    def test_rejects_invalid_git_tag_refs(self):
        invalid = (
            "", "@", "/leading", "trailing/", "double//slash", "dot..dot",
            "a/../b", "a/./b", ".hidden", "a/.hidden", "trailing.",
            "a/trailing.", "a.lock", "a@{b", "a b", "a\\tb",
            "a\\nb", "a\\\\b", "a~b", "a^b", "a:b", "a?b", "a*b", "a[b",
        )
        for tag in invalid:
            with self.subTest(tag=tag), self.assertRaises(TaskError):
                self._create(tag)

    def test_rejects_non_string_and_oversized_tag_names(self):
        for tag in (None, 42, "a" * 256):
            with self.subTest(tag=tag), self.assertRaises(TaskError):
                self._create(tag)



class GH005PermissionDocumentationContractTests(unittest.TestCase):
    def test_gh005_missing_lifecycle_evidence_reports_exact_branch_and_sha(self):
        params = {
            "ref": "heads/fix/old",
            "expected_sha": SHA,
            "expected_default_branch_sha": SHA,
            "lifecycle_disposition": "DELETE",
            "lifecycle_evidence": "Reviewed obsolete branch; no active dependencies remain.",
            "confirm_no_linked_issue_work": True,
        }
        with self.assertRaises(TaskError) as raised:
            parse_request(body("rest.refs.delete", params))
        self.assertIn("fix/old", str(raised.exception))
        self.assertIn(SHA, str(raised.exception))
        self.assertIn("params.lifecycle_evidence", str(raised.exception))

    def test_gh005_permission_contract_matches_catalog_skill_and_operator_docs(self):
        params = {
            "ref": "heads/fix/old",
            "expected_sha": SHA,
            "expected_default_branch_sha": SHA,
            "lifecycle_disposition": "DELETE",
            "lifecycle_evidence": f"Reviewed fix/old at {SHA}; unique commits preserved and no active dependencies remain.",
            "confirm_no_linked_issue_work": True,
        }
        request = parse_request(body("rest.refs.delete", params))
        expected = {
            "contents": "write",
            "administration": "read",
            "pull_requests": "read",
            "issues": "read",
            "actions": "read",
        }
        self.assertEqual(required_permissions_for_request(request), expected)

        root = Path(__file__).resolve().parents[1]
        catalog = json.loads((root / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-005")
        self.assertEqual(
            capability["required_permissions"],
            ["contents:write", "administration:read", "pull_requests:read", "issues:read", "actions:read"],
        )
        skill = (root / "skills/github-agent-gateway/SKILL.md").read_text(encoding="utf-8")
        self.assertIn(
            "requires Contents:write, Administration:read, Pull requests:read, Issues:read, and Actions:read",
            skill,
        )
        permissions_doc = (root / "docs/reference/gateway/github-app-permissions.md").read_text(encoding="utf-8")
        self.assertIn(
            "GH-005 requires `contents:write`, `administration:read`, `pull_requests:read`, `issues:read`, and `actions:read`",
            permissions_doc,
        )
        self.assertIn(
            "| GH-005 Branch deletion | Contents: write; Administration: read; Pull requests: read; Issues: read; Actions: read |",
            permissions_doc,
        )
        product_doc = (root / "docs/product/capabilities.md").read_text(encoding="utf-8")
        self.assertIn("Requires Contents:write, Administration:read, Pull requests:read, Issues:read, and Actions:read", product_doc)
        template_doc = (root / "templates/agent-capabilities.md").read_text(encoding="utf-8")
        template_line = next(line for line in template_doc.splitlines() if line.startswith("- GH-005 guarded branch deletion:"))
        self.assertIn("requires Contents:write, Administration:read, Pull requests:read, Issues:read, and Actions:read", template_line)


class BootstrapExistingAdoptionPrContractTests(unittest.TestCase):
    def setUp(self):
        self.context = {
            "pull_request_number": 398,
            "tracking_issue_number": 397,
            "head_branch": "chore/issue-397-bootstrap-adoption-46101c07f463",
            "head_sha": "d" * 40,
        }
        self.base_sha = "b" * 40
        self.digest = "c" * 64

    def request(self, mode, *, include_context=True, key_context=None):
        params = {
            "contract_version": 1,
            "operation": mode,
            "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
        }
        if include_context:
            params["existing_pr"] = self.context
        if mode == "template_update_apply":
            params.update({
                "destination_base_sha": self.base_sha,
                "plan_digest": self.digest,
                "idempotency_key": template_update_idempotency_key(
                    REPOSITORY, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
                    self.base_sha, self.digest,
                    self.context if key_context is None and include_context else key_context,
                ),
            })
        return parse_request(body("bootstrap.adoption", params))

    def test_existing_pr_preview_is_read_only_and_binds_exact_identity(self):
        request = self.request("template_update_preview")
        expected = {"contents": "read", "issues": "read", "pull_requests": "read", "administration": "read"}
        self.assertEqual(request.permissions, expected)
        self.assertEqual(required_permissions_for_request(request), expected)
        self.assertEqual(request.params["existing_pr"], self.context)
        self.assertIn("existing_pr", request.spec.optional)
        self.assertFalse(request.spec.high_risk)

    def test_existing_pr_apply_uses_only_minimum_pr_update_permissions(self):
        request = self.request("template_update_apply")
        expected = {"contents": "write", "workflows": "write", "issues": "read", "pull_requests": "read", "administration": "read"}
        self.assertEqual(request.permissions, expected)
        self.assertEqual(required_permissions_for_request(request), expected)
        self.assertTrue(request.spec.high_risk)
        self.assertEqual(request.params["existing_pr"], self.context)

    def test_existing_pr_apply_key_is_bound_to_the_exact_pr_context(self):
        params = {
            "contract_version": 1,
            "operation": "template_update_apply",
            "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            "destination_base_sha": self.base_sha,
            "plan_digest": self.digest,
            "existing_pr": self.context,
            "idempotency_key": template_update_idempotency_key(
                REPOSITORY, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
                self.base_sha, self.digest, None,
            ),
        }
        with self.assertRaisesRegex(TaskError, "existing-PR payload"):
            parse_request(body("bootstrap.adoption", params))

    def test_existing_pr_rejects_unsafe_or_incomplete_context(self):
        for context in (
            {**self.context, "unexpected": True},
            {**self.context, "pull_request_number": 0},
            {**self.context, "head_branch": "../main"},
            {**self.context, "head_sha": "not-a-sha"},
        ):
            with self.subTest(context=context), self.assertRaises(TaskError):
                parse_request(body("bootstrap.adoption", {
                    "contract_version": 1,
                    "operation": "template_update_preview",
                    "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
                    "existing_pr": context,
                }))





class BootstrapTemplateUpdateContractTests(unittest.TestCase):
    def idempotency_key(self, base_sha, digest):
        return template_update_idempotency_key(
            REPOSITORY, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, base_sha, digest
        )

    def make_request(self, mode, **extra):
        params = {
            "contract_version": 1,
            "operation": mode,
            "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
        }
        params.update(extra)
        return parse_request(body("bootstrap.adoption", params))

    def test_template_update_preview_accepts_preview_only_source(self):
        preview_source = "7176bfa1abe557fa8dedac64aa273c56201ea761"
        self.assertIn(preview_source, BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS)
        request = parse_request(body("bootstrap.adoption", {
            "contract_version": 1,
            "operation": "template_update_preview",
            "source_commit": preview_source,
        }))
        self.assertEqual(request.params["source_commit"], preview_source)
        self.assertEqual(request.permissions, {"contents": "read"})
        self.assertFalse(request.spec.high_risk)

    def test_template_update_apply_rejects_preview_only_source(self):
        preview_source = "7176bfa1abe557fa8dedac64aa273c56201ea761"
        base_sha = "b" * 40
        plan_digest = "c" * 64
        with self.assertRaisesRegex(TaskError, "source revision for this mode"):
            parse_request(body("bootstrap.adoption", {
                "contract_version": 1,
                "operation": "template_update_apply",
                "source_commit": preview_source,
                "destination_base_sha": base_sha,
                "plan_digest": plan_digest,
                "idempotency_key": template_update_idempotency_key(
                    REPOSITORY, preview_source, base_sha, plan_digest
                ),
            }))

    def test_template_update_preview_is_read_only_and_pinned(self):
        request = self.make_request("template_update_preview")
        self.assertEqual(request.spec.capability_id, "GH-021")
        self.assertEqual(request.permissions, {"contents": "read"})
        self.assertEqual(required_permissions_for_request(request), {"contents": "read"})
        self.assertFalse(request.spec.high_risk)
        self.assertEqual(request.params["source_commit"], BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)

    def test_template_update_apply_has_minimum_write_permissions(self):
        request = self.make_request(
            "template_update_apply",
            destination_base_sha="b" * 40,
            plan_digest="c" * 64,
            idempotency_key=self.idempotency_key("b" * 40, "c" * 64),
        )
        expected = {"contents": "write", "workflows": "write", "issues": "write", "pull_requests": "write"}
        self.assertEqual(request.permissions, expected)
        self.assertEqual(required_permissions_for_request(request), expected)
        self.assertTrue(request.spec.high_risk)

    def test_template_update_apply_accepts_only_positive_retry_predecessor_number(self):
        request = self.make_request(
            "template_update_apply",
            destination_base_sha="b" * 40,
            plan_digest="c" * 64,
            idempotency_key=self.idempotency_key("b" * 40, "c" * 64),
            retry_of_issue_number=16395,
        )
        self.assertEqual(request.params["retry_of_issue_number"], 16395)
        self.assertIn("retry_of_issue_number", request.spec.optional)
        self.assertEqual(
            request.permissions,
            {"contents": "write", "workflows": "write", "issues": "write", "pull_requests": "write"},
        )
        for invalid in (0, -1, True, "16395"):
            with self.subTest(invalid=invalid), self.assertRaises(TaskError):
                self.make_request(
                    "template_update_apply",
                    destination_base_sha="b" * 40,
                    plan_digest="c" * 64,
                    idempotency_key=self.idempotency_key("b" * 40, "c" * 64),
                    retry_of_issue_number=invalid,
                )

    def test_template_update_apply_rejects_bad_key_and_unknown_fields(self):
        with self.assertRaises(TaskError):
            self.make_request(
                "template_update_apply",
                destination_base_sha="b" * 40,
                plan_digest="c" * 64,
                idempotency_key=self.idempotency_key("b" * 40, "d" * 64),
            )
        with self.assertRaises(TaskError):
            self.make_request(
                "template_update_apply",
                destination_base_sha="b" * 40,
                plan_digest="c" * 64,
                idempotency_key="not-a-valid-template-update-key",
            )
        with self.assertRaises(TaskError):
            self.make_request("template_update_preview", profile="standard-agent")

    def test_template_update_accepts_verified_bootstrap_child_path_fix(self):
        params = {
            "contract_version": 1,
            "operation": "template_update_preview",
            "source_commit": "e38363c597a69a708dc7bc90bfa69c313297e523",
            "existing_pr": {
                "pull_request_number": 398,
                "tracking_issue_number": 397,
                "head_branch": "chore/issue-397-bootstrap-adoption-46101c07f463",
                "head_sha": "d" * 40,
            },
        }
        request = parse_request(body("bootstrap.adoption", params))
        self.assertEqual(request.spec.capability_id, "GH-021")
        self.assertEqual(request.params["source_commit"], params["source_commit"])

    def test_template_update_accepts_rc5_manifest_migration_source(self):
        params = {
            "contract_version": 1,
            "operation": "template_update_preview",
            "source_commit": "bff8eb83638b51bce4c0461a912366bf074322fc",
            "existing_pr": {
                "pull_request_number": 398,
                "tracking_issue_number": 397,
                "head_branch": "chore/issue-397-bootstrap-adoption-46101c07f463",
                "head_sha": "d" * 40,
            },
        }
        request = parse_request(body("bootstrap.adoption", params))
        self.assertEqual(request.spec.capability_id, "GH-021")
        self.assertEqual(request.params["source_commit"], params["source_commit"])

    def test_template_update_accepts_exact_final_rc5_template_snapshot(self):
        params = {
            "contract_version": 1,
            "operation": "template_update_preview",
            "source_commit": "47134b8ad0ead59fcb87e240bb7b8686db746754",
            "existing_pr": {
                "pull_request_number": 398,
                "tracking_issue_number": 397,
                "head_branch": "chore/issue-397-bootstrap-adoption-46101c07f463",
                "head_sha": "d" * 40,
            },
        }
        request = parse_request(body("bootstrap.adoption", params))
        self.assertEqual(request.spec.capability_id, "GH-021")
        self.assertEqual(request.params["source_commit"], params["source_commit"])

    def test_template_update_rejects_unpinned_source_commit(self):
        params = {
            "contract_version": 1,
            "operation": "template_update_preview",
            "source_commit": "f" * 40,
        }
        with self.assertRaises(TaskError):
            parse_request(body("bootstrap.adoption", params))



class WorkflowDispatchInputAndIdempotencyContractTests(unittest.TestCase):
    def test_typed_workflow_inputs_preserve_boolean_and_number_values(self):
        parsed = parse_request(body("workflow.dispatch", {"workflow": "ci.yml", "ref": "main",
            "inputs": {"enabled": True, "retries": 3, "threshold": 0.75, "profile": "stress"},
            "request_id_input": "gateway_request_id"}))
        self.assertIs(parsed.params["inputs"]["enabled"], True)
        self.assertEqual(parsed.params["inputs"]["retries"], 3)
        self.assertEqual(parsed.params["inputs"]["threshold"], 0.75)
        self.assertEqual(parsed.params["inputs"]["profile"], "stress")

    def test_complex_or_null_workflow_input_reports_exact_nested_field(self):
        for value in (None, [], {"nested": "value"}):
            with self.subTest(value=value), self.assertRaises(TaskError) as raised:
                parse_request(body("workflow.dispatch", {"workflow": "ci.yml", "ref": "main",
                    "inputs": {"invalid": value}, "request_id_input": "gateway_request_id"}))
            self.assertEqual(raised.exception.field, "params.inputs.invalid")
            self.assertEqual(raised.exception.code, "INVALID_FIELD_VALUE")

    def test_workflow_inputs_respect_github_payload_limits(self):
        base = {"workflow": "ci.yml", "ref": "main", "request_id_input": "gateway_request_id"}
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", {**base, "inputs": {f"input_{i}": "x" for i in range(26)}}))
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", {**base, "inputs": {"payload": "x" * 65_536}}))

    def _openstrategist_context(self, request_id="openstrategist-preflight-20261217-02"):
        return {
            "proposal_id": "decision-proposal:sha256:" + "a" * 64,
            "project_id": "project-openstrategist-demo",
            "workflow": ".github/workflows/openstrategist-evidence-processing.yml",
            "ref": "main",
            "workflow_inputs": {
                "process_repository_corpus": "true",
                "persist_ledger": "false",
                "persist_decision_proposals": "false",
                "verification_nonce": "falsification-20261217-02",
            },
            "gateway_request_id": request_id,
            "request_id": request_id,
            "idempotency_key": request_id,
            "source_sha": "a" * 40,
            "base_sha": "b" * 40,
            "changed_paths": [".github/workflows/execution-controller.yml"],
            "input_evidence_ids": ["github:sha256:" + "c" * 64],
            "hypothesis_ids": ["sbd-hypothesis:sha256:" + "d" * 64],
            "measurement_contracts": [{"metric": "x" * 1400}],
        }

    def test_openstrategist_preflight_accepts_bounded_large_read_only_context(self):
        request_id = "openstrategist-preflight-20261217-02"
        context = json.dumps(self._openstrategist_context(request_id))
        self.assertGreater(len(context), 1024)
        parsed = parse_request(body("workflow.dispatch", {
            "workflow": ".github/workflows/execution-controller.yml",
            "ref": "main", "inputs": {"execution_context_json": context},
            "request_id_input": "gateway_request_id",
            "source_issue_number_input": "gateway_source_issue_number",
            "actor_id_input": "gateway_requester_id",
            "actor_login_input": "gateway_requester_login",
            "idempotency_key": request_id,
        }, repository="mojtaba-arvin/openstrategist", request_id=request_id))
        self.assertEqual(parsed.params["inputs"]["execution_context_json"], context)

    def test_openstrategist_preflight_accepts_bounded_read_only_collector_context(self):
        request_id = "openstrategist-collector-preflight-20261219-01"
        context = self._openstrategist_context(request_id)
        context["workflow"] = ".github/workflows/collect-github-evidence.yml"
        context["workflow_inputs"] = {
            "mapping_path": "data/projects/collector-map.json",
            "max_pages_per_endpoint": "1",
        }
        raw = json.dumps(context)
        parsed = parse_request(body("workflow.dispatch", {
            "workflow": ".github/workflows/execution-controller.yml",
            "ref": "main", "inputs": {"execution_context_json": raw},
            "request_id_input": "gateway_request_id",
            "source_issue_number_input": "gateway_source_issue_number",
            "actor_id_input": "gateway_requester_id",
            "actor_login_input": "gateway_requester_login",
            "idempotency_key": request_id,
        }, repository="mojtaba-arvin/openstrategist", request_id=request_id))
        self.assertEqual(parsed.params["inputs"]["execution_context_json"], raw)

    def test_openstrategist_preflight_rejects_unbounded_or_unsafe_collector_inputs(self):
        request_id = "openstrategist-collector-preflight-20261219-02"
        invalid_inputs = [
            {"mapping_path": "data/projects/other.json", "max_pages_per_endpoint": "1"},
            {"mapping_path": "data/projects/collector-map.json", "max_pages_per_endpoint": "0"},
            {"mapping_path": "data/projects/collector-map.json", "max_pages_per_endpoint": "11"},
            {"mapping_path": "data/projects/collector-map.json", "max_pages_per_endpoint": "1", "extra": "true"},
            {"mapping_path": "data/projects/collector-map.json", "max_pages_per_endpoint": 1},
        ]
        for workflow_inputs in invalid_inputs:
            with self.subTest(workflow_inputs=workflow_inputs):
                context = self._openstrategist_context(request_id)
                context["workflow"] = ".github/workflows/collect-github-evidence.yml"
                context["workflow_inputs"] = workflow_inputs
                params = {
                    "workflow": ".github/workflows/execution-controller.yml", "ref": "main",
                    "inputs": {"execution_context_json": json.dumps(context)},
                    "request_id_input": "gateway_request_id",
                    "source_issue_number_input": "gateway_source_issue_number",
                    "actor_id_input": "gateway_requester_id",
                    "actor_login_input": "gateway_requester_login",
                    "idempotency_key": request_id,
                }
                with self.assertRaises(TaskError):
                    parse_request(body("workflow.dispatch", params, repository="mojtaba-arvin/openstrategist", request_id=request_id))

    def test_openstrategist_preflight_rejects_persistence_and_mismatched_request(self):
        request_id = "openstrategist-preflight-20261217-02"
        context = self._openstrategist_context(request_id)
        context["workflow_inputs"]["persist_ledger"] = "true"
        params = {
            "workflow": ".github/workflows/execution-controller.yml", "ref": "main",
            "inputs": {"execution_context_json": json.dumps(context)},
            "request_id_input": "gateway_request_id",
            "source_issue_number_input": "gateway_source_issue_number",
            "actor_id_input": "gateway_requester_id",
            "actor_login_input": "gateway_requester_login",
            "idempotency_key": request_id,
        }
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", params, repository="mojtaba-arvin/openstrategist", request_id=request_id))
        context = self._openstrategist_context(request_id)
        context["gateway_request_id"] = "different-request-123456"
        params["inputs"]["execution_context_json"] = json.dumps(context)
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", params, repository="mojtaba-arvin/openstrategist", request_id=request_id))

    def test_large_context_is_not_allowed_for_other_repositories_or_workflows(self):
        request_id = "openstrategist-preflight-20261217-02"
        context = json.dumps(self._openstrategist_context(request_id))
        params = {
            "workflow": ".github/workflows/execution-controller.yml", "ref": "main",
            "inputs": {"execution_context_json": context}, "request_id_input": "gateway_request_id",
        }
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", params, repository="example-org/example-repo", request_id=request_id))
        params["workflow"] = "other-workflow.yml"
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", params, repository="mojtaba-arvin/openstrategist", request_id=request_id))

    def test_dispatch_idempotency_key_is_optional_and_validated(self):
        base = {"workflow": "ci.yml", "ref": "main", "inputs": {}, "request_id_input": "gateway_request_id"}
        self.assertEqual(parse_request(body("workflow.dispatch", base)).params["workflow"], "ci.yml")
        with_key = {**base, "idempotency_key": "openstrategist-replay-20261213-01"}
        self.assertEqual(parse_request(body("workflow.dispatch", with_key)).params["idempotency_key"], "openstrategist-replay-20261213-01")
        with self.assertRaises(TaskError):
            parse_request(body("workflow.dispatch", {**base, "idempotency_key": "bad key"}))


class GH005DiscardDocumentationContractTests(unittest.TestCase):
    def test_explicit_discard_is_documented_in_product_summary_and_canonical_skill(self):
        root = Path(__file__).resolve().parents[1]
        guide = (root / "docs/operator/user-guide.md").read_text(encoding="utf-8")
        self.assertIn("confirm_no_linked_issue_work: true", guide)
        self.assertIn("lifecycle_evidence", guide)
        product = (root / "docs/product/capabilities.md").read_text(encoding="utf-8")
        skill = (root / "skills/github-agent-gateway/SKILL.md").read_text(encoding="utf-8")
        for document in (product, skill):
            self.assertIn("lifecycle_disposition=DISCARD", document)
            self.assertIn("confirm_unique_content_discard=true", document)
            self.assertIn("discarded paths", document.lower())
        self.assertIn("independent consumer acceptance remains pending", product)


class GH005StandingLifecycleAuthorizationDocumentationTests(unittest.TestCase):
    def test_standing_authorization_avoids_repeated_branch_prompts_without_weakening_guards(self):
        root = Path(__file__).resolve().parents[1]
        skill = (root / "skills/github-agent-gateway/SKILL.md").read_text(encoding="utf-8")
        catalog = json.loads((root / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-005")
        self.assertIn("Do not ask for per-branch approval", skill)
        self.assertIn("non_atomic_sha_preflight_acknowledged: true", skill)
        self.assertIn("gateway-authorization:v1", skill)
        self.assertIn("not prompts for repeated user approval", capability["safety_constraints"])
        self.assertIn("exact per-ref SHA", capability["implementation_notes"])
        self.assertIn("expected_default_branch_sha", OPERATIONS["rest.refs.delete"].required)
        self.assertNotIn("confirm_no_linked_issue_work", OPERATIONS["rest.refs.delete"].required)


if __name__ == "__main__":
    unittest.main()


class RepositoryAdministrationAuditContractTests(unittest.TestCase):
    def make_request(self, **overrides):
        params = {
            "contract_version": 1,
            "operation": "repository_admin_audit",
            "merged_pr_number": 42,
            "merge_sha": "a" * 40,
        }
        params.update(overrides)
        return parse_request(body("bootstrap.adoption", params))

    def test_audit_is_read_only_and_requires_exact_merge_binding(self):
        request = self.make_request()
        audit_permissions = {"contents": "write", "pull_requests": "read", "administration": "read"}
        self.assertEqual(request.spec.capability_id, "GH-021")
        self.assertFalse(request.spec.high_risk)
        self.assertEqual(request.permissions, audit_permissions)
        self.assertEqual(required_permissions_for_request(request), audit_permissions)

    def test_audit_rejects_missing_extra_and_malformed_fields(self):
        base = {
            "contract_version": 1,
            "operation": "repository_admin_audit",
            "merged_pr_number": 42,
            "merge_sha": "a" * 40,
        }
        for params in (
            {key: value for key, value in base.items() if key != "merge_sha"},
            {**base, "source_commit": "b" * 40},
            {**base, "merged_pr_number": 0},
            {**base, "merge_sha": "not-a-sha"},
            {**base, "contract_version": True},
        ):
            with self.subTest(params=params), self.assertRaises(TaskError):
                parse_request(body("bootstrap.adoption", params))


class ReleaseWorkflowPermissionTests(unittest.TestCase):
    def test_workflow_backed_release_requires_only_actions_and_contents_write(self):
        request = parse_request(body("rest.releases.publish_from_workflow", {
            "tag_name": "app-debug-v0.1.0-beta.3-code.5",
            "target_sha": SHA,
            "version_file": "app-debug/VERSION",
            "version_code_file": "app-debug/VERSION_CODE",
            "changelog_file": "app-debug/CHANGELOG.md",
            "tag_prefix": "app-debug-v",
            "tag_suffix": "-code.5",
            "tag_message": "release standalone debug test build",
            "body": "## [0.1.0-beta.3] - 2026-12-21",
            "workflow_path": ".github/workflows/standalone-debug-release.yml",
            "artifact_name": "standalone-debug-candidate-app-debug-v0.1.0-beta.3-code.5",
        }))
        self.assertEqual(
            required_permissions_for_request(request),
            {"actions": "write", "contents": "write"},
        )

class ReleaseWorkflowDocumentationConsistencyTests(unittest.TestCase):
    def test_gh008_skill_and_capability_catalog_match_the_executable_permission_contract(self):
        root = Path(__file__).resolve().parents[1]
        skill = (root / "skills/github-agent-gateway/SKILL.md").read_text(encoding="utf-8")
        section = skill.split("### GH-008 — one-command tag-to-Release publication", 1)[1].split("\n### GH-", 1)[0]
        self.assertIn("Actions:write and Contents:write", section)
        self.assertIn("Administration:write is not required", section)
        self.assertIn("version_file", section)
        self.assertIn("changelog_file", section)
        self.assertIn("tag_prefix=sdk-v", section)

        bundle_section = skill.split("### GH-008 — one-request target Release bundle publication", 1)[1].split("\n### Python/PyPI", 1)[0]
        self.assertIn("Actions:read and Contents:write", bundle_section)
        self.assertIn("Administration:write is not required", bundle_section)
        self.assertIn("version_file", bundle_section)
        self.assertIn("changelog_file", bundle_section)
        self.assertIn("tag_prefix=sdk-v", bundle_section)

        catalog = json.loads((root / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-008")
        self.assertEqual(set(capability["required_permissions"]), {"actions:write", "contents:write"})
        self.assertIn("Administration:write is not required", capability["implementation_notes"])

        product_catalog = (root / "docs/product/capabilities.md").read_text(encoding="utf-8")
        gh008_row = next(line for line in product_catalog.splitlines() if line.startswith("| GH-008 |"))
        self.assertIn("Actions:write + Contents:write", gh008_row)
        self.assertIn("Administration:write", gh008_row)



    def test_personal_ghcr_visibility_mutation_remains_unsupported_without_app_endpoint(self):
        root = Path(__file__).resolve().parents[1]
        capabilities = (root / "docs/product/capabilities.md").read_text(encoding="utf-8")
        self.assertNotIn("rest.packages.container.visibility.update", OPERATIONS)
        self.assertIn("Unsupported boundary: personal-account GHCR package visibility", capabilities)
        self.assertIn("classic personal access token", capabilities)
        self.assertIn("does not include a package-visibility update endpoint", capabilities)
        self.assertIn("public visibility is irreversible", capabilities.lower())


class ActionsExecutionPolicyContractTests(unittest.TestCase):
    def policy(self):
        return {
            "name": "Allow repository policy checks",
            "enforcement": "active",
            "conditions": {"workflow_path": {
                "include": [".github/workflows/policy.yml"],
                "exclude": [],
            }},
            "rules": [
                {"type": "restrict_action_events", "parameters": {"allowed_events": ["pull_request"]}},
                {"type": "restrict_actions_actors", "parameters": {"allowed_actors": [{"id": 41898282, "type": "Bot"}]}},
            ],
        }

    def test_actions_policy_list_and_get_are_repository_admin_reads(self):
        listed = parse_request(body("rest.request", {"method": "GET", "path": "/actions/policies"}))
        fetched = parse_request(body("rest.request", {"method": "GET", "path": "/actions/policies/123"}))
        self.assertEqual(listed.spec.permissions, {"administration": "write"})
        self.assertTrue(listed.spec.collection)
        self.assertEqual(fetched.spec.permissions, {"administration": "write"})

    def test_actions_policy_create_is_exact_workflow_scoped_and_admin_write(self):
        parsed = parse_request(body("rest.request", {
            "method": "POST", "path": "/actions/policies", "body": self.policy(),
        }))
        self.assertEqual(parsed.spec.permissions, {"administration": "write"})

    def test_actions_policy_update_requires_expected_state_digest(self):
        parsed = parse_request(body("rest.request", {
            "method": "PUT", "path": "/actions/policies/123",
            "body": self.policy(), "expected_policy_sha256": "a" * 64,
        }))
        self.assertEqual(parsed.spec.permissions, {"administration": "write"})
        with self.assertRaises(TaskError):
            parse_request(body("rest.request", {
                "method": "PUT", "path": "/actions/policies/123", "body": self.policy(),
            }))

    def test_actions_policy_update_accepts_empty_conditions_to_preserve_existing_scope(self):
        candidate = self.policy()
        candidate["conditions"] = {}
        parsed = parse_request(body("rest.request", {
            "method": "PUT", "path": "/actions/policies/123",
            "body": candidate, "expected_policy_sha256": "a" * 64,
        }))
        self.assertEqual(parsed.spec.permissions, {"administration": "write"})

        with self.assertRaises(TaskError):
            parse_request(body("rest.request", {
                "method": "POST", "path": "/actions/policies", "body": candidate,
            }))
        with self.assertRaises(TaskError):
            parse_request(body("rest.request", {
                "method": "PUT", "path": "/actions/policies/123", "body": candidate,
            }))

        explicit_wildcard = self.policy()
        explicit_wildcard["conditions"] = {"workflow_path": {"include": ["~ALL"], "exclude": []}}
        with self.assertRaises(TaskError):
            parse_request(body("rest.request", {
                "method": "PUT", "path": "/actions/policies/123",
                "body": explicit_wildcard, "expected_policy_sha256": "a" * 64,
            }))

    def test_actions_policy_rejects_broad_or_unsafe_scope(self):
        for mutate in (
            lambda p: p["conditions"]["workflow_path"].update(include=[".github/workflows/**"]),
            lambda p: p.update(enforcement="evaluate"),
            lambda p: p.update(conditions={"workflow_path": {"include": ["~ALL"], "exclude": []}}),
            lambda p: p.update(rules=[{"type": "restrict_action_events", "parameters": {"allowed_events": ["made_up"]}}]),
            lambda p: p.update(rules=[{"type": "restrict_actions_actors", "parameters": {"allowed_actors": [{"id": 0, "type": "Bot"}]}}]),
        ):
            candidate = self.policy()
            mutate(candidate)
            with self.subTest(candidate=candidate), self.assertRaises(TaskError):
                parse_request(body("rest.request", {"method": "POST", "path": "/actions/policies", "body": candidate}))

    def test_expected_policy_digest_is_rejected_outside_policy_update(self):
        with self.assertRaises(TaskError):
            parse_request(body("rest.request", {
                "method": "GET", "path": "/actions/policies", "expected_policy_sha256": "a" * 64,
            }))
