from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from gateway.operation_recovery import (
    RecoveryJournalError,
    append_checkpoint,
    build_recovery_from_mutation_journal,
    build_step_plan,
    checkpoint_record,
    load_checkpoints,
    recovery_decisions,
)

IDENTITY = {
    "request_id": "gateway-recovery-test",
    "request_digest": "a" * 64,
    "repository": "owner/target",
    "operation": "workflow.dispatch",
}
STEPS = [
    {"key": "create_branch", "depends_on": [], "replay_policy": "never"},
    {"key": "create_pull_request", "depends_on": ["create_branch"], "replay_policy": "never"},
    {"key": "enable_policy", "depends_on": ["create_pull_request"], "replay_policy": "idempotent"},
]


class DurableOperationRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.plan = build_step_plan(IDENTITY, STEPS)

    def test_step_ids_are_stable_and_bound_to_immutable_request_identity(self):
        self.assertEqual(self.plan, build_step_plan(dict(IDENTITY), STEPS))
        changed = dict(IDENTITY, request_digest="b" * 64)
        self.assertNotEqual(
            self.plan["steps"][0]["step_id"],
            build_step_plan(changed, STEPS)["steps"][0]["step_id"],
        )

    def test_plan_rejects_cycles_unknown_dependencies_and_duplicate_keys(self):
        with self.assertRaises(RecoveryJournalError):
            build_step_plan(IDENTITY, [{"key": "a", "depends_on": ["missing"]}])
        with self.assertRaises(RecoveryJournalError):
            build_step_plan(IDENTITY, [
                {"key": "a", "depends_on": ["b"]},
                {"key": "b", "depends_on": ["a"]},
            ])
        with self.assertRaises(RecoveryJournalError):
            build_step_plan(IDENTITY, [{"key": "a"}, {"key": "a"}])

    def test_clean_operation_starts_with_first_step_only(self):
        result = recovery_decisions(self.plan, [])
        self.assertEqual([item["action"] for item in result["decisions"]],
                         ["execute", "blocked_dependency", "blocked_dependency"])
        self.assertFalse(result["automatic_replay_authorized"])

    def test_verified_checkpoint_resumes_at_next_dependent_step(self):
        first = checkpoint_record(self.plan, "create_branch", "step_verified", evidence_sha256="c" * 64)
        result = recovery_decisions(self.plan, [first])
        self.assertEqual([item["action"] for item in result["decisions"]],
                         ["already_verified", "execute", "blocked_dependency"])

    def test_accepted_or_started_without_verification_requires_readback_not_replay(self):
        started = checkpoint_record(self.plan, "create_branch", "step_started")
        result = recovery_decisions(self.plan, [started])
        self.assertEqual([item["action"] for item in result["decisions"]],
                         ["verify_before_continue", "blocked_dependency", "blocked_dependency"])
        self.assertFalse(result["automatic_replay_authorized"])

    def test_ambiguous_and_rejected_steps_stop_the_chain(self):
        ambiguous = checkpoint_record(self.plan, "create_branch", "step_ambiguous")
        rejected = checkpoint_record(self.plan, "create_branch", "step_rejected")
        self.assertEqual(recovery_decisions(self.plan, [ambiguous])["decisions"][0]["action"],
                         "verify_before_continue")
        self.assertEqual(recovery_decisions(self.plan, [rejected])["decisions"][0]["action"],
                         "stop_owner_reconciliation")

    def test_ambiguous_checkpoint_can_be_resolved_by_semantic_readback(self):
        ambiguous = checkpoint_record(self.plan, "create_branch", "step_ambiguous")
        verified = checkpoint_record(
            self.plan, "create_branch", "step_verified", evidence_sha256="b" * 64
        )
        result = recovery_decisions(self.plan, [ambiguous, verified])
        self.assertEqual(result["decisions"][0]["action"], "already_verified")
        self.assertFalse(result["automatic_replay_authorized"])

    def test_verified_checkpoint_requires_semantic_readback_digest(self):
        with self.assertRaises(RecoveryJournalError):
            checkpoint_record(self.plan, "create_branch", "step_verified")
        forged = checkpoint_record(self.plan, "create_branch", "step_started")
        forged["event"] = "step_verified"
        with self.assertRaises(RecoveryJournalError):
            recovery_decisions(self.plan, [forged])

    def test_checkpoint_round_trip_is_append_only_and_identity_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.jsonl"
            started = checkpoint_record(self.plan, "create_branch", "step_started")
            verified = checkpoint_record(self.plan, "create_branch", "step_verified", evidence_sha256="d" * 64)
            append_checkpoint(path, started)
            append_checkpoint(path, verified)
            records = load_checkpoints(path, self.plan)
            self.assertEqual([record["event"] for record in records],
                             ["step_started", "step_verified"])
            self.assertEqual(recovery_decisions(self.plan, records)["decisions"][0]["action"],
                             "already_verified")
            self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 2)

    def test_corrupt_or_cross_request_journal_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoints.jsonl"
            path.write_text("{bad json}\n", encoding="utf-8")
            with self.assertRaises(RecoveryJournalError):
                load_checkpoints(path, self.plan)
            other = build_step_plan(dict(IDENTITY, request_id="other"), STEPS)
            path.write_text(json.dumps(checkpoint_record(other, "create_branch", "step_started")) + "\n",
                            encoding="utf-8")
            with self.assertRaises(RecoveryJournalError):
                load_checkpoints(path, self.plan)

    def test_mutation_journal_requires_semantic_verification_before_resume(self):
        def event(name, outcome="in_flight"):
            mutation = {
                "sequence": 1,
                "request_sha256": "9" * 64,
                "method": "POST",
                "path": "/repos/owner/target/issues",
                "outcome": outcome,
            }
            return {"schema_version": 1, "event": name, **IDENTITY, "mutation": mutation}

        result = build_recovery_from_mutation_journal(
            IDENTITY,
            [
                event("mutation_started"),
                event("mutation_finished", "accepted"),
                event("readback_recorded", "accepted"),
            ],
        )
        self.assertEqual(result["recovery"]["decisions"][0]["action"], "verify_before_continue")
        self.assertFalse(result["recovery"]["automatic_replay_authorized"])

    def test_semantic_verified_mutation_journal_becomes_verified_checkpoint(self):
        base = {
            "sequence": 1,
            "request_sha256": "7" * 64,
            "method": "POST",
            "path": "/repos/owner/target/labels",
            "outcome": "in_flight",
            "readbacks": [],
        }
        readback_path = "/repos/owner/target/labels/release"
        started = dict(base)
        finished = dict(base, outcome="accepted", accepted=True)
        observed = dict(
            base, outcome="accepted", accepted=True,
            readbacks=[{
                "method": "GET", "path": readback_path, "http_status": 200,
                "observation": "read", "response_sha256": "6" * 64,
            }],
        )
        verified = dict(
            observed,
            semantic_verification={
                "readback_path": readback_path,
                "fields": ["name", "color"],
                "projection_sha256": "5" * 64,
            },
        )
        def record(event, mutation):
            return {"schema_version": 1, "event": event, **IDENTITY, "mutation": mutation}
        result = build_recovery_from_mutation_journal(
            IDENTITY,
            [
                record("mutation_started", started),
                record("mutation_finished", finished),
                record("readback_recorded", observed),
                record("semantic_verified", verified),
            ],
        )
        self.assertEqual(result["recovery"]["decisions"][0]["action"], "already_verified")
        self.assertTrue(result["recovery"]["decisions"][0]["step_key"].startswith("mutation-01-"))
        self.assertFalse(result["recovery"]["automatic_replay_authorized"])

    def test_rejected_mutation_stops_and_empty_or_mismatched_journals_fail_closed(self):
        def event(name, outcome="in_flight", identity=IDENTITY):
            mutation = {
                "sequence": 1,
                "request_sha256": "8" * 64,
                "method": "PATCH",
                "path": "/repos/owner/target",
                "outcome": outcome,
            }
            return {"schema_version": 1, "event": name, **identity, "mutation": mutation}

        rejected = build_recovery_from_mutation_journal(
            IDENTITY,
            [event("mutation_started"), event("mutation_finished", "rejected")],
        )
        self.assertEqual(rejected["recovery"]["decisions"][0]["action"], "stop_owner_reconciliation")
        with self.assertRaises(RecoveryJournalError):
            build_recovery_from_mutation_journal(IDENTITY, [])
        with self.assertRaises(RecoveryJournalError):
            build_recovery_from_mutation_journal(
                IDENTITY,
                [event("mutation_started", identity=dict(IDENTITY, request_id="other"))],
            )

    def test_verified_step_cannot_skip_unverified_dependencies(self):
        third = checkpoint_record(self.plan, "enable_policy", "step_verified", evidence_sha256="e" * 64)
        with self.assertRaises(RecoveryJournalError):
            recovery_decisions(self.plan, [third])

    def test_checkpoint_transition_cannot_reopen_verified_or_rejected_step(self):
        started = checkpoint_record(self.plan, "create_branch", "step_started")
        verified = checkpoint_record(self.plan, "create_branch", "step_verified", evidence_sha256="f" * 64)
        restarted = checkpoint_record(self.plan, "create_branch", "step_started")
        with self.assertRaises(RecoveryJournalError):
            recovery_decisions(self.plan, [started, verified, restarted])
        rejected = checkpoint_record(self.plan, "create_branch", "step_rejected")
        with self.assertRaises(RecoveryJournalError):
            recovery_decisions(self.plan, [started, rejected, verified])


if __name__ == "__main__":
    unittest.main()
