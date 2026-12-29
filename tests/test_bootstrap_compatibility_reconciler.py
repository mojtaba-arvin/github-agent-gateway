from __future__ import annotations

import io
import json
import os
import tempfile
import re
import sys
import unittest
import urllib.error
import zipfile
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import reconcile_bootstrap_compatibility as reconciler


class BootstrapCompatibilityReconcilerTests(unittest.TestCase):
    def test_generated_compatibility_pr_body_carries_exact_release_marker_and_skipped_release_diagnostics(self):
        release = {
            "tag": "v1.2.1",
            "version": "1.2.1",
            "release_commit": "a" * 40,
            "functional_source_commit": "b" * 40,
            "descriptor_sha256": "c" * 64,
            "skipped_release_diagnostics": [{
                "tag": "v1.2.0",
                "version": "1.2.0",
                "error": "Migration base source digest mismatch",
            }],
        }
        body = reconciler.build_compatibility_pr_body(release, 17441)
        self.assertIn(f"{reconciler.MARKER_PREFIX}tag=v1.2.1 sha={'a' * 40} descriptor={'c' * 64} -->", body)
        self.assertIn("Closes #17441", body)
        self.assertIn("Superseded invalid Bootstrap releases skipped", body)
        self.assertIn("v1.2.0", body)

    def test_open_compatibility_pr_is_reused_only_for_exact_release_descriptor(self):
        release = {
            "tag": "v1.1.1",
            "release_commit": "c1ea065304317d91d117c3d1da6080a5161f1417",
            "descriptor_sha256": "bf9eabc3226447c59e1e00ff3af320d9292d88d57b99639c50bd768586a5ac8c",
        }
        marker = (
            f"{reconciler.MARKER_PREFIX}tag={release['tag']} "
            f"sha={release['release_commit']} "
            f"descriptor={release['descriptor_sha256']} -->"
        )

        class FakeGitHub:
            def __init__(self):
                self.calls = []
                self.dependency_merged = False

            def api(self, method, path):
                self.calls.append((method, path))
                if path.endswith("/pulls?state=open&base=main&per_page=100"):
                    return [{
                        "html_url": "https://github.com/mojtaba-arvin/github-agent-gateway/pull/17428",
                        "body": f"{marker}\n\nDepends on #17406",
                    }]
                if path.endswith("/pulls/17406"):
                    return {"merged_at": "2026-12-26T15:00:00Z" if self.dependency_merged else None}
                raise AssertionError(f"unexpected API call: {method} {path}")

        gh = FakeGitHub()
        self.assertEqual(reconciler.find_open_compatibility_pr(gh, release), "")
        self.assertEqual(
            gh.calls,
            [
                ("GET", "/repos/mojtaba-arvin/github-agent-gateway/pulls?state=open&base=main&per_page=100"),
                ("GET", "/repos/mojtaba-arvin/github-agent-gateway/pulls/17406"),
            ],
        )

        gh.dependency_merged = True
        self.assertEqual(
            reconciler.find_open_compatibility_pr(gh, release),
            "https://github.com/mojtaba-arvin/github-agent-gateway/pull/17428",
        )

        release["descriptor_sha256"] = "0" * 64
        self.assertIsNone(reconciler.find_open_compatibility_pr(gh, release))


    def test_requests_use_separate_tokens_for_bootstrap_reads_and_gateway_writes(self):
        requests = []

        class Response:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self, _limit=-1):
                return b"{}"

        def capture(request, timeout):
            requests.append(request)
            return Response()

        client = reconciler.GitHub("bootstrap-read-token", "gateway-write-token")
        with patch("reconcile_bootstrap_compatibility.urllib.request.urlopen", side_effect=capture):
            client.request("GET", "https://api.github.com/repos/mojtaba-arvin/github-repository-bootstrap/releases")
            client.request("POST", "https://api.github.com/repos/mojtaba-arvin/github-agent-gateway/pulls", {})
            client.request("GET", "https://github.com/mojtaba-arvin/github-repository-bootstrap/releases/download/v0.2.23/source.zip", binary=True)

        self.assertEqual(
            [request.get_header("Authorization") for request in requests],
            [
                "Bearer bootstrap-read-token",
                "Bearer gateway-write-token",
                "Bearer bootstrap-read-token",
            ],
        )

    def make_bootstrap_archive(self, *, version="0.2.23", skill_version="0.3.3", gateway_ref="8b0b156156411db9cc4ba964e71cbe420a0dc75a", lock_ref=None):
        locator = {
            "schema_version": 1,
            "gateway_repository": reconciler.GATEWAY_REPOSITORY,
            "gateway_ref": gateway_ref,
            "gateway_repository_id": 1485549376,
            "gateway_app_id": 6081322,
            "gateway_visibility": "public",
            "gateway_skill_version": skill_version,
        }
        lock = {
            "schema_version": 1,
            "document_type": "gateway_agent_skill_lock",
            "skill": "github-agent-gateway",
            "source": {
                "repository_config": ".github/agent-gateway.json",
                "repository_field": "gateway_repository",
                "ref_field": "gateway_ref",
                "ref": lock_ref or gateway_ref,
                "path": "skills/github-agent-gateway/SKILL.md",
                "version_file": "VERSION",
            },
            "version": skill_version,
        }
        manifest = {
            "schema_version": 2,
            "repository": reconciler.BOOTSTRAP_REPOSITORY,
            "gateway": {
                "repository": reconciler.GATEWAY_REPOSITORY,
                "commit": gateway_ref,
                "repository_id": 1485549376,
                "app_id": 6081322,
                "visibility": "public",
                "skill_version": skill_version,
            },
            "desired_state": {
                "components": {
                    "github-agent-gateway": {
                        "repository": reconciler.GATEWAY_REPOSITORY,
                        "version": skill_version,
                        "channel": "stable",
                        "commit": gateway_ref,
                    }
                }
            },
        }
        buffer = io.BytesIO()
        prefix = f"github-repository-bootstrap-{version}/"
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path, value in (
                (".github/agent-gateway.json", locator),
                (".github/agent-gateway-skill.json", lock),
                ("bootstrap-manifest.json", manifest),
            ):
                archive.writestr(prefix + path, json.dumps(value))
        return buffer.getvalue(), gateway_ref

    def test_pinned_gateway_version_retries_transient_503(self):
        calls = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self, _limit=-1):
                return b"0.3.3\n"

        def urlopen(request, timeout):
            calls.append((request.full_url, timeout))
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    request.full_url, 503, "Backend.max_conn reached", {}, io.BytesIO(b"")
                )
            return Response()

        with patch("reconcile_bootstrap_compatibility.urllib.request.urlopen", side_effect=urlopen), \
             patch("reconcile_bootstrap_compatibility.time.sleep") as sleep:
            self.assertEqual(reconciler.read_pinned_gateway_version("a" * 40), "0.3.3")

        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(reconciler.GET_RETRY_BACKOFF_SECONDS[0])

    def test_pinned_gateway_version_does_not_retry_permanent_404(self):
        def urlopen(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO(b""))

        with patch("reconcile_bootstrap_compatibility.urllib.request.urlopen", side_effect=urlopen) as call, \
             patch("reconcile_bootstrap_compatibility.time.sleep") as sleep:
            with self.assertRaisesRegex(reconciler.ReconcileError, "HTTP 404"):
                reconciler.read_pinned_gateway_version("b" * 40)

        self.assertEqual(call.call_count, 1)
        sleep.assert_not_called()

    def test_release_archive_requires_gateway_child_skill_lock_to_match_pinned_version(self):
        archive, ref = self.make_bootstrap_archive()
        with patch("reconcile_bootstrap_compatibility.read_pinned_gateway_version", return_value="0.3.3"):
            result = reconciler.verify_gateway_child_pin(archive, "0.2.23")
        self.assertEqual(result["gateway_ref"], ref)
        self.assertEqual(result["gateway_version"], "0.3.3")

    def test_invalid_child_pin_is_skipped_not_a_global_discovery_failure(self):
        archive, _ = self.make_bootstrap_archive(version="0.2.22", skill_version="0.3.2", gateway_ref="a0c9a59c003816de20e03106278b654ad3d894e7")
        with patch("reconcile_bootstrap_compatibility.read_pinned_gateway_version", return_value="0.3.2"):
            result = reconciler.qualify_gateway_child_for_release(archive, "0.2.22")
        self.assertIsNone(result)

    def test_release_archive_rejects_consistent_but_outdated_gateway_child(self):
        archive, _ = self.make_bootstrap_archive(skill_version="0.3.2")
        with patch("reconcile_bootstrap_compatibility.read_pinned_gateway_version", return_value="0.3.2"):
            with self.assertRaisesRegex(reconciler.ReconcileError, "below the minimum supported version 0.3.3"):
                reconciler.verify_gateway_child_pin(archive, "0.2.23")

    def test_release_archive_rejects_stale_gateway_skill_lock(self):
        archive, _ = self.make_bootstrap_archive(skill_version="0.2.3")
        with patch("reconcile_bootstrap_compatibility.read_pinned_gateway_version", return_value="0.3.3"):
            with self.assertRaisesRegex(reconciler.ReconcileError, "pinned Gateway VERSION"):
                reconciler.verify_gateway_child_pin(archive, "0.2.23")

    def test_release_archive_rejects_skill_lock_bound_to_different_gateway_ref(self):
        archive, _ = self.make_bootstrap_archive(lock_ref="b" * 40)
        with patch("reconcile_bootstrap_compatibility.read_pinned_gateway_version", return_value="0.3.3"):
            with self.assertRaisesRegex(reconciler.ReconcileError, "locator and Skill lock disagree"):
                reconciler.verify_gateway_child_pin(archive, "0.2.23")

    def test_manual_reconciliation_workflow_exposes_gateway_request_correlation(self):
        workflow = (ROOT / ".github/workflows/bootstrap-release-compatibility.yml").read_text(encoding="utf-8")
        self.assertIn("gateway_request_id", workflow)
        self.assertIn("inputs.gateway_request_id || github.run_id", workflow)
        self.assertIn("reconcile_nonce:", workflow)
        self.assertIn("inputs.reconcile_nonce || 'scheduled'", workflow)
        self.assertIn("workflow_dispatch:", workflow)

    def test_workflow_summary_distinguishes_reconciliation_failure_from_no_update(self):
        workflow = (ROOT / ".github/workflows/bootstrap-release-compatibility.yml").read_text(encoding="utf-8")
        self.assertIn("RECONCILE_OUTCOME: ${{ steps.reconcile.outcome }}", workflow)
        self.assertIn('if [[ "$RECONCILE_OUTCOME" != "success" ]]', workflow)
        self.assertIn("active pins were not changed", workflow)
        self.assertIn("No newer verified Bootstrap stable release required a compatibility update.", workflow)

    def test_release_reconciliation_runs_on_a_fifteen_minute_schedule(self):
        workflow = (ROOT / ".github/workflows/bootstrap-release-compatibility.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertNotIn('23 */6 * * *', workflow)
        self.assertIn("workflow_dispatch:", workflow)

    def test_discover_skips_invalid_superseded_release_and_reports_diagnostic(self):
        releases = [
            {"tag_name": "v1.2.0", "draft": False, "prerelease": False, "published_at": "2026-12-27T00:00:00Z", "assets": [{"name": reconciler.DESCRIPTOR_NAME}]},
            {"tag_name": "v1.2.1", "draft": False, "prerelease": False, "published_at": "2026-12-28T00:00:00Z", "assets": [{"name": reconciler.DESCRIPTOR_NAME}]},
        ]

        class FakeGitHub:
            def pages(self, _path):
                return releases

        def verify(_gh, release):
            if release["tag_name"] == "v1.2.0":
                raise reconciler.ReconcileError("Migration base source digest mismatch")
            return {
                "tag": "v1.2.1",
                "version": "1.2.1",
                "release_commit": "a" * 40,
                "functional_source_commit": "b" * 40,
                "descriptor_sha256": "c" * 64,
            }

        with patch.object(reconciler, "verify_release", side_effect=verify):
            discovered = reconciler.discover(FakeGitHub())

        self.assertEqual([item["version"] for item in discovered], ["1.2.1"])
        self.assertEqual(discovered[-1]["skipped_release_diagnostics"], [{
            "tag": "v1.2.0",
            "version": "1.2.0",
            "error": "Migration base source digest mismatch",
        }])

    def test_discover_records_unqualified_child_release_as_superseded_skip(self):
        releases = [
            {"tag_name": "v1.2.0", "draft": False, "prerelease": False, "published_at": "2026-12-27T00:00:00Z", "assets": [{"name": reconciler.DESCRIPTOR_NAME}]},
            {"tag_name": "v1.2.1", "draft": False, "prerelease": False, "published_at": "2026-12-28T00:00:00Z", "assets": [{"name": reconciler.DESCRIPTOR_NAME}]},
        ]

        class FakeGitHub:
            def pages(self, _path):
                return releases

        def verify(_gh, release):
            if release["tag_name"] == "v1.2.0":
                return None
            return {"tag": "v1.2.1", "version": "1.2.1"}

        with patch.object(reconciler, "verify_release", side_effect=verify):
            discovered = reconciler.discover(FakeGitHub())

        self.assertEqual(discovered[-1]["version"], "1.2.1")
        self.assertIn("did not qualify", discovered[-1]["skipped_release_diagnostics"][0]["error"])

    def test_discover_fails_closed_when_newest_descriptor_release_is_invalid(self):
        releases = [
            {"tag_name": "v1.2.2", "draft": False, "prerelease": False, "published_at": "2026-12-29T00:00:00Z", "assets": [{"name": reconciler.DESCRIPTOR_NAME}]},
            {"tag_name": "v1.2.1", "draft": False, "prerelease": False, "published_at": "2026-12-28T00:00:00Z", "assets": [{"name": reconciler.DESCRIPTOR_NAME}]},
        ]

        class FakeGitHub:
            def pages(self, _path):
                return releases

        def verify(_gh, release):
            if release["tag_name"] == "v1.2.2":
                raise reconciler.ReconcileError("archive digest mismatch")
            return {"tag": "v1.2.1", "version": "1.2.1"}

        with patch.object(reconciler, "verify_release", side_effect=verify):
            with self.assertRaisesRegex(reconciler.ReconcileError, "Newest published descriptor-bearing release v1.2.2"):
                reconciler.discover(FakeGitHub())

    def test_discover_fails_closed_for_unorderable_descriptor_release(self):
        releases = [
            {"tag_name": "v1.2.1", "draft": False, "prerelease": False, "published_at": "2026-12-28T00:00:00Z", "assets": [{"name": reconciler.DESCRIPTOR_NAME}]},
            {"tag_name": "v1.2.x", "draft": False, "prerelease": False, "published_at": "2026-12-28T01:00:00Z", "assets": [{"name": reconciler.DESCRIPTOR_NAME}]},
        ]

        class FakeGitHub:
            def pages(self, _path):
                return releases

        with patch.object(reconciler, "verify_release", return_value={"tag": "v1.2.1", "version": "1.2.1"}):
            with self.assertRaisesRegex(reconciler.ReconcileError, "v1.2.x"):
                reconciler.discover(FakeGitHub())

    def test_discover_does_not_hide_transient_release_download_errors(self):
        releases = [
            {"tag_name": "v1.2.1", "draft": False, "prerelease": False, "published_at": "2026-12-28T00:00:00Z", "assets": [{"name": reconciler.DESCRIPTOR_NAME}]},
        ]

        class FakeGitHub:
            def pages(self, _path):
                return releases

        with patch.object(reconciler, "verify_release", side_effect=urllib.error.URLError("temporary network failure")):
            with self.assertRaises(urllib.error.URLError):
                reconciler.discover(FakeGitHub())

    def test_skipped_release_diagnostics_are_written_to_workflow_summary(self):
        diagnostics = [{
            "tag": "v1.2.0",
            "version": "1.2.0",
            "error": "Migration base source digest mismatch",
        }]
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.md"
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
                reconciler.write_discovery_summary(diagnostics)
            self.assertIn("v1.2.0", summary.read_text(encoding="utf-8"))
            self.assertIn("Migration base source digest mismatch", summary.read_text(encoding="utf-8"))

    def test_semver_is_stable_and_numeric(self):
        self.assertEqual(reconciler.semver("0.2.20"), (0, 2, 20))
        self.assertGreater(reconciler.semver("0.2.23"), reconciler.semver("0.2.9"))
        for invalid in ("v0.2.20", "0.2", "0.2.20-rc.1", "01.2.3"):
            with self.subTest(version=invalid), self.assertRaises(reconciler.ReconcileError):
                reconciler.semver(invalid)

    def test_checksum_parser_requires_one_exact_entry(self):
        sums = "a" * 64 + "  archive.zip\n" + "b" * 64 + "  manifest.json\n"
        self.assertEqual(reconciler.checksum_entry(sums, "archive.zip"), "a" * 64)
        with self.assertRaises(reconciler.ReconcileError):
            reconciler.checksum_entry(sums, "missing.zip")
        with self.assertRaises(reconciler.ReconcileError):
            reconciler.checksum_entry(sums + "c" * 64 + "  archive.zip\n", "archive.zip")

    def test_release_checksums_do_not_require_sha256sums_to_self_reference(self):
        payloads = {
            "descriptor": b"descriptor",
            "manifest": b"release manifest",
            "archive": b"source archive",
            "checksums": b"",
        }
        names = {
            "descriptor": "bootstrap-compatibility.json",
            "manifest": "release-manifest.json",
            "archive": "source.zip",
            "checksums": "SHA256SUMS",
        }
        found = {key: {} for key in payloads}
        payloads["checksums"] = (
            f"{reconciler.sha256(payloads['descriptor'])}  {names['descriptor']}\n"
            f"{reconciler.sha256(payloads['manifest'])}  {names['manifest']}\n"
            f"{reconciler.sha256(payloads['archive'])}  {names['archive']}\n"
        ).encode("utf-8")
        reconciler.verify_release_checksums(found, payloads, names, payloads["checksums"].decode("utf-8"))

        payloads["archive"] = b"tampered archive"
        with self.assertRaisesRegex(reconciler.ReconcileError, "does not match SHA256SUMS"):
            reconciler.verify_release_checksums(found, payloads, names, payloads["checksums"].decode("utf-8"))

    def test_changed_files_compares_rendered_content_to_original_snapshot(self):
        original = {
            "VERSION": "0.3.4\n",
            "docs/catalog.json": "{\n  \"release_version\": \"0.2.20\"\n}\n",
            "unchanged.md": "same\n",
        }
        rendered = {
            "VERSION": "0.3.5\n",
            "docs/catalog.json": "{\n  \"release_version\": \"0.2.23\"\n}\n",
            "unchanged.md": "same\n",
        }
        expected = {
            "VERSION": rendered["VERSION"],
            "docs/catalog.json": rendered["docs/catalog.json"],
        }
        self.assertEqual(reconciler.changed_files(original, rendered), expected)
        self.assertEqual(reconciler.changed_files(rendered, rendered), {})

    def test_generated_compatibility_pr_uses_canonical_branch_and_lowercase_subject(self):
        source = (ROOT / "scripts/reconcile_bootstrap_compatibility.py").read_text(encoding="utf-8")
        self.assertIn('branch = f"fix/issue-{issue_number}"', source)
        self.assertNotIn("issue-{issue_number}-bootstrap-", source)
        self.assertIn('fix(bootstrap): reconcile Bootstrap source pins', source)
        self.assertIn("Do not bump Gateway VERSION or its product release", source)

    def test_generated_compatibility_pr_uses_canonical_branch_and_lowercase_subject(self):
        source = (ROOT / "scripts/reconcile_bootstrap_compatibility.py").read_text(encoding="utf-8")
        self.assertIn('branch = f"fix/issue-{issue_number}"', source)
        self.assertNotIn("issue-{issue_number}-bootstrap-", source)
        self.assertIn('fix(bootstrap): reconcile Bootstrap source pins v', source)
        self.assertIn("Do not bump Gateway VERSION or its product release", source)

    def test_new_descriptor_updates_only_template_update_contract_and_preserves_history(self):
        paths = [
            "gateway/api_contract.py",
            "schemas/gateway-request-v1.schema.json",
            "docs/reference/gateway/github-app-capabilities.json",
            "docs/product/capabilities.md",
            "docs/reference/gateway/bootstrap-branch-enforcement.md",
            "skills/github-agent-gateway/SKILL.md",
            ".github/agent-capabilities.md",
            "tests/test_bootstrap_adoption_contract.py",
            "tests/test_bootstrap_self_adoption.py",
            "tests/test_gateway_api_contract.py",
            "tests/test_gateway_queue.py",
            "VERSION",
            "templates/target-agent-skill.json",
            "CHANGELOG.md",
        ]
        files = {path: (ROOT / path).read_text(encoding="utf-8") for path in paths}
        old_primary = "41b015994c617fd1921d79c96daf1fc04fef08c6"
        baseline_catalog = json.loads(files["docs/reference/gateway/github-app-capabilities.json"])
        baseline_capability = next(item for item in baseline_catalog["capabilities"] if item["id"] == "GH-021")
        baseline_template = baseline_capability["parameters"]["template_update"]
        current_release_version = baseline_template["release_version"]
        current_template_source = baseline_template["preview"]["values"]["source_commit"]
        current_self_source = baseline_capability["parameters"]["self_adoption"]["preview"]["values"]["source_commit"]
        self.assertEqual(baseline_template["gateway_child"], {
            "gateway_version": "0.8.3",
            "gateway_ref": "e2735e19014b2be88633d346fc465056b153a3f2",
        })
        baseline_template["release_version"] = "0.2.23"
        baseline_template["release_tag"] = "v0.2.23"
        baseline_template["release_commit"] = old_primary
        baseline_template["preview"]["values"]["source_commit"] = old_primary
        baseline_template["apply"]["values"]["source_commit"] = old_primary
        baseline_self = baseline_capability["parameters"]["self_adoption"]
        baseline_self["preview"]["values"]["source_commit"] = old_primary
        baseline_self["apply"]["values"]["source_commit"] = old_primary
        baseline_capability["parameters"]["apply"]["branch_enforcement"]["bootstrap_policy_source"]["commit"] = old_primary
        files["docs/reference/gateway/github-app-capabilities.json"] = json.dumps(baseline_catalog, indent=2, ensure_ascii=False) + "\n"
        # Model a v0.2.23 baseline from whichever Bootstrap release is currently pinned.
        # This keeps the reconciliation test valid when the checked-in source advances.
        baseline_text_paths = [
            "gateway/api_contract.py",
            "docs/product/capabilities.md",
            "docs/reference/gateway/bootstrap-branch-enforcement.md",
            "skills/github-agent-gateway/SKILL.md",
            ".github/agent-capabilities.md",
            "tests/test_bootstrap_adoption_contract.py",
            "tests/test_bootstrap_self_adoption.py",
            "tests/test_gateway_api_contract.py",
            "tests/test_gateway_queue.py",
        ]
        for path in baseline_text_paths:
            files[path] = files[path].replace(f"v{current_release_version}", "v0.2.23")
            files[path] = files[path].replace(current_release_version, "0.2.23")
            files[path] = files[path].replace(current_template_source, old_primary)
            files[path] = files[path].replace(current_self_source, old_primary)


        baseline_schema = json.loads(files["schemas/gateway-request-v1.schema.json"])
        baseline_self_schema = next(item for item in baseline_schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.self_adoption")
        for operation in ("preview", "apply"):
            variant = next(item for item in baseline_self_schema["then"]["properties"]["params"]["oneOf"] if item.get("properties", {}).get("operation", {}).get("const") == operation)
            source = variant["properties"]["source_commit"]
            source["const"] = old_primary
            source["default"] = old_primary
            source["description"] = f"Exact immutable Bootstrap v0.2.23 release SHA {old_primary}, selected as the latest published prior source release for this self-adoption candidate."
        baseline_adoption_schema = next(item for item in baseline_schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.adoption")
        for operation in ("preview", "apply"):
            variant = next(item for item in baseline_adoption_schema["then"]["properties"]["params"]["oneOf"] if item.get("properties", {}).get("operation", {}).get("const") == operation)
            source = variant["properties"]["source_commit"]
            source["default"] = old_primary
            source["enum"] = [old_primary, *[sha for sha in source.get("enum", []) if sha != old_primary]]
        files["schemas/gateway-request-v1.schema.json"] = json.dumps(baseline_schema, indent=2) + "\n"

        files["gateway/api_contract.py"] = files["gateway/api_contract.py"].replace(
            "# Latest prior immutable Bootstrap v1.0.14 release used as the source for the next self-adoption candidate.\nBOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT = \"20bbb2863a341c8cf78095afef59fff6f3b9f6b7\"",
            f"# Latest prior immutable Bootstrap v0.2.23 release used as the source for the next self-adoption candidate.\nBOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT = \"{old_primary}\"",
        )
        files["tests/test_bootstrap_self_adoption.py"] = files["tests/test_bootstrap_self_adoption.py"].replace(
            "self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, \"20bbb2863a341c8cf78095afef59fff6f3b9f6b7\")",
            f"self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, \"{old_primary}\")",
        )
        files["tests/test_bootstrap_adoption_contract.py"] = (
            files["tests/test_bootstrap_adoption_contract.py"]
            .replace("self.assertEqual(enforcement[\"bootstrap_policy_source\"][\"commit\"], \"20bbb2863a341c8cf78095afef59fff6f3b9f6b7\")", f"self.assertEqual(enforcement[\"bootstrap_policy_source\"][\"commit\"], \"{old_primary}\")")
            .replace("Bootstrap v1.0.14 Release commit " + chr(96) + "{SELF_SOURCE}" + chr(96), "Bootstrap v0.2.23 Release commit " + chr(96) + "{SELF_SOURCE}" + chr(96))
            .replace("self.assertEqual(SELF_SOURCE, \"20bbb2863a341c8cf78095afef59fff6f3b9f6b7\")", f"self.assertEqual(SELF_SOURCE, \"{old_primary}\")")
            .replace("self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, \"20bbb2863a341c8cf78095afef59fff6f3b9f6b7\")", f"self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, \"{old_primary}\")")
        )
        files["tests/test_gateway_api_contract.py"] = (
            files["tests/test_gateway_api_contract.py"]
            .replace("self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, \"20bbb2863a341c8cf78095afef59fff6f3b9f6b7\")", f"self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, \"{old_primary}\")")
            .replace("source = \"20bbb2863a341c8cf78095afef59fff6f3b9f6b7\"", f"source = \"{old_primary}\"")
            .replace("\"876d8c1164c120be2a3c0fba8c6c67045ab32bc2\",\n            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS", f"\"{old_primary}\",\n            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS")
        )
        tick = chr(96)
        files["docs/product/capabilities.md"] = files["docs/product/capabilities.md"].replace(
            f"source is pinned to the latest prior immutable Bootstrap v1.0.14 Release SHA {tick}20bbb2863a341c8cf78095afef59fff6f3b9f6b7{tick}",
            f"source is pinned to the latest prior immutable Bootstrap v0.2.23 Release SHA {tick}{old_primary}{tick}",
        )
        files[".github/agent-capabilities.md"] = (
            files[".github/agent-capabilities.md"]
            .replace("exact Bootstrap v1.0.14 pattern", "exact Bootstrap v0.2.23 pattern")
            .replace(f"against pinned Bootstrap v1.0.14 commit {tick}20bbb2863a341c8cf78095afef59fff6f3b9f6b7{tick}", f"against pinned Bootstrap v0.2.23 commit {tick}{old_primary}{tick}")
            .replace(f"the self-adoption prior-release source is the latest published Bootstrap v1.0.14 Release commit {tick}20bbb2863a341c8cf78095afef59fff6f3b9f6b7{tick}", f"the self-adoption prior-release source is the latest published Bootstrap v0.2.23 Release commit {tick}{old_primary}{tick}")
            .replace(f"request {tick}source_commit{tick} must equal {tick}BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT{tick} (Bootstrap v1.0.14 Release commit {tick}20bbb2863a341c8cf78095afef59fff6f3b9f6b7{tick})", f"request {tick}source_commit{tick} must equal {tick}BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT{tick} (Bootstrap v0.2.23 Release commit {tick}{old_primary}{tick})")
        )
        files["docs/reference/gateway/bootstrap-branch-enforcement.md"] = (
            files["docs/reference/gateway/bootstrap-branch-enforcement.md"]
            .replace("v1.0.14", "v0.2.23")
            .replace("20bbb2863a341c8cf78095afef59fff6f3b9f6b7", old_primary)
        )
        files["docs/product/capabilities.md"] = (
            files["docs/product/capabilities.md"]
            .replace("Bootstrap v1.0.0", "Bootstrap v0.2.23")
            .replace("Bootstrap component version " + "\x60" + "1.0.0" + "\x60", "Bootstrap component version " + "\x60" + "0.2.23" + "\x60")
            .replace("4aef0587d5adb5b06a1f2405c0f9f803ea65346d", old_primary)
        )
        contract_test, assertion_count = re.subn(
            r'(assertEqual\(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, ")[0-9a-f]{40}("\))',
            rf'\g<1>{old_primary}\g<2>',
            files["tests/test_bootstrap_adoption_contract.py"],
            count=1,
        )
        self.assertEqual(assertion_count, 1)
        files["tests/test_bootstrap_adoption_contract.py"] = contract_test
        files["tests/test_gateway_queue.py"], queue_count = re.subn(
            r'(\\?"source_commit\\?"\s*:\s*\\?")[0-9a-f]{40}(\\?")',
            rf'\g<1>{old_primary}\g<2>',
            files["tests/test_gateway_queue.py"],
            count=1,
        )
        self.assertEqual(queue_count, 1)
        files["VERSION"] = "0.3.5\n"
        original_version = files["VERSION"]
        original_target_skill = files["templates/target-agent-skill.json"]
        original_changelog = files["CHANGELOG.md"]
        # Bootstrap compatibility updates must not publish or version-bump Gateway.
        before_schema = json.loads(files["schemas/gateway-request-v1.schema.json"])
        adoption = next(item for item in before_schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.adoption")
        initial_adoption_preview = next(item for item in adoption["then"]["properties"]["params"]["oneOf"] if item.get("properties", {}).get("operation", {}).get("const") == "preview")
        initial_pin = initial_adoption_preview["properties"]["source_commit"]["const"]
        release = {
            "version": "0.2.25",
            "tag": "v0.2.25",
            "release_commit": "5ee42534d48b3a4ce0ded5daf30e669754735dee",
            "functional_source_commit": "7d5c3fd57d4207b34ccaf002ae3140508101d24c",
            "descriptor_sha256": "1dec069e2274575ea10cb2f51688b8797b531c992f0b0174c4318dedabe718c1",
            "gateway_child": {"gateway_version": "0.4.1", "gateway_ref": "7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a"},
            "manifest_schema_versions": [2],
        }

        rendered = reconciler.render_updates(files, [release])
        self.assertEqual(rendered["VERSION"], original_version)
        catalog = json.loads(rendered["docs/reference/gateway/github-app-capabilities.json"])
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-021")
        template = capability["parameters"]["template_update"]
        self.assertEqual(template["release_version"], "0.2.25")
        self.assertEqual(template["release_commit"], "5ee42534d48b3a4ce0ded5daf30e669754735dee")
        self.assertEqual(template["functional_source_commit"], "7d5c3fd57d4207b34ccaf002ae3140508101d24c")
        self.assertEqual(template["gateway_child"], release["gateway_child"])
        self.assertEqual(template["preview"]["values"]["source_commit"], "5ee42534d48b3a4ce0ded5daf30e669754735dee")
        self.assertEqual(template["apply"]["values"]["source_commit"], "5ee42534d48b3a4ce0ded5daf30e669754735dee")
        self.assertIn(old_primary, template["accepted_source_commits"])
        self_adoption = capability["parameters"]["self_adoption"]
        self.assertEqual(self_adoption["preview"]["values"]["source_commit"], "5ee42534d48b3a4ce0ded5daf30e669754735dee")
        self.assertEqual(self_adoption["apply"]["values"]["source_commit"], "5ee42534d48b3a4ce0ded5daf30e669754735dee")
        self.assertEqual(capability["parameters"]["apply"]["branch_enforcement"]["bootstrap_policy_source"]["commit"], "5ee42534d48b3a4ce0ded5daf30e669754735dee")

        after_schema = json.loads(rendered["schemas/gateway-request-v1.schema.json"])
        after_adoption = next(item for item in after_schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.adoption")
        after_variants = after_adoption["then"]["properties"]["params"]["oneOf"]
        after_initial = next(item for item in after_variants if item.get("properties", {}).get("operation", {}).get("const") == "preview")
        self.assertEqual(after_initial["properties"]["source_commit"]["const"], initial_pin)
        after_self = next(item for item in after_schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.self_adoption")
        for operation in ("preview", "apply"):
            variant = next(item for item in after_self["then"]["properties"]["params"]["oneOf"] if item.get("properties", {}).get("operation", {}).get("const") == operation)
            self.assertEqual(variant["properties"]["source_commit"]["const"], "5ee42534d48b3a4ce0ded5daf30e669754735dee")
            self.assertEqual(variant["properties"]["source_commit"]["default"], "5ee42534d48b3a4ce0ded5daf30e669754735dee")
        for operation in ("template_update_preview", "template_update_apply"):
            variant = next(item for item in after_variants if item.get("properties", {}).get("operation", {}).get("const") == operation)
            self.assertEqual(variant["properties"]["source_commit"]["default"], "5ee42534d48b3a4ce0ded5daf30e669754735dee")
            self.assertIn(old_primary, variant["properties"]["source_commit"]["enum"])
            if operation == "template_update_preview":
                policy = variant["allOf"][0]
                self.assertEqual(
            policy["if"]["properties"]["source_commit"]["not"]["enum"],
            ["5ee42534d48b3a4ce0ded5daf30e669754735dee", "7176bfa1abe557fa8dedac64aa273c56201ea761"],
        )

        code = rendered["gateway/api_contract.py"]
        self.assertIn('BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT = "' + "5ee42534d48b3a4ce0ded5daf30e669754735dee" + '"', code)
        self.assertIn('"' + old_primary + '"', code)
        contract_test = rendered["tests/test_gateway_api_contract.py"]
        self.assertIn('if "Immutable Bootstrap v0.2.25 release commit" in line', contract_test)
        self.assertEqual(rendered["templates/target-agent-skill.json"], original_target_skill)
        self.assertIn("Bootstrap 0.2.25", rendered["skills/github-agent-gateway/SKILL.md"])
        self.assertIn("Bootstrap v0.2.25", rendered[".github/agent-capabilities.md"])
        self.assertIn("Gateway child version `0.4.1`", contract_test)
        self.assertIn("7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a", contract_test)
        self.assertIn("Gateway child v0.4.1 at `7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a`", rendered[".github/agent-capabilities.md"])
        self.assertIn("Gateway child version 0.4.1 at 7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a", rendered["skills/github-agent-gateway/SKILL.md"])
        self.assertIn("Gateway child v0.4.1 at `7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a`", rendered[".github/agent-capabilities.md"])
        self.assertIn("Gateway child version `0.4.1` at `7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a`", rendered["docs/product/capabilities.md"])
        self.assertIn("Gateway child v0.4.1 at 7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a", rendered["gateway/api_contract.py"])
        branch_doc = rendered["docs/reference/gateway/bootstrap-branch-enforcement.md"]
        self.assertIn(f"Bootstrap v0.2.25 release commit {chr(96)}5ee42534d48b3a4ce0ded5daf30e669754735dee{chr(96)}", branch_doc)
        self.assertIn(f"functional source {chr(96)}7d5c3fd57d4207b34ccaf002ae3140508101d24c{chr(96)}", branch_doc)
        self.assertIn(f"Gateway child v0.4.1 at {chr(96)}7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a{chr(96)}", branch_doc)
        self.assertIn(f"previous Bootstrap v0.2.23 release commit {chr(96)}41b015994c617fd1921d79c96daf1fc04fef08c6{chr(96)} remains compatibility-only", branch_doc)
        self.assertIn(
            "self.assertEqual(\n            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,\n            BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT,\n        )",
            rendered["tests/test_gateway_api_contract.py"],
        )
        self.assertIn(
            f'self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, "{release["release_commit"]}")',
            rendered["tests/test_bootstrap_self_adoption.py"],
        )
        self.assertIn(
            f"Bootstrap v{release['version']} Release commit {chr(96)}{{SELF_SOURCE}}{chr(96)}",
            rendered["tests/test_bootstrap_adoption_contract.py"],
        )
        self.assertIn(
            f'BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT = "{release["release_commit"]}"',
            rendered["gateway/api_contract.py"],
        )
        self.assertIn(
            f"source is pinned to the latest prior immutable Bootstrap v{release['version']} Release SHA {chr(96)}{release['release_commit']}{chr(96)}",
            rendered["docs/product/capabilities.md"],
        )
        self.assertIn(
            f"the self-adoption prior-release source is the latest published Bootstrap v{release['version']} Release commit {chr(96)}{release['release_commit']}{chr(96)}",
            rendered[".github/agent-capabilities.md"],
        )
        self.assertIn(
            f"pinned Bootstrap v{release['version']} source",
            rendered["docs/reference/gateway/bootstrap-branch-enforcement.md"],
        )
        self.assertEqual(rendered["CHANGELOG.md"], original_changelog)


    def test_release_without_verified_gateway_child_pin_fails_closed(self):
        paths = [
            "gateway/api_contract.py",
            "schemas/gateway-request-v1.schema.json",
            "docs/reference/gateway/github-app-capabilities.json",
            "docs/product/capabilities.md",
            "skills/github-agent-gateway/SKILL.md",
            ".github/agent-capabilities.md",
            "tests/test_bootstrap_adoption_contract.py",
            "tests/test_gateway_api_contract.py",
            "tests/test_gateway_queue.py",
        ]
        files = {path: (ROOT / path).read_text(encoding="utf-8") for path in paths}
        catalog = json.loads(files["docs/reference/gateway/github-app-capabilities.json"])
        reconciler.find_capability(catalog)["parameters"]["template_update"]["release_version"] = "0.0.0"
        files["docs/reference/gateway/github-app-capabilities.json"] = json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"
        release = {
            "version": "1.0.14",
            "tag": "v1.0.14",
            "release_commit": "5ee42534d48b3a4ce0ded5daf30e669754735dee",
            "functional_source_commit": "7d5c3fd57d4207b34ccaf002ae3140508101d24c",
            "descriptor_sha256": "1dec069e2274575ea10cb2f51688b8797b531c992f0b0174c4318dedabe718c1",
            "manifest_schema_versions": [2],
        }
        malformed = {
            **release,
            "gateway_child": {"gateway_version": "0.4.1", "gateway_ref": "floating-or-malformed-ref"},
        }
        for candidate in (release, malformed):
            with self.subTest(gateway_child=candidate.get("gateway_child")):
                with self.assertRaisesRegex(reconciler.ReconcileError, "qualified Gateway child pin"):
                    reconciler.render_updates(files, [candidate])


    def test_template_update_contract_count_preserves_separate_initial_adoption_source(self):
        content = (ROOT / "tests/test_bootstrap_adoption_contract.py").read_text(encoding="utf-8")
        release = {
            "release_commit": "052716a23467266e4e081dc3482a72f58100dde3",
            "version": "1.0.12",
        }
        updated = reconciler.update_test_contract(
            content,
            release,
            "052716a23467266e4e081dc3482a72f58100dde3",
            [
                "052716a23467266e4e081dc3482a72f58100dde3",
                "ff348abf385b83321c51c683806499839613e701",
                "73cb813f298f8d1a7a72ec80e6c1bf401ac341ff",
            ],
        )
        self.assertIn("schema_text.count(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT), 13)", updated)


    def test_get_bootstrap_file_uses_bootstrap_repository_and_read_token(self):
        requests = []

        class Response:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self, _size=-1):
                return json.dumps({
                    "encoding": "base64",
                    "content": "MS4yLjMK",
                    "sha": "bootstrap-version-sha",
                }).encode("utf-8")

        def capture(request, timeout):
            requests.append(request)
            return Response()

        client = reconciler.GitHub("bootstrap-read-token", "gateway-write-token")
        with patch("reconcile_bootstrap_compatibility.urllib.request.urlopen", side_effect=capture):
            content, sha = client.get_bootstrap_file("VERSION", "a" * 40)

        self.assertEqual(content, "1.2.3\n")
        self.assertEqual(sha, "bootstrap-version-sha")
        self.assertEqual(
            requests[0].full_url,
            f"https://api.github.com/repos/{reconciler.BOOTSTRAP_REPOSITORY}/contents/VERSION?ref={'a' * 40}",
        )
        self.assertEqual(requests[0].get_header("Authorization"), "Bearer bootstrap-read-token")


if __name__ == "__main__":
    unittest.main()
