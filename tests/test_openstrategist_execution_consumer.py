import unittest

from scripts.consume_openstrategist_execution import (
    ConsumerError,
    execution_records_match,
    find_existing_execution_record,
    select_existing_downstream_run,
    validate_plan,
)


class ConsumerValidationTests(unittest.TestCase):
    def plan(self, disposition="denied"):
        return {
            "schema_version": "1.1",
            "execution_id": "execution:sha256:" + "a" * 64,
            "decision_id": "decision-current",
            "proposal_id": "proposal-current",
            "action": "workflow.dispatch",
            "repository": {
                "id": 1484734686,
                "full_name": "mojtaba-arvin/openstrategist",
                "owner_id": 6056661,
            },
            "actor": {"id": 6056661, "login": "mojtaba-arvin"},
            "base_sha": "b" * 40,
            "disposition": disposition,
            "decision": {"allowed": disposition != "denied", "reason": "measurement_window_expired"},
            "route": "none" if disposition == "denied" else "gateway",
            "gateway_request": None,
            "audit": {"gateway_request_id": "preflight-12345678", "repository_id": 1484734686},
        }

    def test_denied_plan_has_no_route_or_request(self):
        self.assertEqual(validate_plan(self.plan(), None, "preflight-12345678", "b" * 40), "denied")

    def test_denied_plan_without_decision_record_id_is_still_recordable(self):
        plan = self.plan()
        plan["decision_id"] = None
        self.assertEqual(validate_plan(plan, None, "preflight-12345678", "b" * 40), "denied")

    def test_denied_plan_with_request_is_rejected(self):
        plan = self.plan()
        plan["gateway_request"] = {}
        with self.assertRaises(ConsumerError):
            validate_plan(plan, {"request": {}}, "preflight-12345678", "b" * 40)

    def test_wrong_request_id_is_rejected(self):
        with self.assertRaises(ConsumerError):
            validate_plan(self.plan(), None, "other-request-123456", "b" * 40)

    def test_wrong_repository_is_rejected(self):
        plan = self.plan()
        plan["repository"]["id"] = 1
        with self.assertRaises(ConsumerError):
            validate_plan(plan, None, "preflight-12345678", "b" * 40)

    def test_existing_downstream_run_is_reused_without_a_second_dispatch(self):
        run = {
            "path": ".github/workflows/openstrategist-evidence-processing.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": "b" * 40,
            "display_title": "OpenStrategist evidence processing / downstream-12345678 / nonce",
        }
        self.assertEqual(select_existing_downstream_run([run], "downstream-12345678", "b" * 40), run)

    def test_missing_downstream_run_allows_first_dispatch(self):
        self.assertIsNone(select_existing_downstream_run([], "downstream-12345678", "b" * 40))

    def test_reused_downstream_request_id_with_different_sha_fails_closed(self):
        run = {
            "path": ".github/workflows/openstrategist-evidence-processing.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": "c" * 40,
            "display_title": "OpenStrategist evidence processing / downstream-12345678 / nonce",
        }
        with self.assertRaises(ConsumerError):
            select_existing_downstream_run([run], "downstream-12345678", "b" * 40)

    def test_ambiguous_downstream_request_id_fails_closed(self):
        run = {
            "path": ".github/workflows/openstrategist-evidence-processing.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": "b" * 40,
            "display_title": "OpenStrategist evidence processing / downstream-12345678 / nonce",
        }
        with self.assertRaises(ConsumerError):
            select_existing_downstream_run([run, dict(run)], "downstream-12345678", "b" * 40)

    def test_existing_execution_record_is_reused_for_idempotent_readback(self):
        execution_id = "execution:sha256:" + "a" * 64
        existing = {
            "execution_id": execution_id,
            "request_id": "preflight-12345678",
            "disposition": "not_executed",
            "recorded_at": "2026-12-18T05:00:00Z",
            "record_digest": "b" * 64,
        }
        ledger = {"records": [existing]}
        found = find_existing_execution_record(ledger, execution_id)
        expected = dict(existing, recorded_at="2026-12-18T05:10:00Z", record_digest="c" * 64)
        self.assertEqual(found, existing)
        self.assertTrue(execution_records_match(found, expected))

    def test_existing_execution_record_conflict_fails_closed(self):
        execution_id = "execution:sha256:" + "a" * 64
        existing = {"execution_id": execution_id, "disposition": "not_executed"}
        expected = {"execution_id": execution_id, "disposition": "executed"}
        self.assertFalse(execution_records_match(existing, expected))

    def test_duplicate_execution_ids_fail_closed(self):
        execution_id = "execution:sha256:" + "a" * 64
        ledger = {"records": [{"execution_id": execution_id}, {"execution_id": execution_id}]}
        with self.assertRaises(ConsumerError):
            find_existing_execution_record(ledger, execution_id)

    def test_missing_execution_record_returns_none(self):
        self.assertIsNone(find_existing_execution_record({"records": []}, "execution:sha256:" + "a" * 64))


if __name__ == "__main__":
    unittest.main()
