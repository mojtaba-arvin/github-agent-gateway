from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts/consume_openstrategist_target_execution.py"
SPEC = importlib.util.spec_from_file_location("target_execution_consumer", SCRIPT_PATH)
consumer = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(consumer)


def make_plan(action: str = "pull_request.create") -> dict:
    bounds = {
        "max_files_per_pr": 2,
        "max_lines_per_pr": 100,
        "max_changes_per_cycle": 1,
        "max_prs_per_cycle": 1,
        "max_prs_per_project": 1,
        "max_concurrent_projects": 1,
        "auto_merge_after_checks": True,
        "require_all_checks_success": True,
        "require_review_threads_resolved": True,
        "allowed_paths": ["README.md", "docs/**"],
        "prohibited_operations": ["workflow changes", "secret changes", "policy changes"],
        "stop_conditions": ["required check failure", "scope mismatch"],
    }
    target_action = {
        "type": action,
    }
    if action == "pull_request.create":
        target_action.update({
            "title": "docs: update project instructions",
            "body": "Update the project documentation.",
            "branch_type": "feat",
            "branch_slug": "update-project-docs",
            "branch_policy_ref": "docs/governance/branch-and-commit-policy.md",
            "branch_policy_sha256": "b" * 64,
            "linked_issue": {
                "number": 17,
                "id": 170017,
                "expected_title": "Document the project workflow",
                "expected_labels": ["project:project-test"],
                "project_marker": "project-test",
            },
            "files": [{"path": "README.md", "content": "# Project\n\nUpdated.\n"}],
        })
    else:
        target_action.update({
            "issue_number": 17,
            "issue_id": 170017,
            "expected_title": "Document the project workflow",
            "expected_labels": ["project:project-test"],
            "state_reason": "completed",
            "project_marker": "project-test",
        })
    return {
        "schema_version": "1.2",
        "execution_id": "execution:sha256:" + "a" * 64,
        "project_id": "project-test",
        "proposal_id": "proposal-test",
        "proposal_version": 1,
        "proposal_ref": "data/proposals/proposal-test.json",
        "proposal_sha256": "c" * 64,
        "selected_option_id": "option-1",
        "decision_id": "decision-test",
        "decision_record_ref": "data/decision-records/decision-test.json",
        "decision_record_sha256": "d" * 64,
        "measurement_contract_ref": "data/projects/registry.json#project-test/contract-test",
        "measurement_contract_sha256": "e" * 64,
        "case_record_ref": "data/cases/case-test.json",
        "case_record_sha256": "f" * 64,
        "evidence_ledger_ref": "data/evidence-ledger/ledger.json",
        "evidence_ledger_digest": "1" * 64,
        "execution_ledger_ref": "data/executions/ledger.json",
        "execution_ledger_digest": "4" * 64,
        "input_evidence_ids": ["evidence-1"],
        "hypothesis_ids": ["hypothesis-1"],
        "policy_id": "openstrategist-owner-portfolio-gate1",
        "policy_version": "1.2",
        "actor": {"id": 6056661, "login": "mojtaba-arvin"},
        "target_repository": {
            "id": 123456,
            "owner_id": 6056661,
            "full_name": "mojtaba-arvin/project-test",
            "visibility": "public",
            "default_branch": "main",
            "default_branch_sha": "2" * 40,
        },
        "action": action,
        "action_class": "maintenance" if action == "pull_request.create" else "stop_continue",
        "target_action": target_action,
        "preflight_request_id": "preflight-12345678",
        "gateway_request_id": "gateway-12345678",
        "gateway_request": {
            "schema_version": 1,
            "request_id": "gateway-12345678",
            "operation": "workflow.dispatch",
            "target": {"repository": "mojtaba-arvin/github-agent-gateway"},
            "params": {
                "workflow": ".github/workflows/openstrategist-target-execution-consumer.yml",
                "ref": "main",
                "request_id_input": "gateway_request_id",
                "source_issue_number_input": "gateway_source_issue_number",
                "actor_id_input": "gateway_requester_id",
                "actor_login_input": "gateway_requester_login",
                "idempotency_key": "gateway-12345678",
                "inputs": {
                    "preflight_run_id": "123456",
                    "expected_preflight_request_id": "preflight-12345678",
                },
            },
        },
        "source_sha": "3" * 40,
        "base_sha": "2" * 40,
        "idempotency_key": "idempotency-key-for-project-test-0001",
        "decision": {"allowed": True, "reason": "owner_delegated_p3"},
        "execution_bounds": bounds,
    }


class TargetExecutionPlanSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads((ROOT / "schemas/openstrategist-target-execution-plan-v1.2.schema.json").read_text())

    def errors(self, plan):
        return list(Draft202012Validator(self.schema).iter_errors(plan))

    def test_valid_pull_request_plan_matches_schema(self):
        self.assertEqual([], self.errors(make_plan()))

    def test_valid_issue_close_plan_matches_schema(self):
        self.assertEqual([], self.errors(make_plan("issue.close")))

    def test_pull_request_requires_linked_issue_and_branch_policy(self):
        plan = make_plan()
        del plan["target_action"]["linked_issue"]
        self.assertTrue(self.errors(plan))

    def test_gateway_request_requires_exact_requester_input_bindings(self):
        plan = make_plan()
        del plan["gateway_request"]["params"]["actor_id_input"]
        self.assertTrue(self.errors(plan))

    def test_plan_rejects_non_owner_actor(self):
        plan = make_plan()
        plan["actor"]["id"] = 123
        self.assertTrue(self.errors(plan))


