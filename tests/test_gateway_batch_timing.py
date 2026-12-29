from __future__ import annotations

import unittest

from gateway.batch_timing import (
    ADMISSION_WORKFLOW_PATH,
    APPLY_WORKFLOW_PATH,
    BatchTimingError,
    build_stage_timing,
    incomplete_stage_timing,
)
from scripts.verify_gateway_batch_finalization import validate_stage_timing


class BatchStageTimingTests(unittest.TestCase):
    def fixtures(self):
        state = {
            "admitted_at": "2026-12-29T03:35:00Z",
            "gateway_sha": "a" * 40,
            "admission_run_id": 1001,
            "admission_run_attempt": 1,
            "admission_workflow_ref": (
                "mojtaba-arvin/github-agent-gateway/"
                ".github/workflows/gateway-inbox-batch-admission.yml@refs/heads/main"
            ),
            "dispatch_run_id": "2002",
            "dispatch_run_attempt": 1,
        }
        admission_run = {
            "id": 1001,
            "run_attempt": 1,
            "path": ADMISSION_WORKFLOW_PATH,
            "head_branch": "main",
            "head_sha": "a" * 40,
            "created_at": "2026-12-29T03:35:00Z",
            "run_started_at": "2026-12-29T03:37:29Z",
        }
        admission_jobs = [{
            "name": "admit",
            "started_at": "2026-12-29T03:37:29Z",
            "completed_at": "2026-12-29T03:37:48Z",
        }]
        apply_run = {
            "id": 2002,
            "run_attempt": 1,
            "path": APPLY_WORKFLOW_PATH,
            "head_branch": "main",
            "created_at": "2026-12-29T03:37:48Z",
            "run_started_at": "2026-12-29T03:38:04Z",
        }
        apply_jobs = [{
            "name": "Correlate exact run and lease target matrix",
            "started_at": "2026-12-29T03:38:04.629Z",
            "completed_at": "2026-12-29T03:38:14.094Z",
        }]
        worker_times = [
            ("2026-12-29T03:38:23.693Z", "2026-12-29T03:38:30.636Z"),
            ("2026-12-29T03:38:24.462Z", "2026-12-29T03:38:33.086Z"),
            ("2026-12-29T03:38:26.188Z", "2026-12-29T03:38:34.639Z"),
            ("2026-12-29T03:38:40.151Z", "2026-12-29T03:38:54.336Z"),
        ]
        for index, (started, completed) in enumerate(worker_times, start=1):
            apply_jobs.append({
                "name": f"Read target shard {index}",
                "started_at": started,
                "completed_at": completed,
            })
        apply_jobs.append({
            "name": "Reconcile artifacts and freeze batch outcome",
            "started_at": "2026-12-29T03:39:04.000Z",
            "completed_at": None,
        })
        return state, admission_run, admission_jobs, apply_run, apply_jobs

    def build(self, *, state=None, admission_run=None, admission_jobs=None, apply_run=None, apply_jobs=None):
        fixtures = self.fixtures()
        state = fixtures[0] if state is None else state
        admission_run = fixtures[1] if admission_run is None else admission_run
        admission_jobs = fixtures[2] if admission_jobs is None else admission_jobs
        apply_run = fixtures[3] if apply_run is None else apply_run
        apply_jobs = fixtures[4] if apply_jobs is None else apply_jobs
        return build_stage_timing(
            state=state,
            admission_run=admission_run,
            admission_jobs=admission_jobs,
            apply_run=apply_run,
            apply_jobs=apply_jobs,
            finalizer_run=apply_run,
            finalizer_jobs=apply_jobs,
            expected_worker_count=4,
            terminal_state_readback_at="2026-12-29T03:39:14.686Z",
        )

    def test_exact_run_and_job_timestamps_produce_complete_stage_timing(self):
        timing = self.build()
        self.assertTrue(timing["complete"])
        self.assertEqual(timing["admission"]["runner_wait_ms"], 149000)
        self.assertEqual(timing["apply"]["workflow_queue_wait_ms"], 16000)
        self.assertEqual(timing["worker_start_skew_ms"], 16458)
        self.assertEqual(timing["admission_to_terminal_readback_ms"], 254686)
        self.assertEqual(timing["worker_shards"][3]["runner_wait_ms"], 36151)
        self.assertEqual(timing["finalizer"]["runner_wait_after_workers_ms"], 9664)
        self.assertEqual(timing["finalizer"]["duration_to_terminal_readback_ms"], 10686)

    def test_complete_timing_passes_finalization_artifact_validator(self):
        validate_stage_timing(self.build())

    def test_mismatched_admission_attempt_fails_closed(self):
        state, admission_run, admission_jobs, apply_run, apply_jobs = self.fixtures()
        admission_run["run_attempt"] = 2
        with self.assertRaisesRegex(BatchTimingError, "run attempt mismatch"):
            self.build(
                state=state, admission_run=admission_run, admission_jobs=admission_jobs,
                apply_run=apply_run, apply_jobs=apply_jobs,
            )

    def test_wrong_workflow_path_fails_closed(self):
        state, admission_run, admission_jobs, apply_run, apply_jobs = self.fixtures()
        apply_run["path"] = ".github/workflows/unrelated.yml"
        with self.assertRaisesRegex(BatchTimingError, "workflow path mismatch"):
            self.build(
                state=state, admission_run=admission_run, admission_jobs=admission_jobs,
                apply_run=apply_run, apply_jobs=apply_jobs,
            )

    def test_missing_worker_shard_fails_closed(self):
        state, admission_run, admission_jobs, apply_run, apply_jobs = self.fixtures()
        apply_jobs[:] = [job for job in apply_jobs if job["name"] != "Read target shard 4"]
        with self.assertRaisesRegex(BatchTimingError, "inventory is incomplete"):
            self.build(
                state=state, admission_run=admission_run, admission_jobs=admission_jobs,
                apply_run=apply_run, apply_jobs=apply_jobs,
            )

    def test_out_of_order_finalizer_fails_closed(self):
        state, admission_run, admission_jobs, apply_run, apply_jobs = self.fixtures()
        apply_jobs[-1]["started_at"] = "2026-12-29T03:38:50Z"
        with self.assertRaisesRegex(BatchTimingError, "out of order"):
            self.build(
                state=state, admission_run=admission_run, admission_jobs=admission_jobs,
                apply_run=apply_run, apply_jobs=apply_jobs,
            )

    def test_incomplete_timing_never_substitutes_zero_for_missing_values(self):
        timing = incomplete_stage_timing("ADMISSION_RUN_ID_UNAVAILABLE")
        self.assertFalse(timing["complete"])
        self.assertEqual(timing["reasons"], ["ADMISSION_RUN_ID_UNAVAILABLE"])
        self.assertIsNone(timing["admission_to_terminal_readback_ms"])
        self.assertIsNone(timing["worker_start_skew_ms"])
        self.assertIsNone(timing["admission"])
        self.assertIsNone(timing["apply"])
        self.assertIsNone(timing["finalizer"])
        self.assertEqual(timing["worker_shards"], [])


if __name__ == "__main__":
    unittest.main()
