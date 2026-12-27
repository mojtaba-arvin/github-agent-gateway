from __future__ import annotations

import unittest

from scripts.finalize_gateway_batch import resolve_source_run_identity


class FinalizerSourceRunIdentityTests(unittest.TestCase):
    def test_defaults_to_the_current_batch_apply_run(self):
        self.assertEqual(
            resolve_source_run_identity(None, None, {
                "GITHUB_RUN_ID": "52116432442",
                "GITHUB_RUN_ATTEMPT": "1",
            }),
            (52116432442, 1),
        )

    def test_accepts_an_exact_prior_source_run(self):
        self.assertEqual(
            resolve_source_run_identity(52116432442, 1, {
                "GITHUB_RUN_ID": "52117000000",
                "GITHUB_RUN_ATTEMPT": "2",
            }),
            (52116432442, 1),
        )

    def test_requires_source_run_id_and_attempt_together(self):
        with self.assertRaisesRegex(RuntimeError, "must be supplied together"):
            resolve_source_run_identity(52116432442, None, {
                "GITHUB_RUN_ID": "52117000000",
                "GITHUB_RUN_ATTEMPT": "1",
            })

    def test_rejects_non_integer_and_non_positive_source_identity(self):
        for run_id, attempt in ((True, 1), (52116432442, False), (0, 1), (52116432442, 0)):
            with self.subTest(run_id=run_id, attempt=attempt):
                with self.assertRaises(RuntimeError):
                    resolve_source_run_identity(run_id, attempt, {})

    def test_rejects_invalid_current_run_environment(self):
        with self.assertRaisesRegex(RuntimeError, "current workflow run identity is invalid"):
            resolve_source_run_identity(None, None, {
                "GITHUB_RUN_ID": "not-an-id",
                "GITHUB_RUN_ATTEMPT": "1",
            })


if __name__ == "__main__":
    unittest.main()
