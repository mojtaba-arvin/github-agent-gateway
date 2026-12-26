import json
import unittest

from scripts.gateway_request_validation import (
    GatewayRequestValidationError,
    validate_source_issue_state,
)


REQUEST_ID = "consumer-request-12345678"
REPOSITORY = "mojtaba-arvin/github-agent-gateway"
WORKFLOW = ".github/workflows/openstrategist-execution-consumer.yml"
REF = "main"
RUN_ID = 52000569383


def make_issue(state="closed", state_reason="completed"):
    issue = {
        "number": 17600,
        "state": state,
        "state_reason": state_reason,
        "user": {"id": 6056661, "login": "mojtaba-arvin"},
        "body": "gateway-request:v1\n{}",
    }
    return issue


def make_result(**overrides):
    data = {
        "request_id": REQUEST_ID,
        "repository": REPOSITORY,
        "workflow_path": WORKFLOW,
        "target_ref": REF,
        "run_id": RUN_ID,
        "status": "queued",
        "conclusion": None,
        "target_workflow": {"status": "queued", "conclusion": None},
    }
    result = {
        "status": "dispatched",
        "operation": "workflow.dispatch",
        "request_id": REQUEST_ID,
        "repository": REPOSITORY,
        "data": data,
        "mutation_evidence": [
            {
                "accepted": True,
                "method": "POST",
                "http_status": 200,
                "path": (
                    "/repos/mojtaba-arvin/github-agent-gateway/actions/workflows/"
                    ".github%2Fworkflows%2Fopenstrategist-execution-consumer.yml/dispatches"
                ),
                "readbacks": [
                    {
                        "method": "GET",
                        "http_status": 200,
                        "path": f"/repos/{REPOSITORY}/actions/runs/{RUN_ID}",
                    }
                ],
            }
        ],
    }
    for key, value in overrides.items():
        if key == "data":
            result["data"].update(value)
        else:
            result[key] = value
    return result


def make_comment(result=None, *, author_id=41898282, author_login="github-actions[bot]", body=None):
    if body is None:
        body = "gateway-result:v1\n\nJSON result:\n" + json.dumps(
            result if result is not None else make_result()
        )
    return {
        "user": {"id": author_id, "login": author_login},
        "body": body,
    }


def validate(issue, comments):
    return validate_source_issue_state(
        issue,
        comments,
        expected_request_id=REQUEST_ID,
        expected_repository=REPOSITORY,
        expected_workflow=WORKFLOW,
        expected_ref=REF,
    )


class GatewayConsumerSourceIssueTests(unittest.TestCase):
    def test_open_owner_request_is_accepted_without_result_comment(self):
        self.assertEqual(validate(make_issue(state="open", state_reason=None), []), "open")

    def test_closed_issue_with_exact_dispatched_result_and_readback_is_accepted(self):
        self.assertEqual(
            validate(make_issue(), [make_comment(make_result())]),
            "closed_after_verified_dispatch",
        )

    def test_completed_successful_target_run_is_accepted(self):
        result = make_result(
            data={
                "status": "completed",
                "conclusion": "success",
                "target_workflow": {"status": "completed", "conclusion": "success"},
            }
        )
        self.assertEqual(
            validate(make_issue(), [make_comment(result)]),
            "closed_after_verified_dispatch",
        )

    def test_closed_issue_without_gateway_result_is_rejected(self):
        with self.assertRaisesRegex(GatewayRequestValidationError, "lacks a matching"):
            validate(make_issue(), [])

    def test_closed_issue_with_malformed_result_json_is_rejected(self):
        with self.assertRaises(GatewayRequestValidationError):
            validate(make_issue(), [make_comment(body="gateway-result:v1\n\nJSON result:\n{")])

    def test_result_from_untrusted_comment_author_is_rejected(self):
        with self.assertRaises(GatewayRequestValidationError):
            validate(
                make_issue(),
                [make_comment(make_result(), author_id=6056661, author_login="mojtaba-arvin")],
            )

    def test_mismatched_request_id_is_rejected(self):
        result = make_result(request_id="different-request-12345678")
        with self.assertRaises(GatewayRequestValidationError):
            validate(make_issue(), [make_comment(result)])

    def test_mismatched_repository_workflow_or_ref_is_rejected(self):
        variants = [
            make_result(repository="someone-else/repository"),
            make_result(data={"repository": "someone-else/repository"}),
            make_result(data={"workflow_path": ".github/workflows/other.yml"}),
            make_result(data={"target_ref": "release"}),
        ]
        for result in variants:
            with self.subTest(result=result):
                with self.assertRaises(GatewayRequestValidationError):
                    validate(make_issue(), [make_comment(result)])

    def test_target_failed_dispatch_is_rejected_even_when_api_dispatch_was_accepted(self):
        result = make_result(
            data={
                "status": "target_failed",
                "conclusion": "failure",
                "target_workflow": {"status": "target_failed", "conclusion": "failure"},
            }
        )
        with self.assertRaises(GatewayRequestValidationError):
            validate(make_issue(), [make_comment(result)])

    def test_completed_failed_target_run_is_rejected(self):
        result = make_result(
            data={
                "status": "completed",
                "conclusion": "failure",
                "target_workflow": {"status": "completed", "conclusion": "failure"},
            }
        )
        with self.assertRaises(GatewayRequestValidationError):
            validate(make_issue(), [make_comment(result)])

    def test_missing_exact_run_readback_is_rejected(self):
        result = make_result()
        result["mutation_evidence"][0]["readbacks"] = []
        with self.assertRaises(GatewayRequestValidationError):
            validate(make_issue(), [make_comment(result)])

    def test_missing_accepted_dispatch_mutation_is_rejected(self):
        result = make_result()
        result["mutation_evidence"][0]["accepted"] = False
        with self.assertRaises(GatewayRequestValidationError):
            validate(make_issue(), [make_comment(result)])

    def test_closed_issue_not_completed_by_gateway_is_rejected(self):
        with self.assertRaises(GatewayRequestValidationError):
            validate(make_issue(state_reason="not_planned"), [make_comment(make_result())])

    def test_pull_request_is_never_accepted_as_source_issue(self):
        issue = make_issue(state="open", state_reason=None)
        issue["pull_request"] = {"url": "https://api.github.com/repos/example/pulls/1"}
        with self.assertRaisesRegex(GatewayRequestValidationError, "not a pull request"):
            validate(issue, [])


if __name__ == "__main__":
    unittest.main()
