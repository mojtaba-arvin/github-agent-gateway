from __future__ import annotations

import json
from pathlib import Path
import unittest

from scripts.build_gateway_batch import build_batch_issue

from gateway.batch_request import (
    BATCH_MARKER,
    BatchRequestError,
    build_batch_body,
    compute_batch_digest,
    parse_batch_body,
)


DEFAULT_BATCH_ID = "gateway-batch-20261227-abcd1234"


def request(request_id: str, repository: str, *, operation: str = "rest.repository.metadata.get", params=None):
    suffix = request_id.split("-")[-1]
    request_id = f"{DEFAULT_BATCH_ID}-{suffix}"
    return {
        "schema_version": 1,
        "request_id": request_id,
        "operation": operation,
        "target": {"repository": repository},
        "params": {} if params is None else params,
    }


def batch_body(subrequests, *, batch_id="gateway-batch-20261227-abcd1234", created_at="2026-12-27T06:00:00Z", worker_count=None, target_concurrency=None, concurrency_profile=None):
    manifest = {
        "schema_version": 1,
        "batch_id": batch_id,
        "created_at": created_at,
        "subrequests": subrequests,
    }
    if worker_count is not None:
        manifest["worker_count"] = worker_count
    if target_concurrency is not None:
        manifest["target_concurrency"] = target_concurrency
    if concurrency_profile is not None:
        manifest["concurrency_profile"] = concurrency_profile
    return build_batch_body(manifest)



def raw_batch_body(subrequests, *, batch_id="gateway-batch-20261227-abcd1234", created_at="2026-12-27T06:00:00Z", worker_count=None, target_concurrency=None, concurrency_profile=None):
    manifest = {
        "schema_version": 1,
        "batch_id": batch_id,
        "created_at": created_at,
        "subrequests": subrequests,
    }
    if worker_count is not None:
        manifest["worker_count"] = worker_count
    if target_concurrency is not None:
        manifest["target_concurrency"] = target_concurrency
    if concurrency_profile is not None:
        manifest["concurrency_profile"] = concurrency_profile
    manifest["manifest_digest"] = compute_batch_digest(manifest)
    return BATCH_MARKER + "\n" + json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

def item(request_data, key):
    suffix = key.split("-")[-1]
    return {"request": request_data, "idempotency_key": f"{DEFAULT_BATCH_ID}:{suffix}"}


