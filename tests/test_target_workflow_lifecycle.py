from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TargetWorkflowLifecycleContractTests(unittest.TestCase):
    def test_apply_publishes_separate_target_marker_only_after_dispatch_result(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("Publish a separate trusted target workflow lifecycle marker", workflow)
        self.assertIn("if: steps.publish-result.outcome == 'success'", workflow)
        self.assertIn('result.get("status") != "dispatched"', workflow)
        self.assertIn('result.get("operation") != "workflow.dispatch"', workflow)
        self.assertIn('"gateway-target-run:v1\\n"', workflow)
        self.assertIn('"request_digest"', workflow)
        self.assertIn('"workflow_id"', workflow)
        self.assertIn('"workflow_path"', workflow)
        self.assertIn('"run_id"', workflow)
        self.assertIn('"target_ref"', workflow)
        self.assertIn('labels[]=gateway-target-run', workflow)

    def test_executor_requires_exact_target_repository_workflow_and_run_identity(self):
        source = (ROOT / "gateway/api_executor.py").read_text(encoding="utf-8")
        self.assertIn('workflow_id = wf.get("id")', source)
        self.assertIn('workflow_path = wf.get("path")', source)
        self.assertIn('r.get("workflow_id") == workflow_id', source)
        self.assertIn('(r.get("repository") or {}).get("full_name", "").casefold()', source)
        self.assertIn('r.get("path", "").split("@", 1)[0] == workflow_path', source)
        self.assertIn('len(candidates) == 1', source)
        self.assertIn('"dispatched_unmatched"', source)

    def test_ambiguous_dispatch_outcomes_are_manual_review_not_success(self):
        source = (ROOT / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('"dispatched_unmatched":"manual_review"', source)
        self.assertIn('"already_dispatched":"manual_review"', source)


if __name__ == "__main__":
    unittest.main()
