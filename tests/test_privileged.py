from __future__ import annotations

import json
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from gateway.privileged import (
    derive_python_release_facts,
    pypi_registry_state,
    parse_release_request,
    release_preview_digest,
)
from gateway.task import TaskError

SHA = "0123456789abcdef0123456789abcdef01234567"
REQUEST_ID = "request-20261206-0001"
PUBLISH_WORKFLOW = b"name: Publish to PyPI\\ntags:\\n  - \"v*\"\\nid-token: write\\npypa/gh-action-pypi-publish\\n"


def marked(marker: str, payload: str) -> str:
    return marker + "\n" + payload


class PrivilegedSchemaTests(unittest.TestCase):
    def test_release_schema_rejects_unknown_fields(self):
        root = Path(__file__).resolve().parents[1]
        release = json.loads((root / "schemas/release-v1.schema.json").read_text(encoding="utf-8"))
        self.assertFalse(release["additionalProperties"])
        self.assertEqual(release["properties"]["profile"]["const"], "python-pypi")


class ReleaseRequestTests(unittest.TestCase):
    def test_release_request_accepts_only_fixed_profile_and_source_sha(self):
        request = parse_release_request(marked(
            "agent-release:v1",
            json.dumps({"schema_version": 1, "request_id": REQUEST_ID, "ref": SHA, "profile": "python-pypi"}),
        ))
        self.assertEqual(request.ref, SHA)
        self.assertEqual(request.profile, "python-pypi")

    def test_release_request_rejects_caller_selected_tag_version_repo_and_command(self):
        base = {"schema_version": 1, "request_id": REQUEST_ID, "ref": SHA, "profile": "python-pypi"}
        invalid = [
            {**base, "tag": "v99.0.0"},
            {**base, "version": "99.0.0"},
            {**base, "repository": "attacker/repo"},
            {**base, "command": "make release"},
            {**base, "profile": "arbitrary"},
            {**base, "ref": "main"},
        ]
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(TaskError):
                parse_release_request(marked("agent-release:v1", json.dumps(payload)))

    def test_python_pypi_facts_derive_version_tag_and_file_digests(self):
        facts = derive_python_release_facts(
            '[project]\nname = "django-api-versioning"\nversion = "1.5.0"\n',
            "# Changelog\n\n## [1.5.0] - 2026-12-06\n",
            b"version = 1\n",
            PUBLISH_WORKFLOW,
        )
        self.assertEqual(facts.package_name, "django-api-versioning")
        self.assertEqual(facts.version, "1.5.0")
        self.assertEqual(facts.tag, "v1.5.0")
        self.assertEqual(len(facts.changelog_sha256), 64)
        self.assertEqual(len(facts.lock_sha256), 64)
        self.assertEqual(len(facts.publish_workflow_sha256), 64)

    def test_python_pypi_facts_reject_dynamic_or_unlisted_version(self):
        with self.assertRaises(TaskError):
            derive_python_release_facts('[project]\nname="x"\nversion="1.0"\n', "## [1.0]", b"lock", PUBLISH_WORKFLOW)
        with self.assertRaises(TaskError):
            derive_python_release_facts('[project]\nname="x"\nversion="1.0.0"\n', "## [Unreleased]", b"lock", PUBLISH_WORKFLOW)

    def test_pypi_registry_rejects_existing_version_and_downgrade(self):
        class Response:
            def __init__(self, payload=b"{}"):
                self.status = 200
                self.payload = payload
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return self.payload

        with patch("gateway.privileged.urlopen", return_value=Response()):
            with self.assertRaises(TaskError):
                pypi_registry_state("sample-package", "1.2.3")

        not_found = HTTPError("https://pypi.org/pypi/sample-package/1.2.3/json", 404, "missing", {}, None)
        latest_payload = json.dumps({"info": {"version": "1.4.0"}}).encode()
        with patch("gateway.privileged.urlopen", side_effect=[not_found, Response(latest_payload)]):
            self.assertEqual(
                pypi_registry_state("sample-package", "1.5.0"),
                {"status": "not_published", "latest_version": "1.4.0"},
            )

        with patch("gateway.privileged.urlopen", side_effect=[not_found, Response(latest_payload)]):
            with self.assertRaises(TaskError):
                pypi_registry_state("sample-package", "1.3.0")

    def test_release_digest_requires_current_main_registry_absence_and_exact_quality_sha(self):
        request = parse_release_request(marked(
            "agent-release:v1",
            json.dumps({"schema_version": 1, "request_id": REQUEST_ID, "ref": SHA, "profile": "python-pypi"}),
        ))
        facts = derive_python_release_facts(
            '[project]\nname = "django-api-versioning"\nversion = "1.5.0"\n',
            "## [1.5.0] - 2026-12-06\n",
            b"lock",
            PUBLISH_WORKFLOW,
        )
        evidence = {"head_sha": SHA, "conclusion": "success", "run_id": 123, "workflow_id": 456, "check_name": "PR gate", "check_run_id": 789}
        preview = release_preview_digest(
            "owner/repo", "main", SHA, request, facts,
            registry_state={"status": "not_published", "latest_version": "1.4.2"}, quality_evidence=evidence,
        )
        self.assertEqual(len(preview["digest"]), 64)
        with self.assertRaises(TaskError):
            release_preview_digest(
                "owner/repo", "main", "f" * 40, request, facts,
                registry_state={"status": "not_published", "latest_version": "1.4.2"}, quality_evidence=evidence,
            )
        with self.assertRaises(TaskError):
            release_preview_digest(
                "owner/repo", "main", SHA, request, facts,
                registry_state={"status": "published", "latest_version": "1.5.0"}, quality_evidence=evidence,
            )
        with self.assertRaises(TaskError):
            release_preview_digest(
                "owner/repo", "main", SHA, request, facts,
                registry_state={"status": "not_published", "latest_version": "1.4.2"},
                quality_evidence={**evidence, "head_sha": "f" * 40},
            )


if __name__ == "__main__":
    unittest.main()