class GatewayBatchRequestTests(unittest.TestCase):
    def test_issue_builder_emits_canonical_title_and_digest_bound_body(self):
        title, body = build_batch_issue(
            "gateway-batch-20261227-abcd1234",
            ["mojtaba-arvin/repo-one"],
            "2026-12-27T06:00:00Z",
        )
        self.assertEqual(
            title,
            "[Gateway Batch] gateway-batch-20261227-abcd1234 — 1 read-only requests",
        )
        parsed = parse_batch_body(body)
        self.assertEqual(parsed.manifest_digest, body.split('"manifest_digest":"', 1)[1].split('"', 1)[0])

    def test_worker_count_defaults_to_four_and_five_is_digest_bound(self):
        entries = [item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")]
        self.assertEqual(parse_batch_body(batch_body(entries)).worker_count, 4)
        five_worker_body = batch_body(entries, worker_count=5)
        self.assertEqual(parse_batch_body(five_worker_body).worker_count, 5)
        tampered = json.loads(five_worker_body.split("\n", 1)[1])
        tampered["worker_count"] = 4
        with self.assertRaisesRegex(BatchRequestError, "digest"):
            parse_batch_body(BATCH_MARKER + "\n" + json.dumps(tampered))

        _, built_body = build_batch_issue(
            "gateway-batch-20261227-abcd1234",
            ["mojtaba-arvin/repo-one"],
            "2026-12-27T06:00:00Z",
            worker_count=5,
        )
        self.assertEqual(parse_batch_body(built_body).worker_count, 5)

    def test_target_concurrency_defaults_to_one_and_is_digest_bound(self):
        entries = [item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")]
        self.assertEqual(parse_batch_body(batch_body(entries)).target_concurrency, 1)
        configured = batch_body(entries, worker_count=1, target_concurrency=5)
        parsed = parse_batch_body(configured)
        self.assertEqual(parsed.target_concurrency, 5)
        self.assertEqual(parsed.effective_target_slots, 1)
        tampered = json.loads(configured.split("\\n", 1)[1])
        tampered["target_concurrency"] = 4
        with self.assertRaisesRegex(BatchRequestError, "digest"):
            parse_batch_body(BATCH_MARKER + "\\n" + json.dumps(tampered))
        _, built = build_batch_issue(
            "gateway-batch-20261227-abcd1234",
            ["mojtaba-arvin/repo-one", "mojtaba-arvin/repo-two"],
            "2026-12-27T06:00:00Z",
            worker_count=1,
            target_concurrency=5,
        )
        self.assertEqual(parse_batch_body(built).target_concurrency, 5)
        self.assertEqual(parse_batch_body(built).effective_target_slots, 2)

    def test_target_concurrency_rejects_invalid_values_and_more_than_twenty_slots(self):
        entries = [item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")]
        for value in (True, 0, 6, "5"):
            with self.subTest(target_concurrency=value):
                with self.assertRaisesRegex(BatchRequestError, "target_concurrency"):
                    parse_batch_body(raw_batch_body(entries, target_concurrency=value))
        with self.assertRaisesRegex(BatchRequestError, "must not exceed 20"):
            parse_batch_body(raw_batch_body(entries, worker_count=5, target_concurrency=5))

    def test_concurrency_profile_defaults_to_serial_and_is_digest_bound(self):
        entries = [item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")]
        self.assertEqual(parse_batch_body(batch_body(entries)).concurrency_profile, "serial")
        parallel = batch_body(entries, worker_count=5, concurrency_profile="parallel-experiment")
        parsed = parse_batch_body(parallel)
        self.assertEqual(parsed.concurrency_profile, "parallel-experiment")
        tampered = json.loads(parallel.split("\n", 1)[1])
        tampered["concurrency_profile"] = "serial"
        with self.assertRaisesRegex(BatchRequestError, "digest"):
            parse_batch_body(BATCH_MARKER + "\n" + json.dumps(tampered))
        _, built = build_batch_issue(
            "gateway-batch-20261227-abcd1234",
            ["mojtaba-arvin/repo-one"],
            "2026-12-27T06:00:00Z",
            worker_count=5,
            concurrency_profile="parallel-experiment",
        )
        self.assertEqual(parse_batch_body(built).concurrency_profile, "parallel-experiment")

    def test_concurrency_profile_rejects_unknown_and_non_string_values(self):
        entries = [item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")]
        for value in ("parallel", "production", "", True, 5):
            with self.subTest(concurrency_profile=value):
                with self.assertRaisesRegex(BatchRequestError, "concurrency_profile"):
                    parse_batch_body(raw_batch_body(entries, concurrency_profile=value))

    def test_worker_count_rejects_boolean_and_out_of_bounds_values(self):
        entries = [item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")]
        for value in (True, 0, 6, "5"):
            with self.subTest(worker_count=value):
                with self.assertRaisesRegex(BatchRequestError, "worker_count"):
                    parse_batch_body(raw_batch_body(entries, worker_count=value))

    def test_valid_public_batch_parses_and_groups_distinct_targets(self):
        body = batch_body([
            item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001"),
            item(request("gateway-20261227-0002", "mojtaba-arvin/repo-two"), "idempotency-key-0002"),
        ])
        batch = parse_batch_body(
            body,
            public_repositories={"mojtaba-arvin/repo-one", "mojtaba-arvin/repo-two"},
            require_public_targets=True,
        )
        self.assertEqual(batch.batch_id, "gateway-batch-20261227-abcd1234")
        self.assertEqual(len(batch.subrequests), 2)
        self.assertEqual([group.repository for group in batch.target_groups()], [
            "mojtaba-arvin/repo-one", "mojtaba-arvin/repo-two"
        ])

    def test_twenty_distinct_public_targets_parse_and_group_without_truncation(self):
        repositories = [
            "mojtaba-arvin/phdnews-md",
            "mojtaba-arvin/agent-native",
            "mojtaba-arvin/ghif",
            "mojtaba-arvin/ai-service-marketplace",
            "mojtaba-arvin/health-monitoring-helmet",
            "mojtaba-arvin/resilient-delivery",
            "mojtaba-arvin/video-service",
            "mojtaba-arvin/voxpipe",
            "mojtaba-arvin/openstrategist",
            "mojtaba-arvin/github-repository-bootstrap",
            "mojtaba-arvin/demand-forecast-kit",
            "mojtaba-arvin/android-sim-call-recorder",
            "mojtaba-arvin/ios-sim-call-recorder",
            "mojtaba-arvin/remote-vault-contract",
            "mojtaba-arvin/data-to-decision-copilot",
            "mojtaba-arvin/prefetchguard",
            "mojtaba-arvin/fastfeed",
            "mojtaba-arvin/open-ielts-strategy",
            "mojtaba-arvin/django-api-versioning",
            "mojtaba-arvin/gh-fleet",
        ]
        body = batch_body([
            item(request(f"gateway-20261227-{index:04d}", repository), f"idempotency-key-{index:04d}")
            for index, repository in enumerate(repositories, 1)
        ])
        batch = parse_batch_body(
            body,
            public_repositories=set(repositories),
            require_public_targets=True,
        )
        self.assertEqual(len(batch.subrequests), 20)
        self.assertEqual(len(batch.target_groups()), 20)
        self.assertEqual(
            [group.repository for group in batch.target_groups()],
            repositories,
        )

    def test_repeated_targets_are_grouped_for_sequential_execution(self):
        body = batch_body([
            item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001"),
            item(request("gateway-20261227-0002", "mojtaba-arvin/repo-one"), "idempotency-key-0002"),
        ])
        batch = parse_batch_body(body, public_repositories={"mojtaba-arvin/repo-one"}, require_public_targets=True)
        groups = batch.target_groups()
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0].subrequests), 2)
        self.assertEqual(
            [sub.request.request_id for sub in groups[0].subrequests],
            ["gateway-batch-20261227-abcd1234-0001", "gateway-batch-20261227-abcd1234-0002"],
        )

    def test_target_grouping_is_case_insensitive(self):
        body = batch_body([
            item(request("gateway-20261227-0001", "Mojtaba-Arvin/Repo-One"), "idempotency-key-0001"),
            item(request("gateway-20261227-0002", "mojtaba-arvin/repo-one"), "idempotency-key-0002"),
        ])
        batch = parse_batch_body(body, public_repositories={"mojtaba-arvin/repo-one"}, require_public_targets=True)
        self.assertEqual(len(batch.target_groups()), 1)

    def test_admission_requires_verified_public_repository_inventory(self):
        body = batch_body([item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")])
        with self.assertRaises(BatchRequestError):
            parse_batch_body(body, require_public_targets=True)

    def test_non_public_or_uninstalled_target_fails_closed(self):
        body = batch_body([item(request("gateway-20261227-0001", "mojtaba-arvin/private-repo"), "idempotency-key-0001")])
        with self.assertRaises(BatchRequestError):
            parse_batch_body(body, public_repositories={"mojtaba-arvin/repo-one"}, require_public_targets=True)

    def test_only_read_only_metadata_operation_is_allowed(self):
        body = raw_batch_body([
            item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one", operation="rest.repository.metadata.update"), "idempotency-key-0001")
        ])
        with self.assertRaises(BatchRequestError):
            parse_batch_body(body)

    def test_metadata_operation_rejects_parameters(self):
        body = raw_batch_body([
            item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one", params={"include_private": True}), "idempotency-key-0001")
        ])
        with self.assertRaises(BatchRequestError):
            parse_batch_body(body)

    def test_duplicate_request_ids_are_rejected(self):
        body = raw_batch_body([
            item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001"),
            item(request("gateway-20261227-0001", "mojtaba-arvin/repo-two"), "idempotency-key-0002"),
        ])
        with self.assertRaises(BatchRequestError):
            parse_batch_body(body)

    def test_duplicate_idempotency_keys_are_rejected(self):
        body = raw_batch_body([
            item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001"),
            item(request("gateway-20261227-0002", "mojtaba-arvin/repo-two"), "idempotency-key-0001"),
        ])
        with self.assertRaises(BatchRequestError):
            parse_batch_body(body)

    def test_digest_mismatch_is_rejected(self):
        body = batch_body([item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")])
        data = json.loads(body.split("\n", 1)[1])
        data["subrequests"][0]["request"]["target"]["repository"] = "mojtaba-arvin/repo-two"
        tampered = BATCH_MARKER + "\n" + json.dumps(data)
        with self.assertRaises(BatchRequestError):
            parse_batch_body(tampered)

    def test_duplicate_json_keys_are_rejected(self):
        body = BATCH_MARKER + '\n{"schema_version":1,"schema_version":1}'
        with self.assertRaises(BatchRequestError):
            parse_batch_body(body)

    def test_exact_marker_line_is_required(self):
        body = batch_body([item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")])
        with self.assertRaises(BatchRequestError):
            parse_batch_body(" " + body)

    def test_body_size_is_bounded(self):
        with self.assertRaises(BatchRequestError):
            parse_batch_body(BATCH_MARKER + "\n" + ("x" * 60_001))

    def test_empty_and_oversized_batches_are_rejected(self):
        with self.assertRaises(BatchRequestError):
            parse_batch_body(raw_batch_body([]))
        too_many = [
            item(request(f"gateway-20261227-{index:04d}", f"mojtaba-arvin/repo-{index}"), f"idempotency-key-{index:04d}")
            for index in range(1, 102)
        ]
        with self.assertRaises(BatchRequestError):
            parse_batch_body(raw_batch_body(too_many))

    def test_batch_id_and_timestamp_are_validated(self):
        entry = item(request("gateway-20261227-0001", "mojtaba-arvin/repo-one"), "idempotency-key-0001")
        with self.assertRaises(BatchRequestError):
            parse_batch_body(raw_batch_body([entry], batch_id="not-a-batch-id"))
        with self.assertRaises(BatchRequestError):
            parse_batch_body(raw_batch_body([entry], created_at="2026-12-27T06:00:00"))

    def test_apply_workflow_hard_caps_and_uses_manifest_worker_count(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github" / "workflows" / "gateway-inbox-batch-apply.yml").read_text(encoding="utf-8")
        prepare = (root / "scripts" / "prepare_gateway_batch_apply.py").read_text(encoding="utf-8")
        self.assertIn("max-parallel: 5", workflow)
        self.assertIn("max_workers=admission.batch.worker_count", prepare)

    def test_batch_admission_writer_lock_is_scoped_after_batch_body_filter(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github" / "workflows" / "gateway-inbox-batch-admission.yml").read_text(encoding="utf-8")
        self.assertNotIn("\nconcurrency:\n", workflow)
        self.assertIn(
            "    if: >-\n"
            "      github.event.issue.pull_request == null &&\n"
            "      startsWith(github.event.issue.body, 'gateway-batch:v1')\n"
            "    concurrency:\n"
            "      group: gateway-inbox-state-reconciliation\n"
            "      queue: max\n"
            "      cancel-in-progress: false",
            workflow,
        )

    def test_schema_documents_the_same_read_only_bounds(self):
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "gateway-batch-v1.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        self.assertEqual(schema["properties"]["subrequests"]["maxItems"], 100)
        self.assertEqual(schema["properties"]["worker_count"]["minimum"], 1)
        self.assertEqual(schema["properties"]["worker_count"]["maximum"], 5)
        self.assertNotIn("worker_count", schema["required"])
        self.assertEqual(
            schema["properties"]["subrequests"]["items"]["properties"]["request"]["properties"]["operation"]["const"],
            "rest.repository.metadata.get",
        )


if __name__ == "__main__":
    unittest.main()
