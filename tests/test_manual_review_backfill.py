import unittest
from unittest.mock import patch

from scripts.plan_gateway_manual_review_backfill import classify_record

class ManualReviewBackfillPlanTests(unittest.TestCase):
    def test_missing_marker_is_never_closed(self):
        result = classify_record(None, [])
        self.assertEqual(result['classification'], 'unparseable_or_missing_marker')

    def test_dry_run_uses_the_same_verified_result_gate_as_reconciler(self):
        from scripts import plan_gateway_manual_review_backfill as planner
        issue = {'number': 55}
        record = {'request_id': 'request-55'}
        with patch.object(planner, 'api', return_value=([issue], {})):
            with patch.object(planner, '_all_pages', return_value=[]):
                with patch.object(planner, '_latest_queue_record', return_value=record):
                    with patch.object(planner, 'verified_result_comments_for_record', return_value=[]) as verify:
                        result = planner.build_plan('token', 'owner/repo')
        verify.assert_called_once()
        self.assertEqual(result['items'][0]['classification'], 'manual_review_unresolved')
    def test_missing_terminal_result_remains_unresolved(self):
        with patch('scripts.plan_gateway_manual_review_backfill.terminal_record', return_value=None):
            result = classify_record({'request_id': 'request-no-result'}, [])
        self.assertEqual(result['classification'], 'manual_review_unresolved')
    def test_awaiting_merge_is_migrated_not_closed(self):
        reconciled = {'status': 'awaiting_merge', 'terminal_status': 'ok',
                      'terminal_result_payload': {'data': {'pull_request_number': 77}},
                      'reason': 'waiting for exact merge and audit'}
        with patch('scripts.plan_gateway_manual_review_backfill.terminal_record', return_value=reconciled):
            result = classify_record({'request_id': 'request-1'}, [])
        self.assertEqual(result['classification'], 'awaiting_merge_migration_candidate')
        self.assertEqual(result['pull_request_number'], 77)
        self.assertNotIn('close_reason', result)

    def test_deterministic_terminal_result_is_only_a_close_candidate(self):
        reconciled = {'status': 'failed', 'terminal_status': 'error',
                      'terminal_result_payload': {'data': {'errors': [{'code': 'COMMIT_IDENTITY_POLICY_REJECTED'}]}}}
        with patch('scripts.plan_gateway_manual_review_backfill.terminal_record', return_value=reconciled):
            with patch('scripts.plan_gateway_manual_review_backfill.close_reason_for_result', return_value='not_planned'):
                result = classify_record({'request_id': 'request-2'}, [])
        self.assertEqual(result['classification'], 'terminal_close_candidate')
        self.assertEqual(result['close_reason'], 'not_planned')

    def test_uncertain_side_effect_remains_unresolved(self):
        reconciled = {'status': 'manual_review', 'terminal_status': 'result_unconfirmed',
                      'reason': 'read-back unavailable'}
        with patch('scripts.plan_gateway_manual_review_backfill.terminal_record', return_value=reconciled):
            result = classify_record({'request_id': 'request-3'}, [])
        self.assertEqual(result['classification'], 'manual_review_unresolved')

    def test_manual_review_workflow_emits_dry_run_before_reconciliation(self):
        from pathlib import Path
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/gateway-inbox-manual-review.yml').read_text()
        self.assertIn('python scripts/plan_gateway_manual_review_backfill.py', workflow)
        self.assertLess(workflow.index('Dry-run legacy manual-review inventory'), workflow.index('Reconcile exact manual-review records'))
if __name__ == '__main__': unittest.main()