class TargetExecutionValidationTests(unittest.TestCase):
    def setUp(self):
        self.plan = make_plan()
        self.decision = {
            "allowed_action_class": "maintenance",
            "execution_bounds": self.plan["execution_bounds"],
        }
        self.delegation = {
            "allowed_action_classes": ["maintenance", "stop_continue"],
            "max_files_per_pr": 2,
            "max_lines_per_pr": 100,
            "max_changes_per_cycle": 1,
            "max_prs_per_cycle": 1,
            "max_prs_per_project": 1,
            "max_concurrent_projects": 1,
            "auto_merge_after_checks": True,
            "require_all_checks_success": True,
            "require_review_threads_resolved": True,
            "direct_main_write_allowed": False,
            "prohibited": ["workflow changes", "secret changes", "policy changes"],
        }

    def test_allowed_pr_payload_passes_bounds(self):
        consumer.validate_action_payload(self.plan, self.decision, self.delegation)

    def test_workflow_file_is_always_denied(self):
        self.plan["target_action"]["files"][0]["path"] = ".github/workflows/release.yml"
        with self.assertRaises(consumer.ConsumerError):
            consumer.validate_action_payload(self.plan, self.decision, self.delegation)

    def test_file_outside_decision_allowlist_is_rejected(self):
        self.plan["target_action"]["files"][0]["path"] = "src/app.py"
        with self.assertRaises(consumer.ConsumerError):
            consumer.validate_action_payload(self.plan, self.decision, self.delegation)

    def test_pr_line_limit_is_enforced(self):
        self.plan["target_action"]["files"][0]["content"] = "x\n" * 101
        with self.assertRaises(consumer.ConsumerError):
            consumer.validate_action_payload(self.plan, self.decision, self.delegation)

    def test_decision_cannot_expand_delegated_bounds(self):
        self.plan["execution_bounds"]["max_files_per_pr"] = 3
        self.decision["execution_bounds"] = self.plan["execution_bounds"]
        with self.assertRaises(consumer.ConsumerError):
            consumer.validate_action_payload(self.plan, self.decision, self.delegation)

    def test_direct_main_write_must_remain_disabled(self):
        self.delegation["direct_main_write_allowed"] = True
        with self.assertRaises(consumer.ConsumerError):
            consumer.validate_action_payload(self.plan, self.decision, self.delegation)

    def test_issue_close_requires_project_marker(self):
        plan = make_plan("issue.close")
        plan["target_action"]["project_marker"] = "project-other"
        decision = {"allowed_action_class": "stop_continue", "execution_bounds": plan["execution_bounds"]}
        delegation = dict(self.delegation, allowed_action_classes=["stop_continue"])
        with self.assertRaises(consumer.ConsumerError):
            consumer.validate_action_payload(plan, decision, delegation)

    def test_data_path_traversal_is_rejected(self):
        for path in ("data/../secrets.json", "data/../../outside.json"):
            with self.subTest(path=path):
                with self.assertRaises(consumer.ConsumerError):
                    consumer.safe_data_path(ROOT, path)

    def test_data_root_symlink_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as root_dir, tempfile.TemporaryDirectory() as outside_dir:
            root = Path(root_dir)
            (root / "data").symlink_to(outside_dir, target_is_directory=True)
            with self.assertRaises(consumer.ConsumerError):
                consumer.safe_data_path(root, "data/secret.json")


    def test_schema_dependency_is_pinned_and_installed_in_ci_and_consumer(self):
        root = Path(__file__).resolve().parents[1]
        requirements = (root / "requirements-target-execution.txt").read_text(encoding="utf-8")
        self.assertIn("jsonschema==4.23.0", requirements)
        policy = (root / ".github/workflows/policy.yml").read_text(encoding="utf-8")
        consumer = (root / ".github/workflows/openstrategist-target-execution-consumer.yml").read_text(encoding="utf-8")
        self.assertIn("requirements-target-execution.txt", policy)
        self.assertIn("requirements-target-execution.txt", consumer)

    def test_target_pr_token_can_read_linked_issue_without_issue_write(self):
        workflow = (ROOT / ".github/workflows/openstrategist-target-execution-consumer.yml").read_text(encoding="utf-8")
        pr_token = workflow.split("id: target-pr-token", 1)[1].split("      - name: Mint least-privilege target token for issue close", 1)[0]
        self.assertIn("permission-issues: read", pr_token)
        self.assertIn("permission-pull-requests: write", pr_token)
        self.assertNotIn("permission-issues: write", pr_token)

    def test_maintainer_approval_is_not_fabricated_for_delegated_execution(self):
        case = {"p3": {}, "owner_delegated_execution": {}, "maintainer_approved_change": {}}
        plan = make_plan("issue.close")
        record = {"execution_id": plan["execution_id"]}
        target_result = {
            "status": "completed", "action": "issue.update", "target_repo_write_performed": True,
            "event_type": "issue_state_change", "event_at": "2026-12-25T12:00:00Z",
            "checks_passed": True, "stop_or_rollback_status": "completed",
        }
        updated = consumer.update_case_record(case, plan, record, target_result)
        self.assertTrue(updated["owner_delegated_execution"]["target_repo_write_performed"])
        self.assertEqual("not_observed", updated["maintainer_approved_change"]["status"])
        self.assertFalse(updated["maintainer_approved_change"]["target_repo_write_performed"])
        self.assertEqual("none", updated["maintainer_approved_change"]["event_type"])


if __name__ == "__main__":
    unittest.main()
