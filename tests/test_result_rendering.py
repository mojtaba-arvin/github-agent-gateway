from __future__ import annotations

import json
import unittest
from pathlib import Path

from gateway.result_rendering import extract_result_json, render_result_json, render_result_summary


ROOT = Path(__file__).resolve().parents[1]


class ResultRenderingTests(unittest.TestCase):
    def result(self):
        return {
            "status": "ok",
            "operation": "bootstrap.adoption",
            "request_id": "private-preview-1",
            "repository": "owner/private-repo",
            "capability_id": "GH-021",
            "data": {
                "destination_base_sha": "a" * 40,
                "plan_digest": "b" * 64,
                "idempotency_key": "private-preview-key",
                "source_commit": "c" * 40,
                "no_writes": True,
                "changed_paths": ["bootstrap-manifest.json"],
                "plan": {
                    "status": "READY",
                    "summary": "Preview is ready",
                    "operation_count": 1,
                    "plan_digest": "b" * 64,
                    "file_decision_summary": {"total": 97, "noops": 97},
                    "gateway_child_validation": {
                        "status": "READY",
                        "mode": "BOOTSTRAP_CHILD",
                        "files": [{"path": "AGENTS.md", "status": "READY"}],
                    },
                    "changed_paths": ["bootstrap-manifest.json"],
                    "conflicts": [],
                    "raw_response_body": "must-not-be-published",
                    "token": "must-not-be-published",
                },
                "raw_response_body": "must-not-be-published",
                "token": "must-not-be-published",
                "source_content": "must-not-be-published",
            },
        }

    def test_private_summary_needs_no_public_artifact_and_omits_sensitive_fields(self):
        rendered = render_result_summary(self.result())
        payload = json.loads(rendered)
        self.assertEqual(payload["data"]["plan_digest"], "b" * 64)
        self.assertEqual(payload["data"]["plan_summary"]["status"], "READY")
        self.assertNotIn("complete_result_artifact", payload)
        self.assertNotIn("must-not-be-published", rendered)
        self.assertNotIn("raw_response_body", rendered)
        self.assertNotIn('"token"', rendered)
        self.assertNotIn("source_content", rendered)

    def test_public_summary_links_the_complete_artifact(self):
        rendered = render_result_summary(
            self.result(),
            artifact_url="https://github.com/example/repo/actions/runs/1/artifacts/2",
            artifact_sha256="d" * 64,
            artifact_size_bytes=1234,
        )
        payload = json.loads(rendered)
        self.assertEqual(payload["complete_result_artifact"]["sha256"], "d" * 64)
        self.assertEqual(payload["complete_result_artifact"]["size_bytes"], 1234)

    def test_public_summary_supports_top_level_payload_only_with_verified_artifact(self):
        result = {
            "status": "ok",
            "operation": "rest.releases.list",
            "request_id": "release-inventory-1",
            "repository": "owner/public-repo",
            "capability_id": "GH-021",
            "items": [{"name": "must-not-be-published"}] * 1000,
        }
        rendered = render_result_summary(
            result,
            artifact_url="https://github.com/example/repo/actions/runs/1/artifacts/2",
            artifact_sha256="d" * 64,
            artifact_size_bytes=98765,
        )
        payload = json.loads(rendered)
        self.assertEqual(payload["data"]["omitted"], True)
        self.assertIn("verified complete result artifact", payload["data"]["reason"])
        self.assertEqual(payload["complete_result_artifact"]["sha256"], "d" * 64)
        self.assertNotIn("must-not-be-published", rendered)
        self.assertNotIn('"items"', rendered)

    def test_non_object_payload_without_artifact_fails_closed(self):
        result = {
            "status": "ok",
            "operation": "rest.releases.list",
            "items": [{"name": "private-release"}],
        }
        with self.assertRaisesRegex(ValueError, "no complete artifact"):
            render_result_summary(result)

    def test_top_level_collection_uses_only_verified_artifact_metadata(self):
        result = [{"name": "must-not-be-published"}] * 1000
        rendered = render_result_summary(
            result,
            artifact_url="https://github.com/example/repo/actions/runs/1/artifacts/2",
            artifact_sha256="e" * 64,
            artifact_size_bytes=825762,
        )
        payload = json.loads(rendered)
        self.assertTrue(payload["data"]["omitted"])
        self.assertEqual(payload["complete_result_artifact"]["sha256"], "e" * 64)
        self.assertEqual(payload["complete_result_artifact"]["size_bytes"], 825762)
        self.assertNotIn("must-not-be-published", rendered)
        self.assertNotIn('"items"', rendered)

    def test_scalar_payload_uses_only_verified_artifact_metadata(self):
        rendered = render_result_summary(
            "large-result",
            artifact_url="https://github.com/example/repo/actions/runs/1/artifacts/3",
            artifact_sha256="f" * 64,
            artifact_size_bytes=825762,
        )
        payload = json.loads(rendered)
        self.assertTrue(payload["data"]["omitted"])
        self.assertEqual(payload["complete_result_artifact"]["size_bytes"], 825762)
        self.assertNotIn("large-result", rendered)

    def test_non_object_payload_rejects_malformed_artifact_url(self):
        with self.assertRaisesRegex(ValueError, "artifact URL is malformed"):
            render_result_summary(
                [{"name": "private-release"}],
                artifact_url="http://example.test/artifact",
                artifact_sha256="e" * 64,
                artifact_size_bytes=123,
            )

    def test_public_summary_rejects_incomplete_artifact_metadata_for_top_level_payload(self):
        result = {"status": "ok", "operation": "rest.releases.list", "items": []}
        with self.assertRaisesRegex(ValueError, "artifact digest is missing"):
            render_result_summary(
                result,
                artifact_url="https://github.com/example/repo/actions/runs/1/artifacts/2",
                artifact_size_bytes=123,
            )

    def test_private_result_summary_is_used_only_when_public_artifact_is_absent(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("TARGET_PRIVATE: ${{ steps.target-visibility.outputs.private_target || 'false' }}", workflow)
        self.assertIn('if os.environ.get("TARGET_PRIVATE") != "true":', workflow)
        self.assertIn("Oversized public Gateway result artifact was not uploaded", workflow)
        self.assertIn("steps.target-visibility.outputs.private_target != 'true'", workflow)

    def test_result_json_is_safe_in_markdown_fenced_block(self):
        payload = self.result()
        payload["data"]["run_url"] = "https://github.com/example/repo/actions/runs/123"
        payload["data"]["markdown_like"] = "[GH-001](https://example.test/a_(b))"
        rendered = render_result_json(payload)
        comment = "gateway-result:v1\n\nJSON result:\n```json\n" + rendered + "\n```"
        self.assertEqual(extract_result_json(comment), payload)
        self.assertIn('"run_url":"https://github.com/example/repo/actions/runs/123"', rendered)
        self.assertIn('"markdown_like":"[GH-001](https://example.test/a_(b))"', rendered)

    def test_primary_and_recovery_publishers_fence_json_to_prevent_github_autolinks(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow.count("JSON result:\\n```json\\n"), 2)
        self.assertIn(' + rendered + "\\n```")', workflow)
        self.assertIn("+rendered+'\\n```\\n\\n'+marker)", workflow)
    def test_result_json_extractor_accepts_legacy_and_rejects_malformed_fences(self):
        payload = {"status": "ok", "data": {"items": [1, 2], "quote": 'a"b\\c'}}
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(extract_result_json("gateway-result:v1\nJSON result:\n" + raw), payload)
        self.assertIsNone(extract_result_json("gateway-result:v1\nJSON result:\n```json\n" + raw))
        self.assertIsNone(extract_result_json("gateway-result:v1\nJSON result:\n```python\n" + raw + "\n```"))

    def test_oversized_full_result_still_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "comment budget"):
            render_result_json(self.result(), max_chars=10)


if __name__ == "__main__":
    unittest.main()
