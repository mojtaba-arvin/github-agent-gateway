from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import tempfile
import sys
import unittest
import urllib.error
import zipfile
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import reconcile_bootstrap_compatibility as reconciler
import classify_bootstrap_release_impact as impact
from scripts import bootstrap_consumer_rollout_report as report
from gateway.api_contract import BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS


BOOTSTRAP = reconciler.BOOTSTRAP_REPOSITORY
COMMIT = "a" * 40
MIGRATION_BASE = "migration-bases/gateway-capabilities-v2.md"


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def release_fixture(version, *, files=None, managed_paths=None, manifest_schemas=None, supported=None):
    files = dict(files or {"README.md": b"internal"})
    managed_paths = copy.deepcopy(managed_paths or {})
    manifest_schemas = manifest_schemas or [2]
    supported = supported or [{"id": "bootstrap-v1-gateway-v1"}]
    for record in managed_paths.values():
        source = record.get("source_path")
        if source and source in files and "sha256" not in record:
            record["sha256"] = digest(files[source])
        migration = record.get("reconciliation")
        if migration:
            base = migration["base_source_path"]
            if base in files:
                migration["base_sha256"] = digest(files[base])

    manifest = {
        "schema_version": 2,
        "repository": BOOTSTRAP,
        "default_branch": "main",
        "profile": "standard-agent",
        "creation": {},
        "bootstrap": {},
        "gateway": {},
        "identity": {},
        "desired_state": {
            "components": {
                "github-repository-bootstrap": {
                    "repository": BOOTSTRAP,
                    "version": version,
                    "channel": "stable",
                    "commit": COMMIT,
                    "contracts": {"manifest_schemas": manifest_schemas},
                },
                "github-agent-gateway": {
                    "repository": reconciler.GATEWAY_REPOSITORY,
                    "version": "0.3.3",
                    "channel": "stable",
                    "commit": "b" * 40,
                    "contracts": {},
                },
            },
            "managed_paths": managed_paths,
        },
        "observed_state": {},
        "applied_state": {},
        "migration_state": {"history": []},
        "verification": {},
        "template_provenance": {},
        "template_distribution": {},
    }
    compatibility = {
        "schema_version": 1,
        "components": {
            "github-repository-bootstrap": {
                "repository": BOOTSTRAP,
                "version": version,
                "channel": "stable",
                "commit": COMMIT,
                "contracts": {"manifest_schemas": manifest_schemas},
            },
            "github-agent-gateway": {
                "repository": reconciler.GATEWAY_REPOSITORY,
                "version": "0.3.3",
                "channel": "stable",
                "commit": "b" * 40,
                "contracts": {},
            },
        },
        "supported_combinations": supported,
        "unsupported_combinations": [],
    }
    buffer = io.BytesIO()
    prefix = f"github-repository-bootstrap-{version}/"
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(prefix + path, content)
        archive.writestr(prefix + "bootstrap-manifest.json", json.dumps(manifest))
        archive.writestr(prefix + "component-compatibility.json", json.dumps(compatibility))
    payload = buffer.getvalue()
    return {
        "version": version,
        "tag": "v" + version,
        "release_commit": COMMIT,
        "functional_source_commit": COMMIT,
        "descriptor_sha256": "c" * 64,
        "release_manifest_sha256": "d" * 64,
        "archive_sha256": digest(payload),
        **reconciler.inspect_bootstrap_archive(payload, version),
    }


class FakeStateGitHub:
    def __init__(self, content, files=None):
        self.content = content
        self.files = dict(files or {})
        self.requested_path = None
        self.requested_refs = []
        self.bootstrap_requested_refs = []

    def get_file(self, path, ref):
        self.requested_path = path
        self.requested_refs.append((path, ref))
        return self.files.get(path, self.content), "state-sha"

    def get_bootstrap_file(self, path, ref):
        self.bootstrap_requested_refs.append((path, ref))
        return self.files.get(path, self.content), "bootstrap-state-sha"


