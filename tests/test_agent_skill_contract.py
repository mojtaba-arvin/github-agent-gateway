from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/github-agent-gateway/SKILL.md"
MANIFEST = ROOT / "templates/target-installation-manifest.json"
TASK_TYPES = ["inspect", "test", "build"]


class GatewaySkillContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skill = SKILL.read_text(encoding="utf-8")
        cls.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_skill_is_canonical_and_covers_full_lifecycle(self):
        self.assertTrue(self.skill.startswith("---\nname: github-agent-gateway\n"))
        for mode in ("INSTALL", "UPGRADE", "AUDIT/REPAIR", "CAPABILITY OPT-IN"):
            with self.subTest(mode=mode):
                self.assertIn(mode, self.skill)
        self.assertIn("Canonical source: `skills/github-agent-gateway/SKILL.md`", self.skill)
        self.assertIn("Phase 1 — Discover target", self.skill)
        self.assertIn("Phase 5 — Acceptance", self.skill)

    def test_gh021_template_update_pins_are_consistent_across_routing_surfaces(self):
        dev34 = "8d41897a096cb8377b26150914ca40a962114134"
        dev35 = "658b9304e98a5d6eb389ce047340d452b75ae507"
        routing = (ROOT / ".github/agent-capabilities.md").read_text(encoding="utf-8")
        catalog = (ROOT / "docs/product/capabilities.md").read_text(encoding="utf-8")
        reference = json.loads((ROOT / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        self.assertIn("dev35", self.skill)
        self.assertIn(dev35, self.skill)
        self.assertIn("dev34", self.skill)
        self.assertIn(dev34, self.skill)
        for surface in (routing, catalog):
            self.assertIn(dev35, surface)
            self.assertIn(dev34, surface)
        gh021 = next(item for item in reference["capabilities"] if item.get("id") == "GH-021")
        request_schema = gh021["request_schema"]
        source_values = []
        def walk(value):
            if isinstance(value, dict):
                if "source_commit" in value and isinstance(value["source_commit"], dict):
                    source_values.extend(value["source_commit"].get("enum", []))
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)
        walk(request_schema)
        self.assertIn(dev34, source_values)
        self.assertIn(dev35, source_values)

    def test_privileged_operations_require_gateway_preflight_and_explicit_intent(self):
        self.assertIn("If the user explicitly requests Gateway", self.skill)
        self.assertIn("inspect the live Gateway capability catalog", self.skill)
        self.assertIn("Do not silently substitute a direct connector call", self.skill)
        self.assertIn("Never route privileged mutations through task-v1", self.skill)
        self.assertIn("A missing direct Connector action is not a stop condition", self.skill)
        self.assertIn("gateway_repository", self.skill)
        self.assertIn("concise, mandatory pointer", self.skill)
        self.assertIn("full routing block remains in `.github/agent-capabilities.md`", self.skill)

    def test_public_gateway_fails_closed_for_private_or_unknown_targets(self):
        self.assertIn("public Gateway Issue Inbox is **not eligible for private target repositories**", self.skill)
        self.assertIn("PRIVATE_GATEWAY_REQUIRED", self.skill)
        self.assertIn("Never send private/internal/unknown target identifiers", self.skill)
        self.assertIn("privacy scrub after submission is not an acceptable protection boundary", self.skill)

    def test_credential_custody_is_central_and_issue_inbox_has_no_fake_environment_gate(self):
        self.assertIn("GATEWAY_APP_PRIVATE_KEY", self.skill)
        self.assertIn("only in the operator's Gateway repository", self.skill)
        self.assertIn("Never forward the key, JWT, or installation token", self.skill)
        self.assertIn("does not require an Environment approval gate", self.skill)
        self.assertNotIn("configured in `commands`", self.skill)
        self.assertNotIn("commands repository", self.skill)

    def test_task_v1_is_exactly_read_only_and_non_privileged(self):
        self.assertIn("exactly `inspect`, `test`, and `build`", self.skill)
        self.assertIn("exactly `contents: read`", self.skill)
        self.assertIn("no secrets, PATs, App private keys, installation tokens", self.skill)
        self.assertIn("Never install target-local privileged repository-operation workflows", self.skill)

    def test_gh012_template_flag_is_currently_supported(self):
        self.assertIn("boolean `is_template`", self.skill)
        self.assertIn("template flag is live E2E verified", self.skill)
        self.assertNotIn("after the GH-012 template-flag extension is merged", self.skill)

    def test_gateway_instance_template_matches_schema_and_fails_closed(self):
        template = json.loads((ROOT / "templates/target-agent-gateway.json").read_text(encoding="utf-8"))
        schema = json.loads((ROOT / "schemas/gateway-instance-config-v1.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(set(template), set(schema["required"]))
        self.assertEqual(template["schema_version"], 1)
        for field in schema["required"]:
            if field in {"schema_version", "gateway_ref"}:
                continue
            self.assertIsNone(template[field], field)
        self.assertEqual(template["gateway_ref"], "REPLACE_WITH_REVIEWED_40_CHARACTER_GATEWAY_COMMIT_SHA")
        lock = json.loads((ROOT / "templates/target-agent-skill.json").read_text(encoding="utf-8"))
        self.assertEqual(lock["version"], (ROOT / "VERSION").read_text(encoding="utf-8").strip())

    def test_target_capabilities_template_advertises_gh022_without_credentials(self):
        template = (ROOT / "templates/agent-capabilities.md").read_text(encoding="utf-8")
        self.assertIn("GH-022", template)
        self.assertIn("gateway.instance.qualify", template)
        self.assertIn("GATEWAY_INSTANCE_QUALIFIED", template)
        self.assertIn("GET /installation/repositories", template)
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY", template)
        self.assertNotIn("installation-token:", template)

    def test_installation_manifest_has_complete_canonical_bundle(self):
        self.assertEqual(self.manifest["document_type"], "gateway_target_installation_bundle")
        expected = {
            ".github/agent-policy.json",
            ".github/workflows/agent-task.yml",
            ".github/agent-capabilities.md",
            ".github/agent-tasks/inspect.sh",
            ".github/agent-tasks/test.sh",
            ".github/agent-tasks/build.sh",
            ".github/agent-gateway.json",
            ".github/agent-gateway-skill.json",
        }
        entries = self.manifest["files"]
        self.assertEqual({entry["destination"] for entry in entries}, expected)
        for entry in entries:
            with self.subTest(source=entry["source"]):
                self.assertTrue((ROOT / entry["source"]).is_file())
        self.assertEqual(self.manifest["invariants"]["task_types"], TASK_TYPES)
        self.assertEqual(self.manifest["invariants"]["permissions"], ["contents:read"])
        self.assertIs(self.manifest["invariants"]["secrets"], False)
        self.assertIs(self.manifest["invariants"]["privileged_workflows"], False)
        release = self.manifest["optional_capabilities"]
        self.assertEqual(len(release), 1)
        self.assertEqual(release[0]["name"], "python-pypi-release")
        self.assertIs(release[0]["opt_in"], True)
        standard_destinations = {entry["destination"] for entry in entries}
        self.assertTrue(standard_destinations.isdisjoint({item["destination"] for item in release[0]["files"]}))

    def test_bootstrap_child_bundle_excludes_bootstrap_owned_paths(self):
        child = self.manifest["bootstrap_child_files"]
        destinations = {entry["destination"] for entry in child}
        self.assertEqual(destinations, {
            ".github/agent-gateway.json",
            ".github/agent-gateway-skill.json",
            ".github/agent-capabilities.md",
        })
        self.assertTrue(all((ROOT / entry["source"]).is_file() for entry in child))
        self.assertTrue(destinations.isdisjoint({
            ".github/agent-policy.json",
            ".github/workflows/agent-task.yml",
            ".github/agent-tasks/inspect.sh",
            ".github/agent-tasks/test.sh",
            ".github/agent-tasks/build.sh",
        }))
        invariants = self.manifest["bootstrap_child_invariants"]
        for action in ("creates_issue", "creates_branch", "creates_commit", "creates_pull_request", "starts_workflow", "merges"):
            self.assertIs(invariants[action], False)
        self.assertIn("BOOTSTRAP_CHILD", self.skill)
        self.assertIn("Do not return `.github/agent-policy.json`", self.skill)

    def test_policy_example_and_target_policy_template_are_identical_and_fail_closed(self):
        example = (ROOT / ".github/agent-policy.example.json").read_text(encoding="utf-8")
        template = (ROOT / "templates/target-agent-policy.json").read_text(encoding="utf-8")
        self.assertEqual(template, example)
        policy = json.loads(template)
        self.assertEqual(policy["trusted_actor_ids"], [])
        self.assertEqual(policy["enabled_task_types"], TASK_TYPES)
        self.assertNotIn("gateway_ref", policy)

    def test_workflow_template_matches_canonical_and_has_read_only_permissions(self):
        canonical = (ROOT / ".github/workflows/agent-task.yml").read_text(encoding="utf-8")
        template = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        self.assertEqual(template, canonical)
        self.assertNotIn("contents: write", canonical)
        self.assertIn("permissions:\n  contents: read", canonical)
        self.assertIn('git -C policy merge-base --is-ancestor "$task_ref" HEAD', canonical)
        self.assertIn("persist-credentials: false", canonical)
        self.assertNotIn("secrets.", canonical)

    def test_optional_release_templates_remain_separate_and_require_independent_approval(self):
        release = (ROOT / "templates/python-pypi-release.yml").read_text(encoding="utf-8")
        qualification = (ROOT / "templates/python-pypi-release-qualification.yml").read_text(encoding="utf-8")
        self.assertIn("agent-release:v1", release)
        self.assertIn("release-approval", release)
        self.assertIn('target/.github/agent-gateway.json', release)
        self.assertIn('gateway_config.get("gateway_ref")', release)
        self.assertIn("prevent_self_review", release)
        self.assertIn("RELEASE_APP_PRIVATE_KEY", release)
        self.assertIn("PR gate", qualification)
        self.assertIn("source_sha", qualification)
        self.assertIn("Full release qualification passed", qualification)


    def test_gh019_environment_lifecycle_contract_is_documented_consistently(self):
        skill = self.skill
        consumer = (ROOT / "templates/agent-capabilities.md").read_text(encoding="utf-8")
        api_docs = (ROOT / "docs/product/gateway-api-execution.md").read_text(encoding="utf-8")
        operator_guide = (ROOT / "docs/operator/user-guide.md").read_text(encoding="utf-8")
        registry = (ROOT / "gateway/api_contract.py").read_text(encoding="utf-8")

        for content in (skill, consumer, api_docs, operator_guide):
            with self.subTest(surface=content[:80]):
                self.assertIn("GH-019", content)
                self.assertIn("rest.environments.list", content)
                self.assertIn("rest.environments.get", content)
                self.assertIn("rest.environments.delete", content)

        for operation in ("rest.environments.list", "rest.environments.get", "rest.environments.delete"):
            self.assertIn(operation, registry)
        for phrase in (
            "Actions: read",
            "Administration: write",
            "Deployments: read",
            "Contents: read",
            "updated_at",
            "config_sha256",
            "confirm_delete_protection_rules",
            "confirm_delete_environment_secrets",
            ".github/workflows/",
            "templates/",
            "404",
        ):
            with self.subTest(safety_contract=phrase):
                self.assertIn(phrase, skill)
                self.assertIn(phrase, consumer)

        self.assertIn("Environment secrets/variables", consumer)
        self.assertIn("does not expose Environment create/update", api_docs)
        self.assertIn("Secret plaintext is never read or returned", api_docs)

    def test_projects_v2_scope_and_maintainer_provisioner_are_distinct(self):
        self.assertIn("GH-018 — Organization-owned Projects v2", self.skill)
        self.assertIn("Maintainer-only Personal Projects v2 provisioner", self.skill)
        self.assertIn("personal user-owned Project", self.skill)
        self.assertIn("Organization Projects permission", self.skill)
        self.assertIn("classic PAT with **only** the `project` scope", self.skill)
        self.assertIn("GATEWAY_PROJECTS_TOKEN", self.skill)
        self.assertIn("single protected Apply step", self.skill)
        self.assertIn("Never claim operational until the real Project URL", self.skill)
        self.assertIn("Gateway Issue #109", self.skill)
        self.assertIn("gateway-project-v2-remote:v1", self.skill)

    def test_gateway_request_protocol_is_the_only_privileged_api_transport(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("gateway-request:v1", self.skill)
        self.assertIn("gateway-request:v1", readme)
        self.assertNotIn("agent-admin:v1", readme)
        self.assertIn("private instruction library is an agent instruction source only", self.skill)

    def test_capability_template_fails_closed_for_release_and_metadata(self):
        content = (ROOT / "templates/agent-capabilities.md").read_text(encoding="utf-8")
        self.assertIn("RELEASE_NOT_IMPLEMENTED", content)
        self.assertIn("rest.repository.metadata.get/update", content)
        self.assertIn("expected SHA", content)
        self.assertIn("independent `release-approval` Environment", content)

    def test_projects_v2_guide_is_discoverable(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("[Projects v2 guide](docs/maintainers/projects-v2.md)", readme)

    def test_generic_task_scripts_have_valid_bash_syntax(self):
        for task_type in TASK_TYPES:
            path = ROOT / f"templates/agent-tasks/{task_type}.sh"
            result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            content = path.read_text(encoding="utf-8")
            self.assertIn("set -Eeuo pipefail", content)

    def test_capability_template_matches_privileged_routing_and_current_catalog(self):
        content = (ROOT / "templates/agent-capabilities.md").read_text(encoding="utf-8")
        self.assertIn("Privileged repository administration", content)
        self.assertIn("Never send private, internal, or unknown target identifiers", content)
        self.assertIn("rest.repository.metadata.get/update", content)
        self.assertIn("contents: read", content)
        self.assertIn("No App private key, JWT, installation token, PAT", content)

    def test_agent_docs_link_to_canonical_skill_and_legacy_guide_redirects(self):
        agent_guide = (ROOT / "docs/agent/agent-guide.md").read_text(encoding="utf-8")
        legacy = (ROOT / "docs/legacy/task-runner/target-repository-setup.md").read_text(encoding="utf-8")
        self.assertIn("skills/github-agent-gateway/SKILL.md", agent_guide)
        self.assertIn("GitHub Agent Gateway lifecycle skill", legacy)
        self.assertIn("superseded", legacy.lower())

    def test_consumer_skill_lock_is_versioned_and_shares_the_policy_pin(self):
        lock = json.loads((ROOT / "templates/target-agent-skill.json").read_text(encoding="utf-8"))
        policy = json.loads((ROOT / "templates/target-agent-policy.json").read_text(encoding="utf-8"))
        gateway_config = json.loads((ROOT / "templates/target-agent-gateway.json").read_text(encoding="utf-8"))
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(lock["document_type"], "gateway_agent_skill_lock")
        self.assertEqual(lock["skill"], "github-agent-gateway")
        self.assertEqual(lock["source"]["repository_config"], ".github/agent-gateway.json")
        self.assertEqual(lock["source"]["repository_field"], "gateway_repository")
        self.assertEqual(lock["source"]["ref_field"], "gateway_ref")
        self.assertEqual(lock["source"]["path"], "skills/github-agent-gateway/SKILL.md")
        self.assertEqual(lock["source"]["version_file"], "VERSION")
        self.assertEqual(lock["source"]["ref"], gateway_config["gateway_ref"])
        self.assertNotIn("gateway_ref", policy)
        self.assertRegex(lock["source"]["ref"], r"^REPLACE_WITH_REVIEWED_40_CHARACTER_GATEWAY_COMMIT_SHA$")
        self.assertEqual(lock["version"], version)
        entries = [item for item in self.manifest["files"] if item["destination"] == ".github/agent-gateway-skill.json"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "generated_skill_lock")
        self.assertEqual(entries[0]["generated_fields"], ["source.ref", "version"])

    def test_gateway_self_consumer_lock_matches_component_config(self):
        config = json.loads((ROOT / ".github/agent-gateway.json").read_text(encoding="utf-8"))
        lock = json.loads((ROOT / ".github/agent-gateway-skill.json").read_text(encoding="utf-8"))
        policy = json.loads((ROOT / ".github/agent-policy.json").read_text(encoding="utf-8"))
        self.assertEqual(config["gateway_repository"], "mojtaba-arvin/github-agent-gateway")
        self.assertEqual(lock["source"]["repository_config"], ".github/agent-gateway.json")
        self.assertEqual(lock["source"]["ref_field"], "gateway_ref")
        self.assertEqual(lock["source"]["ref"], config["gateway_ref"])
        self.assertNotIn("gateway_ref", policy)

    def test_skill_upgrade_contract_is_pinned_and_pr_based(self):
        for phrase in (
            "Consumer Skill source lock",
            "### UPGRADE procedure",
            "### Existing-consumer migration (lock not yet installed)",
            "one-time legacy fallback",
            "### AUDIT behavior",
            "SKILL_VERSION_NOT_ADVANCED",
            "three-way comparison",
            "No scheduled cross-repository writer is installed",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.skill)
        capabilities = (ROOT / "templates/agent-capabilities.md").read_text(encoding="utf-8")
        self.assertIn("Canonical Gateway lifecycle Skill", capabilities)
        self.assertIn("source.ref", capabilities)
        self.assertIn(".github/agent-gateway.json", capabilities)
        self.assertIn("gateway_ref", capabilities)

if __name__ == "__main__":
    unittest.main()