class BootstrapReleaseImpactTests(unittest.TestCase):
    def test_rollout_baseline_uses_independent_state_not_gh021_pin(self):
        state_path = ROOT / ".github/bootstrap-consumer-rollout-state.json"
        state_content = state_path.read_text(encoding="utf-8")
        fake = FakeStateGitHub(state_content)
        baseline = impact.rollout_baseline(fake)
        self.assertEqual(fake.requested_path, ".github/bootstrap-consumer-rollout-state.json")
        self.assertEqual(baseline["version"], "1.0.0")
        self.assertEqual(baseline["tag"], "v1.0.0")
        self.assertEqual(baseline["release_commit"], "4aef0587d5adb5b06a1f2405c0f9f803ea65346d")
        self.assertEqual(baseline["functional_source_commit"], "07874c14f74a2ab5cfb216a7b940dd4113bb22fd")

    def test_rollout_baseline_rejects_unverified_digest_shape(self):
        state = json.loads((ROOT / ".github/bootstrap-consumer-rollout-state.json").read_text(encoding="utf-8"))
        state["baseline_release"]["archive_sha256"] = "not-a-sha256"
        fake = FakeStateGitHub(json.dumps(state))
        with self.assertRaisesRegex(reconciler.ReconcileError, "archive_sha256 is malformed"):
            impact.rollout_baseline(fake)

    def rollout_baseline_fixture(self):
        return {
            "version": "1.0.0",
            "tag": "v1.0.0",
            "release_commit": "a" * 40,
            "functional_source_commit": "b" * 40,
            "descriptor_sha256": "c" * 64,
            "release_manifest_sha256": "d" * 64,
            "archive_sha256": "e" * 64,
        }

    def test_classifier_uses_shared_verified_discovery_and_preserves_skipped_release_diagnostics(self):
        baseline_pin = self.rollout_baseline_fixture()
        skipped = [{
            "tag": "v1.2.0",
            "version": "1.2.0",
            "error": "Migration base source digest mismatch",
        }]
        baseline = {**baseline_pin, "skipped_release_diagnostics": skipped}
        target = {
            "version": "1.2.1",
            "tag": "v1.2.1",
            "release_commit": "f" * 40,
            "functional_source_commit": "1" * 40,
            "descriptor_sha256": "2" * 64,
            "release_manifest_sha256": "3" * 64,
            "archive_sha256": "4" * 64,
            "skipped_release_diagnostics": skipped,
        }
        fake = FakeStateGitHub(json.dumps({"schema_version": 1, "baseline_release": baseline_pin}))
        classified = {
            "classification": "CONSUMER_PROTOCOL_SCHEMA_MIGRATION",
            "consumer_update_required": True,
            "blocked": False,
            "baseline": {"version": "1.0.0", "tag": "v1.0.0"},
            "target": {"version": "1.2.1", "tag": "v1.2.1"},
            "changed_archive_paths": [],
            "managed_destination_paths": [],
            "migration_ids": [],
            "internal_changed_paths": [],
            "diagnostics": [],
        }
        with (
            mock.patch.object(impact, "discover", return_value=[baseline, target]) as discover,
            mock.patch.object(impact, "classify_release_impact", return_value=classified),
        ):
            result = impact.classify_latest(fake)
        discover.assert_called_once_with(fake)
        self.assertEqual(result["target"]["version"], "1.2.1")
        self.assertEqual(result["release_discovery_diagnostics"], skipped)
        self.assertEqual(result["rollout_baseline_version"], "1.0.0")

    def test_classifier_accepts_allowlisted_preview_source_for_read_only_preview(self):
        baseline_pin = self.rollout_baseline_fixture()
        baseline = {**baseline_pin, "skipped_release_diagnostics": []}
        target = {
            "version": "1.2.3",
            "tag": "v1.2.3",
            "release_commit": "f" * 40,
            "functional_source_commit": "1" * 40,
            "descriptor_sha256": "2" * 64,
            "release_manifest_sha256": "3" * 64,
            "archive_sha256": "4" * 64,
        }
        classified = {
            "classification": "CONSUMER_PROTOCOL_SCHEMA_MIGRATION",
            "consumer_update_required": True,
            "blocked": False,
            "baseline": {"version": "1.0.0", "tag": "v1.0.0"},
            "target": target,
            "changed_archive_paths": [],
            "managed_destination_paths": [],
            "migration_ids": [],
            "internal_changed_paths": [],
            "diagnostics": [],
        }
        preview_commit = next(iter(BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS))
        fake = FakeStateGitHub(
            json.dumps({"schema_version": 1, "baseline_release": baseline_pin}),
            files={"VERSION": "1.2.3\n"},
        )
        with (
            mock.patch.object(impact, "discover", return_value=[baseline, target]),
            mock.patch.object(impact, "classify_release_impact", return_value=classified),
        ):
            result = impact.classify_latest(
                fake, preview_source_commit=preview_commit, mode="preview"
            )
        self.assertEqual(result["target"]["release_commit"], "f" * 40)
        self.assertEqual(result["preview_source_commit"], preview_commit)
        self.assertEqual(result["preview_source_version"], "1.2.3")
        self.assertIn(("VERSION", preview_commit), fake.bootstrap_requested_refs)
        self.assertNotIn(("VERSION", preview_commit), fake.requested_refs)

    def test_classifier_rejects_preview_source_outside_gateway_allowlist(self):
        baseline_pin = self.rollout_baseline_fixture()
        baseline = {**baseline_pin}
        target = {**baseline_pin, "version": "1.2.3", "tag": "v1.2.3", "release_commit": "f" * 40}
        fake = FakeStateGitHub(json.dumps({"schema_version": 1, "baseline_release": baseline_pin}))
        with mock.patch.object(impact, "discover", return_value=[baseline, target]):
            with self.assertRaisesRegex(reconciler.ReconcileError, "not an approved immutable Gateway pin"):
                impact.classify_latest(fake, preview_source_commit="f" * 40, mode="preview")

    def test_classifier_rejects_preview_source_version_mismatch(self):
        baseline_pin = self.rollout_baseline_fixture()
        baseline = {**baseline_pin}
        target = {**baseline_pin, "version": "1.2.3", "tag": "v1.2.3", "release_commit": "f" * 40}
        fake = FakeStateGitHub(
            json.dumps({"schema_version": 1, "baseline_release": baseline_pin}),
            files={"VERSION": "9.9.9\n"},
        )
        preview_commit = next(iter(BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS))
        with mock.patch.object(impact, "discover", return_value=[baseline, target]):
            with self.assertRaisesRegex(reconciler.ReconcileError, "does not match the verified release version"):
                impact.classify_latest(fake, preview_source_commit=preview_commit, mode="preview")

    def test_classifier_rejects_preview_source_for_apply(self):
        baseline_pin = self.rollout_baseline_fixture()
        baseline = {**baseline_pin}
        target = {**baseline_pin, "version": "1.2.3", "tag": "v1.2.3", "release_commit": "f" * 40}
        fake = FakeStateGitHub(json.dumps({"schema_version": 1, "baseline_release": baseline_pin}))
        preview_commit = next(iter(BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS))
        with mock.patch.object(impact, "discover", return_value=[baseline, target]):
            with self.assertRaisesRegex(reconciler.ReconcileError, "cannot authorize Apply"):
                impact.classify_latest(fake, preview_source_commit=preview_commit, mode="apply")

    def test_classifier_returns_no_newer_release_from_verified_discovery(self):
        baseline_pin = self.rollout_baseline_fixture()
        skipped = [{"tag": "v0.2.22", "version": "0.2.22", "error": "Gateway Child pin below minimum"}]
        baseline = {**baseline_pin, "skipped_release_diagnostics": skipped}
        fake = FakeStateGitHub(json.dumps({"schema_version": 1, "baseline_release": baseline_pin}))
        with mock.patch.object(impact, "discover", return_value=[baseline]):
            result = impact.classify_latest(fake)
        self.assertEqual(result["classification"], "NO_NEWER_VERIFIED_RELEASE")
        self.assertFalse(result["consumer_update_required"])
        self.assertEqual(result["release_discovery_diagnostics"], skipped)

    def test_classifier_fails_closed_when_shared_discovery_rejects_newest_release(self):
        baseline_pin = self.rollout_baseline_fixture()
        fake = FakeStateGitHub(json.dumps({"schema_version": 1, "baseline_release": baseline_pin}))
        with mock.patch.object(
            impact,
            "discover",
            side_effect=reconciler.ReconcileError(
                "Newest published descriptor-bearing release v1.2.2 failed verification: archive digest mismatch"
            ),
        ):
            with self.assertRaisesRegex(reconciler.ReconcileError, "v1.2.2"):
                impact.classify_latest(fake)

    def test_classifier_does_not_hide_transient_shared_discovery_errors(self):
        baseline_pin = self.rollout_baseline_fixture()
        fake = FakeStateGitHub(json.dumps({"schema_version": 1, "baseline_release": baseline_pin}))
        with mock.patch.object(
            impact,
            "discover",
            side_effect=urllib.error.URLError("temporary GitHub API failure"),
        ):
            with self.assertRaises(urllib.error.URLError):
                impact.classify_latest(fake)

    def test_classifier_rejects_rollout_baseline_provenance_mismatch_after_discovery(self):
        baseline_pin = self.rollout_baseline_fixture()
        mismatched = {**baseline_pin, "archive_sha256": "9" * 64}
        fake = FakeStateGitHub(json.dumps({"schema_version": 1, "baseline_release": baseline_pin}))
        with mock.patch.object(impact, "discover", return_value=[mismatched]):
            with self.assertRaisesRegex(reconciler.ReconcileError, "provenance mismatch: archive_sha256"):
                impact.classify_latest(fake)

    def test_classifier_writes_skipped_release_diagnostics_to_workflow_summary(self):
        diagnostics = [{
            "tag": "v1.2.0",
            "version": "1.2.0",
            "error": "Migration base source digest mismatch",
        }]
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.md"
            with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
                impact.write_release_discovery_summary({"release_discovery_diagnostics": diagnostics})
            rendered = summary.read_text(encoding="utf-8")
        self.assertIn("v1.2.0", rendered)
        self.assertIn("Migration base source digest mismatch", rendered)

    def test_internal_only_changes_do_not_trigger_consumer_updates(self):
        baseline = release_fixture("1.0.0", files={"README.md": b"old"})
        target = release_fixture("1.0.3", files={"README.md": b"new"})
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "GATEWAY_INTERNAL_ONLY")
        self.assertFalse(result["consumer_update_required"])
        self.assertEqual(result["internal_changed_paths"], ["README.md"])
        self.assertEqual(result["baseline"]["archive_sha256"], baseline["archive_sha256"])
        self.assertEqual(result["target"]["archive_sha256"], target["archive_sha256"])
        self.assertEqual(result["baseline"]["release_manifest_sha256"], baseline["release_manifest_sha256"])
        self.assertEqual(result["target"]["release_manifest_sha256"], target["release_manifest_sha256"])

    def test_reconciliation_engine_only_change_triggers_consumer_rollout(self):
        engine_paths = {
            "scripts/github-repository-bootstrap/template_update.py",
            "scripts/github-repository-bootstrap/adoption_reconciliation.py",
        }
        baseline = release_fixture("1.0.0", files={path: b"old" for path in engine_paths})
        target = release_fixture("1.0.3", files={path: b"new" for path in engine_paths})
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "CONSUMER_RECONCILIATION_ENGINE")
        self.assertTrue(result["consumer_update_required"])
        self.assertEqual(result["consumer_reconciliation_engine_paths"], sorted(engine_paths))
        self.assertEqual(result["managed_destination_paths"], [])
        self.assertEqual(result["internal_changed_paths"], [])

    def test_managed_and_engine_changes_keep_managed_file_classification(self):
        engine_path = "scripts/github-repository-bootstrap/template_update.py"
        managed_path = ".github/workflows/agent-task.yml"
        baseline = release_fixture(
            "1.0.0",
            files={engine_path: b"old engine", managed_path: b"old workflow"},
            managed_paths={managed_path: {"owner": "bootstrap-managed", "source_path": managed_path}},
        )
        target = release_fixture(
            "1.0.3",
            files={engine_path: b"new engine", managed_path: b"new workflow"},
            managed_paths={managed_path: {"owner": "bootstrap-managed", "source_path": managed_path}},
        )
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "BOOTSTRAP_MANAGED_CONSUMER_FILES")
        self.assertTrue(result["consumer_update_required"])
        self.assertEqual(result["managed_destination_paths"], [managed_path])
        self.assertEqual(result["consumer_reconciliation_engine_paths"], [engine_path])

    def test_bootstrap_managed_source_content_change_requires_consumer_update(self):
        old = b"old managed workflow"
        new = b"new managed workflow"
        managed_old = {
            ".github/workflows/agent-task.yml": {
                "owner": "bootstrap-managed",
                "source_path": ".github/workflows/agent-task.yml",
            }
        }
        baseline = release_fixture("1.0.0", files={".github/workflows/agent-task.yml": old}, managed_paths=managed_old)
        target = release_fixture("1.0.3", files={".github/workflows/agent-task.yml": new}, managed_paths=managed_old)
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "BOOTSTRAP_MANAGED_CONSUMER_FILES")
        self.assertTrue(result["consumer_update_required"])
        self.assertEqual(result["managed_destination_paths"], [".github/workflows/agent-task.yml"])

    def test_registered_migration_classifies_protocol_change(self):
        old = b"old workflow base"
        new = b"new workflow base"
        baseline = release_fixture("1.0.0", files={"README.md": b"same"})
        target_managed = {
            ".github/workflows/agent-task.yml": {
                "owner": "bootstrap-managed",
                "source_path": ".github/workflows/agent-task.yml",
                "reconciliation": {
                    "version": 1,
                    "migration_id": "gateway-capabilities-v2",
                    "base_source_path": MIGRATION_BASE,
                    "base_sha256": digest(new),
                },
            }
        }
        target = release_fixture(
            "1.0.3",
            files={"README.md": b"same", MIGRATION_BASE: new, ".github/workflows/agent-task.yml": b"managed"},
            managed_paths=target_managed,
            manifest_schemas=[2, 3],
            supported=[{"id": "bootstrap-v2-gateway-v1"}],
        )
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "CONSUMER_PROTOCOL_SCHEMA_MIGRATION")
        self.assertIn("gateway-capabilities-v2", result["migration_ids"])
        self.assertTrue(result["consumer_update_required"])

    def test_registered_capability_migration_authorizes_compatibility_transition_when_path_is_unchanged(self):
        old_combo = {
            "id": "bootstrap-v1-0-0-gateway-v0-3-3",
            "components": {
                "github-repository-bootstrap": "1.0.0",
                "github-agent-gateway": "0.3.3",
            },
            "manifest_schema": 2,
            "gateway_protocol": "gateway-request:v1",
            "task_contract": "task-v1",
        }
        new_combo = {
            "id": "bootstrap-v1-2-3-gateway-v0-8-3",
            "components": {
                "github-repository-bootstrap": "1.2.3",
                "github-agent-gateway": "0.8.3",
            },
            "manifest_schema": 2,
            "gateway_protocol": "gateway-request:v1",
            "task_contract": "task-v1",
        }
        capability_contract = b"registered gateway capability contract"
        files = {
            "README.md": b"same",
            MIGRATION_BASE: capability_contract,
            ".github/agent-capabilities.md": capability_contract,
        }
        managed = {
            ".github/agent-capabilities.md": {
                "owner": "externally-managed",
                "source_path": ".github/agent-capabilities.md",
                "reconciliation": {
                    "version": 1,
                    "migration_id": "gateway-capabilities-v2",
                    "base_source_path": MIGRATION_BASE,
                },
            }
        }
        baseline = release_fixture("1.0.0", files=files, managed_paths=managed, supported=[old_combo])
        target = release_fixture("1.2.3", files=files, managed_paths=managed, supported=[new_combo])
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "CONSUMER_PROTOCOL_SCHEMA_MIGRATION")
        self.assertFalse(result["blocked"])
        self.assertIn("gateway-capabilities-v2", result["migration_ids"])
        self.assertEqual(result["diagnostics"], [])

    def test_new_bootstrap_managed_schema_file_is_an_additive_consumer_file(self):
        path = "schemas/branch-policy-attestation-v1.schema.json"
        schema = json.dumps({
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "properties": {"schema_version": {"const": 1}},
        }).encode("utf-8")
        baseline = release_fixture("1.0.0", files={"README.md": b"same"})
        target = release_fixture(
            "1.2.3",
            files={"README.md": b"same", path: schema},
            managed_paths={
                path: {
                    "owner": "bootstrap-managed",
                    "source_path": path,
                }
            },
        )
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "BOOTSTRAP_MANAGED_CONSUMER_FILES")
        self.assertFalse(result["blocked"])
        self.assertTrue(result["consumer_update_required"])
        self.assertIn(path, result["managed_destination_paths"])
        self.assertEqual(result["diagnostics"], [])

    def test_unmanaged_new_schema_file_remains_unsafe(self):
        path = "schemas/unmanaged-contract.schema.json"
        schema = b'{"type":"object","properties":{"version":{"type":"integer"}}}'
        baseline = release_fixture("1.0.0", files={"README.md": b"same"})
        target = release_fixture("1.2.3", files={"README.md": b"same", path: schema})
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "INCOMPATIBLE_UNSAFE")
        self.assertTrue(result["blocked"])
        self.assertIn(
            "SCHEMA_FILE_CHANGED_WITHOUT_PATH_BOUND_MIGRATION",
            {item["code"] for item in result["diagnostics"]},
        )

    def test_removing_a_previously_managed_destination_is_unsafe(self):
        old_managed = {
            ".github/agent-policy.json": {
                "owner": "bootstrap-managed",
                "source_path": ".github/agent-policy.json",
            }
        }
        baseline = release_fixture("1.0.0", files={".github/agent-policy.json": b"policy"}, managed_paths=old_managed)
        target = release_fixture("1.0.3", files={"README.md": b"internal"})
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "INCOMPATIBLE_UNSAFE")
        self.assertTrue(result["blocked"])
        self.assertIn("MANAGED_DESTINATION_REMOVED", [x["code"] for x in result["diagnostics"]])

    def test_schema_or_compatibility_change_without_registered_migration_is_unsafe(self):
        baseline = release_fixture("1.0.0", manifest_schemas=[2], supported=[{"id": "v1"}])
        target = release_fixture("1.0.3", manifest_schemas=[2, 3], supported=[{"id": "v2"}])
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "INCOMPATIBLE_UNSAFE")
        self.assertIn(
            "COMPATIBILITY_CONTRACT_CHANGED_WITHOUT_REGISTERED_MIGRATION",
            [x["code"] for x in result["diagnostics"]],
        )


    def test_bootstrap_version_only_supported_combination_transition_is_not_a_contract_break(self):
        old_combo = {
            "id": "bootstrap-v1-0-0-gateway-v0-3-3",
            "components": {
                "github-repository-bootstrap": "1.0.0",
                "github-agent-gateway": "0.3.3",
            },
            "manifest_schema": 2,
            "gateway_protocol": "gateway-request:v1",
            "task_contract": "task-v1",
        }
        new_combo = {
            "id": "bootstrap-v1-0-3-gateway-v0-3-3",
            "components": {
                "github-repository-bootstrap": "1.0.3",
                "github-agent-gateway": "0.3.3",
            },
            "manifest_schema": 2,
            "gateway_protocol": "gateway-request:v1",
            "task_contract": "task-v1",
        }
        baseline = release_fixture("1.0.0", supported=[old_combo])
        target = release_fixture("1.0.3", supported=[new_combo])
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "GATEWAY_INTERNAL_ONLY")
        self.assertFalse(result["blocked"])
        self.assertEqual(result["diagnostics"], [])


    def test_archive_rejects_a_managed_source_digest_mismatch(self):
        files = {".github/agent-policy.json": b"actual"}
        managed = {
            ".github/agent-policy.json": {
                "owner": "bootstrap-managed",
                "source_path": ".github/agent-policy.json",
                "sha256": "0" * 64,
            }
        }
        with self.assertRaisesRegex(reconciler.ReconcileError, "source digest mismatch"):
            release_fixture("1.0.3", files=files, managed_paths=managed)

    def test_additive_update_policy_schema_migration_is_registered_and_path_bound(self):
        old_document = {
            "schema_version": 2,
            "type": "object",
            "additionalProperties": False,
            "properties": {},
            "$defs": {
                "managed_path": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "reconciliation": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "migration_id": {"enum": ["legacy-policy-v1", "legacy-workflow-v1"]},
                            },
                        },
                    },
                },
                "repository_administration": {
                    "type": "object",
                    "properties": {
                        "desired": {
                            "type": "object",
                            "properties": {
                                "delete_branch_on_merge": {"const": True},
                            },
                        },
                    },
                },
            },
        }
        old_schema = json.dumps(old_document, sort_keys=True).encode("utf-8")
        new_document = copy.deepcopy(old_document)
        new_document["properties"]["update_policy"] = {"$ref": "#/$defs/update_policy"}
        new_document["$defs"]["update_policy"] = json.loads(
            (ROOT / "tests" / "fixtures" / "bootstrap-manifest-v1.1.1.schema.json").read_text(encoding="utf-8")
        )["$defs"]["update_policy"]
        new_document["$defs"]["managed_path"]["properties"]["source_sha256"] = {
            "type": "string",
            "pattern": "^[0-9a-f]{64}$",
        }
        new_document["$defs"]["managed_path"]["properties"]["reconciliation"]["properties"]["migration_id"]["enum"].extend(
            ["update-policy-v1", "template-update-three-way-v1", "legacy-inspect-preserve-v1"]
        )
        new_document["$defs"]["repository_administration"]["properties"]["desired"]["properties"]["delete_branch_on_merge"] = {
            "type": "boolean"
        }
        new_schema = json.dumps(new_document, sort_keys=True).encode("utf-8")
        baseline = release_fixture(
            "1.0.3",
            files={"bootstrap-manifest.schema.json": old_schema},
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                }
            },
        )
        target = release_fixture(
            "1.0.5",
            files={
                "bootstrap-manifest.schema.json": new_schema,
                "migration-bases/bootstrap-manifest-schema-v2.json": old_schema,
            },
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                    "reconciliation": {
                        "version": 1,
                        "migration_id": "update-policy-v1",
                        "base_source_path": "migration-bases/bootstrap-manifest-schema-v2.json",
                        "base_sha256": digest(old_schema),
                    },
                }
            },
        )
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "CONSUMER_PROTOCOL_SCHEMA_MIGRATION")
        self.assertFalse(result["blocked"])
        self.assertIn("update-policy-v1", result["migration_ids"])
        self.assertEqual(result["diagnostics"], [])

    def test_update_policy_migration_rejects_unregistered_schema_replacement(self):
        old_document = {
            "schema_version": 2,
            "type": "object",
            "additionalProperties": False,
            "properties": {},
            "$defs": {
                "repository_administration": {
                    "type": "object",
                    "properties": {
                        "desired": {
                            "type": "object",
                            "properties": {
                                "delete_branch_on_merge": {"const": True},
                            },
                        },
                    },
                },
            },
        }
        old_schema = json.dumps(old_document, sort_keys=True).encode("utf-8")
        new_document = copy.deepcopy(old_document)
        new_document["$defs"]["repository_administration"]["properties"]["desired"]["properties"]["delete_branch_on_merge"] = {
            "type": "string"
        }
        new_schema = json.dumps(new_document, sort_keys=True).encode("utf-8")
        baseline = release_fixture(
            "1.0.3",
            files={"bootstrap-manifest.schema.json": old_schema},
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                }
            },
        )
        target = release_fixture(
            "1.0.5",
            files={
                "bootstrap-manifest.schema.json": new_schema,
                "migration-bases/bootstrap-manifest-schema-v2.json": old_schema,
            },
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                    "reconciliation": {
                        "version": 1,
                        "migration_id": "update-policy-v1",
                        "base_source_path": "migration-bases/bootstrap-manifest-schema-v2.json",
                        "base_sha256": digest(old_schema),
                    },
                }
            },
        )
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "INCOMPATIBLE_UNSAFE")
        self.assertTrue(result["blocked"])
        self.assertEqual(
            result["diagnostics"],
            [{"code": "UPDATE_POLICY_SCHEMA_NOT_ADDITIVE_OPTIONAL", "path": "bootstrap-manifest.schema.json"}],
        )

    # Exact schema snapshots from Bootstrap commits 4aef0587 and ff348abf.
    def test_exact_bootstrap_v1_0_8_update_policy_schema_transition_is_compatible(self):
        fixture_root = ROOT / "tests" / "fixtures"
        old_schema = (fixture_root / "bootstrap-manifest-v1.0.0.schema.json").read_bytes()
        new_schema = (fixture_root / "bootstrap-manifest-v1.0.8.schema.json").read_bytes()

        baseline = release_fixture(
            "1.0.0",
            files={"bootstrap-manifest.schema.json": old_schema},
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                }
            },
        )
        target = release_fixture(
            "1.0.8",
            files={
                "bootstrap-manifest.schema.json": new_schema,
                "migration-bases/bootstrap-manifest-schema-v2.json": old_schema,
            },
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                    "reconciliation": {
                        "version": 1,
                        "migration_id": "update-policy-v1",
                        "base_source_path": "migration-bases/bootstrap-manifest-schema-v2.json",
                    },
                }
            },
        )

        self.assertEqual(
            target["archive_schema_documents"]["migration-bases/bootstrap-manifest-schema-v2.json"],
            baseline["archive_schema_documents"]["bootstrap-manifest.schema.json"],
        )
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "CONSUMER_PROTOCOL_SCHEMA_MIGRATION")
        self.assertFalse(result["blocked"])
        self.assertIn("update-policy-v1", result["migration_ids"])
        self.assertEqual(result["diagnostics"], [])

    def test_exact_bootstrap_v1_1_1_schema_transition_allows_registered_three_way_migration(self):
        fixture_root = ROOT / "tests" / "fixtures"
        old_schema = (fixture_root / "bootstrap-manifest-v1.0.0.schema.json").read_bytes()
        new_schema = (fixture_root / "bootstrap-manifest-v1.1.1.schema.json").read_bytes()
        new_document = json.loads(new_schema)
        migration_enum = new_document["$defs"]["managed_path"]["properties"]["reconciliation"]["properties"]["migration_id"]["enum"]
        self.assertIn("update-policy-v1", migration_enum)
        self.assertIn("template-update-three-way-v1", migration_enum)
        self.assertIn("template-update-three-way-v1", reconciler.SUPPORTED_MIGRATION_IDS)

        baseline = release_fixture(
            "1.0.0",
            files={"bootstrap-manifest.schema.json": old_schema},
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                }
            },
        )
        target = release_fixture(
            "1.1.1",
            files={
                "bootstrap-manifest.schema.json": new_schema,
                "migration-bases/bootstrap-manifest-schema-v2.json": old_schema,
            },
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                    "reconciliation": {
                        "version": 1,
                        "migration_id": "update-policy-v1",
                        "base_source_path": "migration-bases/bootstrap-manifest-schema-v2.json",
                    },
                }
            },
        )
        self.assertEqual(
            target["archive_schema_documents"]["migration-bases/bootstrap-manifest-schema-v2.json"],
            baseline["archive_schema_documents"]["bootstrap-manifest.schema.json"],
        )
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "CONSUMER_PROTOCOL_SCHEMA_MIGRATION")
        self.assertFalse(result["blocked"])
        self.assertIn("update-policy-v1", result["migration_ids"])
        self.assertEqual(result["diagnostics"], [])

    def test_update_policy_schema_migration_rejects_unregistered_paths_and_breaking_changes(self):
        fixture_root = ROOT / "tests" / "fixtures"
        old_schema = (fixture_root / "bootstrap-manifest-v1.0.0.schema.json").read_bytes()
        source_schema = json.loads(
            (fixture_root / "bootstrap-manifest-v1.1.1.schema.json").read_text(encoding="utf-8")
        )
        baseline = release_fixture(
            "1.0.0",
            files={"bootstrap-manifest.schema.json": old_schema},
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                }
            },
        )

        def classify(document):
            schema_bytes = json.dumps(document, sort_keys=True).encode("utf-8")
            target = release_fixture(
                "1.1.1",
                files={
                    "bootstrap-manifest.schema.json": schema_bytes,
                    "migration-bases/bootstrap-manifest-schema-v2.json": old_schema,
                },
                managed_paths={
                    "bootstrap-manifest.schema.json": {
                        "owner": "bootstrap-managed",
                        "source_path": "bootstrap-manifest.schema.json",
                        "reconciliation": {
                            "version": 1,
                            "migration_id": "update-policy-v1",
                            "base_source_path": "migration-bases/bootstrap-manifest-schema-v2.json",
                            "base_sha256": digest(old_schema),
                        },
                    }
                },
            )
            return reconciler.classify_release_impact(baseline, target)

        mutations = [
            (
                "unregistered property under open object",
                lambda document: document["$defs"]["managed_path"]["properties"].__setitem__(
                    "unrelated", {"type": "string"}
                ),
            ),
            (
                "new property made required",
                lambda document: document["$defs"]["managed_path"]["required"].append("source_sha256"),
            ),
            (
                "existing field constraint changed",
                lambda document: document["$defs"]["managed_path"]["properties"]["owner"]["enum"].append(
                    "unregistered-owner"
                ),
            ),
        ]
        for label, mutate in mutations:
            with self.subTest(change=label):
                document = copy.deepcopy(source_schema)
                mutate(document)
                result = classify(document)
                self.assertEqual(result["classification"], "INCOMPATIBLE_UNSAFE")
                self.assertTrue(result["blocked"])
                self.assertIn(
                    "UPDATE_POLICY_SCHEMA_NOT_ADDITIVE_OPTIONAL",
                    {item["code"] for item in result["diagnostics"]},
                )

    def test_additive_optional_properties_preserve_closed_object_guards(self):
        old_closed = {
            "type": "object",
            "additionalProperties": False,
            "properties": {"existing": {"type": "string"}},
        }
        new_closed = copy.deepcopy(old_closed)
        new_closed["properties"]["optional_addition"] = {"type": "boolean"}
        self.assertTrue(reconciler._is_additive_optional_schema_extension(old_closed, new_closed))

        unsafe_guards = [
            {"additionalProperties": True},
            {"additionalProperties": {"type": "string"}},
            {"unevaluatedProperties": False},
            {"patternProperties": {"^optional": {"type": "string"}}},
            {"propertyNames": {"pattern": "^[a-z]+$"}},
        ]
        for guard in unsafe_guards:
            with self.subTest(guard=guard):
                old_guarded = {"type": "object", "properties": {}, **guard}
                new_guarded = copy.deepcopy(old_guarded)
                new_guarded["properties"]["optional_addition"] = {"type": "boolean"}
                self.assertFalse(reconciler._is_additive_optional_schema_extension(old_guarded, new_guarded))

    def test_update_policy_schema_migration_rejects_breaking_schema_changes(self):
        old_document = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "properties": {
                "schema_version": {"const": 2},
                "repository": {"type": "string", "maxLength": 128},
            },
            "$defs": {
                "managed_path": {
                    "properties": {
                        "reconciliation": {
                            "properties": {
                                "migration_id": {"enum": ["legacy-policy-v1", "legacy-workflow-v1"]},
                            },
                        },
                    },
                },
            },
            "required": ["schema_version", "repository"],
        }
        old_schema = json.dumps(old_document, sort_keys=True).encode("utf-8")
        safe_document = copy.deepcopy(old_document)
        safe_document["properties"]["update_policy"] = {"$ref": "#/$defs/update_policy"}
        safe_document["$defs"]["update_policy"] = {
            "type": "object",
            "properties": {"enabled": {"type": "boolean"}},
        }
        breaking = []
        required = copy.deepcopy(safe_document)
        required["required"].append("update_policy")
        breaking.append(("required addition", required))
        removed = copy.deepcopy(safe_document)
        del removed["properties"]["repository"]
        breaking.append(("property removal", removed))
        changed_type = copy.deepcopy(safe_document)
        changed_type["properties"]["repository"]["type"] = "integer"
        breaking.append(("existing property change", changed_type))
        changed_version = copy.deepcopy(safe_document)
        changed_version["properties"]["schema_version"]["const"] = 3
        breaking.append(("schema version change", changed_version))
        tightened = copy.deepcopy(safe_document)
        tightened["properties"]["repository"]["maxLength"] = 64
        breaking.append(("tightened constraint", tightened))
        unrelated_enum = copy.deepcopy(safe_document)
        unrelated_enum["$defs"]["managed_path"]["properties"]["reconciliation"]["properties"]["migration_id"]["enum"].append("unregistered-v1")
        breaking.append(("unregistered migration enum addition", unrelated_enum))
        removed_migration = copy.deepcopy(safe_document)
        removed_migration["$defs"]["managed_path"]["properties"]["reconciliation"]["properties"]["migration_id"]["enum"] = ["legacy-policy-v1"]
        breaking.append(("migration enum removal", removed_migration))

        for label, document in breaking:
            with self.subTest(change=label):
                target_schema = json.dumps(document, sort_keys=True).encode("utf-8")
                baseline = release_fixture(
                    "1.0.3",
                    files={"bootstrap-manifest.schema.json": old_schema},
                    managed_paths={
                        "bootstrap-manifest.schema.json": {
                            "owner": "bootstrap-managed",
                            "source_path": "bootstrap-manifest.schema.json",
                        }
                    },
                )
                target = release_fixture(
                    "1.0.5",
                    files={
                        "bootstrap-manifest.schema.json": target_schema,
                        "migration-bases/bootstrap-manifest-schema-v2.json": old_schema,
                    },
                    managed_paths={
                        "bootstrap-manifest.schema.json": {
                            "owner": "bootstrap-managed",
                            "source_path": "bootstrap-manifest.schema.json",
                            "reconciliation": {
                                "version": 1,
                                "migration_id": "update-policy-v1",
                                "base_source_path": "migration-bases/bootstrap-manifest-schema-v2.json",
                                "base_sha256": digest(old_schema),
                            },
                        }
                    },
                )
                result = reconciler.classify_release_impact(baseline, target)
                self.assertEqual(result["classification"], "INCOMPATIBLE_UNSAFE")
                self.assertTrue(result["blocked"])
                self.assertIn(
                    "UPDATE_POLICY_SCHEMA_NOT_ADDITIVE_OPTIONAL",
                    {item["code"] for item in result["diagnostics"]},
                )

    def test_update_policy_migration_base_must_equal_the_previous_schema(self):
        old_schema = b'{"schema_version":2,"properties":{}}'
        new_schema = b'{"schema_version":2,"properties":{"update_policy":{}}}'
        wrong_base = b'{"schema_version":2,"properties":{"other":{}}}'
        baseline = release_fixture(
            "1.0.3",
            files={"bootstrap-manifest.schema.json": old_schema},
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                }
            },
        )
        target = release_fixture(
            "1.0.5",
            files={
                "bootstrap-manifest.schema.json": new_schema,
                "migration-bases/bootstrap-manifest-schema-v2.json": wrong_base,
            },
            managed_paths={
                "bootstrap-manifest.schema.json": {
                    "owner": "bootstrap-managed",
                    "source_path": "bootstrap-manifest.schema.json",
                    "reconciliation": {
                        "version": 1,
                        "migration_id": "update-policy-v1",
                        "base_source_path": "migration-bases/bootstrap-manifest-schema-v2.json",
                        "base_sha256": digest(wrong_base),
                    },
                }
            },
        )
        result = reconciler.classify_release_impact(baseline, target)
        self.assertEqual(result["classification"], "INCOMPATIBLE_UNSAFE")
        self.assertIn(
            "UPDATE_POLICY_SCHEMA_NOT_ADDITIVE_OPTIONAL",
            {item["code"] for item in result["diagnostics"]},
        )

    def test_update_policy_schema_migration_requires_exact_path_bound_base(self):
        old_schema = b'{"schema_version":2,"properties":{}}'
        new_schema = b'{"schema_version":2,"properties":{"update_policy":{}}}'
        managed = {
            "bootstrap-manifest.schema.json": {
                "owner": "bootstrap-managed",
                "source_path": "bootstrap-manifest.schema.json",
                "reconciliation": {
                    "version": 1,
                    "migration_id": "update-policy-v1",
                    "base_source_path": "migration-bases/bootstrap-manifest-schema-v2.json",
                    "base_sha256": digest(old_schema),
                },
            }
        }
        with self.assertRaisesRegex(reconciler.ReconcileError, "Migration base source digest mismatch"):
            release_fixture(
                "1.0.5",
                files={"bootstrap-manifest.schema.json": new_schema},
                managed_paths=managed,
            )

    def test_archive_rejects_unsupported_migration_metadata(self):
        files = {MIGRATION_BASE: b"base"}
        managed = {
            ".github/workflows/agent-task.yml": {
                "owner": "bootstrap-managed",
                "source_path": ".github/workflows/agent-task.yml",
                "reconciliation": {
                    "version": 1,
                    "migration_id": "unknown-migration",
                    "base_source_path": MIGRATION_BASE,
                    "base_sha256": digest(b"base"),
                },
            }
        }
        with self.assertRaisesRegex(reconciler.ReconcileError, "Unsupported or malformed migration"):
            release_fixture("1.0.3", files={**files, ".github/workflows/agent-task.yml": b"workflow"}, managed_paths=managed)

    def test_archive_rejects_paths_outside_the_exact_release_root(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("../escape.txt", b"bad")
        with self.assertRaises(reconciler.ReconcileError):
            reconciler.inspect_bootstrap_archive(buffer.getvalue(), "1.0.3")

    def test_release_impact_workflow_is_scheduled_and_read_only(self):
        workflow = (ROOT / ".github/workflows/bootstrap-consumer-release-impact.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("permission-contents: read", workflow)
        self.assertNotIn("permission-contents: write", workflow)
        self.assertIn("scripts/classify_bootstrap_release_impact.py", workflow)
        classifier = (ROOT / "scripts/classify_bootstrap_release_impact.py").read_text(encoding="utf-8")
        self.assertIn('".github/bootstrap-consumer-rollout-state.json"', classifier)
        self.assertIn('handle.write("source_commit="', classifier)


class GitHubRequestRetryTests(unittest.TestCase):
    def setUp(self):
        self.client = reconciler.GitHub("bootstrap-read-token", "gateway-write-token")
        self.url = "https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/contents/README.md"

    def response(self):
        result = mock.MagicMock()
        result.__enter__.return_value = result
        result.read.return_value = b'{"ok": true}'
        result.headers = {}
        return result

    def http_error(self, status, retry_after=None):
        headers = {} if retry_after is None else {"Retry-After": retry_after}
        return urllib.error.HTTPError(
            self.url, status, "temporary backend failure", headers, io.BytesIO(b"temporary")
        )

    def test_get_retries_503_and_honors_retry_after(self):
        response = self.response()
        with (
            mock.patch.object(
                reconciler.urllib.request, "urlopen",
                side_effect=[self.http_error(503, "0.75"), response],
            ) as urlopen,
            mock.patch.object(reconciler.time, "sleep") as sleep,
        ):
            result, _ = self.client.request("GET", self.url)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(0.75)

    def test_retry_after_is_capped(self):
        response = self.response()
        with (
            mock.patch.object(
                reconciler.urllib.request, "urlopen",
                side_effect=[self.http_error(503, "30"), response],
            ),
            mock.patch.object(reconciler.time, "sleep") as sleep,
        ):
            self.client.request("GET", self.url)
        sleep.assert_called_once_with(reconciler.MAX_RETRY_AFTER_SECONDS)

    def test_transient_get_retries_are_bounded(self):
        with (
            mock.patch.object(
                reconciler.urllib.request, "urlopen",
                side_effect=[self.http_error(503), self.http_error(503), self.http_error(503)],
            ) as urlopen,
            mock.patch.object(reconciler.time, "sleep") as sleep,
        ):
            with self.assertRaisesRegex(reconciler.ReconcileError, "returned 503"):
                self.client.request("GET", self.url)
        self.assertEqual(urlopen.call_count, reconciler.MAX_GET_ATTEMPTS)
        self.assertEqual(sleep.call_count, reconciler.MAX_GET_ATTEMPTS - 1)

    def test_transient_transport_timeout_retries_get(self):
        response = self.response()
        with (
            mock.patch.object(
                reconciler.urllib.request, "urlopen",
                side_effect=[urllib.error.URLError(TimeoutError("temporary timeout")), response],
            ) as urlopen,
            mock.patch.object(reconciler.time, "sleep") as sleep,
        ):
            result, _ = self.client.request("GET", self.url)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(reconciler.GET_RETRY_BACKOFF_SECONDS[0])

    def test_mutation_requests_are_never_retried(self):
        with (
            mock.patch.object(
                reconciler.urllib.request, "urlopen",
                side_effect=self.http_error(503),
            ) as urlopen,
            mock.patch.object(reconciler.time, "sleep") as sleep,
        ):
            with self.assertRaisesRegex(reconciler.ReconcileError, "returned 503"):
                self.client.request("PUT", self.url, {"content": "value"})
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()

    def test_consumer_rollout_stops_when_release_classification_fails(self):
        workflow = (ROOT / ".github/workflows/bootstrap-consumer-rollout.yml").read_text(encoding="utf-8")
        classify_step = workflow.split("id: classify", 1)[1].split("id: source-pin", 1)[0]
        self.assertNotIn("continue-on-error: true", classify_step)
        self.assertIn("Require the verified release to be approved by Gateway GH-021", workflow)

    def test_classifier_failure_writes_privacy_safe_readback_report(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {
                "BOOTSTRAP_REPORT_REQUEST_ID": "early-failure-request-123",
                "BOOTSTRAP_REPORT_MODE": "preview",
                "BOOTSTRAP_REPORT_SCOPE_EXPANDED": "true",
                "BOOTSTRAP_REPORT_DIR": directory,
                "GITHUB_RUN_ID": "98765",
                "GITHUB_RUN_ATTEMPT": "1",
            }
            with mock.patch.dict(os.environ, environment, clear=False), \
                 mock.patch.object(impact, "GitHub", return_value=object()), \
                 mock.patch.object(
                     impact,
                     "classify_latest",
                     side_effect=reconciler.ReconcileError(
                         "Cannot read pinned Gateway VERSION: HTTP Error 503: Backend.max_conn reached"
                     ),
                 ):
                self.assertEqual(impact.main(), 1)

            artifact = report.verify_artifact(
                Path(directory),
                expected_request_id="early-failure-request-123",
                expected_run_id="98765",
                expected_run_attempt="1",
                expected_mode="preview",
            )
            self.assertEqual(artifact["status"], "failed")
            self.assertFalse(artifact["inventory_complete"])
            self.assertEqual(artifact["target_count"], 0)
            self.assertEqual(artifact["records"], [])
            self.assertFalse(artifact["writes_performed"])
            self.assertTrue(artifact["scope_expanded"])
            self.assertEqual(artifact["failure"]["stage"], "classification")
            self.assertEqual(
                artifact["failure"]["diagnostic_code"],
                "BOOTSTRAP_RELEASE_IMPACT_CLASSIFICATION_FAILED",
            )
            self.assertEqual(artifact["failure"]["diagnostic_category"], "GITHUB_API_TRANSIENT")
            serialized = (Path(directory) / report.REPORT_FILENAME).read_text(encoding="utf-8")
            for forbidden in ("mojtaba-arvin", "api.github.com", "Backend.max_conn", "HTTP Error 503"):
                self.assertNotIn(forbidden, serialized)


if __name__ == "__main__":
    unittest.main()
