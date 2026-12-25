import hashlib
import json
import threading
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gateway.api_contract import release_workflow_idempotency_key, request_digest
from scripts.acquire_gateway_claim import (
    ClaimError,
    api_request,
    MUTATION_EVIDENCE,
    GitHubAPIError,
    acquire_claim,
    claim_tag_name,
    format_claim_message,
    parse_claim_message,
    resolve_existing_claim,
    verify_release_retry_predecessor,
    should_claim_idempotency,
    workflow_dispatch_idempotency_key,
)


MAIN_SHA = "1" * 40
TREE_SHA = "2" * 40
REQUEST_ID = "gateway-request-concurrent-001"
IDEMPOTENCY_KEY = "template-update-v1:" + "a" * 64


def metadata(run_id="1001", issue_number="55"):
    return {
        "issue_number": issue_number,
        "run_id": run_id,
        "run_attempt": "1",
        "request_id_sha256": hashlib.sha256(REQUEST_ID.encode()).hexdigest(),
        "target_repository": "owner/target",
    }


class FakeGitHub:
    def __init__(self):
        self.refs = {}
        self.commits = {}
        self.lock = threading.Lock()
        self.create_ref_calls = 0
        self.fail_after_store = False
        self.fail_before_store = False
        self.fail_readback = False
        self.not_found_reads = 0

    def __call__(self, method, path, payload=None):
        if method == "POST" and path == "/git/commits":
            encoded = json.dumps(payload, sort_keys=True).encode()
            sha = hashlib.sha1(encoded).hexdigest()
            self.commits[sha] = {"message": payload["message"], "tree": {"sha": payload["tree"]}, "parents": [{"sha": parent} for parent in payload["parents"]]}
            return 201, {"sha": sha}

        if method == "POST" and path == "/git/refs":
            with self.lock:
                self.create_ref_calls += 1
                ref = payload["ref"]
                if self.fail_after_store:
                    self.refs[ref] = payload["sha"]
                    self.fail_after_store = False
                    raise GitHubAPIError(None)
                if self.fail_before_store:
                    self.fail_before_store = False
                    raise GitHubAPIError(500)
                if ref in self.refs:
                    raise GitHubAPIError(422)
                self.refs[ref] = payload["sha"]
                return 201, {"ref": ref}

        if method == "GET" and path.startswith("/git/ref/tags/"):
            if self.fail_readback:
                raise GitHubAPIError(503)
            ref = "refs/" + path[len("/git/ref/"):]
            if self.not_found_reads:
                self.not_found_reads -= 1
                raise GitHubAPIError(404)
            if ref not in self.refs:
                raise GitHubAPIError(404)
            return 200, {"object": {"type": "commit", "sha": self.refs[ref]}}

        if method == "GET" and path.startswith("/git/commits/"):
            sha = path.rsplit("/", 1)[-1]
            return 200, self.commits[sha]

        raise AssertionError(f"unexpected fake API call: {method} {path}")


class ReleaseRetryClaimTests(unittest.TestCase):
    def _release_request(self):
        params = {
            "tag_name": "v1.0.9",
            "target_sha": "4f3b7fad6e5a3d1ce0d53601d7e7d2ce0ef3b059",
            "tag_message": "Bootstrap v1.0.9 release",
            "body": "## [1.0.9] - 2026-12-25",
            "workflow_path": ".github/workflows/release-distribution.yml",
            "artifact_name": "bootstrap-1.0.9-distribution",
            "tag_input": "source_tag",
            "version_file": "VERSION",
            "changelog_file": "CHANGELOG.md",
            "tag_prefix": "v",
        }
        original = {
            "schema_version": 1,
            "request_id": "bootstrap-release-original-01",
            "operation": "rest.releases.publish_from_workflow",
            "target": {"repository": "owner/bootstrap"},
            "params": params,
        }
        body = "gateway-request:v1\n" + json.dumps(original, sort_keys=True)
        return body, params

    def _reconciliation_comment(self, body):
        digest = request_digest(body)
        original = json.loads(body.split("\n", 1)[1])
        evidence = {
            "tag_name": "v1.0.9",
            "target_sha": "4f3b7fad6e5a3d1ce0d53601d7e7d2ce0ef3b059",
            "tag_object_sha": "e" * 40,
            "tag_message": "Bootstrap v1.0.9 release",
            "workflow_id": 455985559,
            "workflow_path": ".github/workflows/release-distribution.yml",
            "workflow_run_id": 51736176345,
            "workflow_run_event": "push",
            "workflow_run_status": "completed",
            "workflow_run_conclusion": "failure",
            "artifact_count": 0,
            "release_count": 0,
            "release_state": "absent",
        }
        notice = {
            "issue_number": 15167,
            "request_id": original["request_id"],
            "request_digest": digest,
            "repository": "owner/bootstrap",
            "operation": "rest.releases.publish_from_workflow",
            "resolution": "release_retry_safe",
            "retry_authorized": False,
            "evidence": evidence,
        }
        return "gateway-reconciliation:v1\n" + json.dumps(notice, sort_keys=True)

    def test_predecessor_must_have_exact_read_only_release_retry_receipt(self):
        body, original_params = self._release_request()
        comments = [{"user": {"login": "github-actions[bot]"}, "body": self._reconciliation_comment(body)}]
        issue = {"state": "closed", "body": body}

        def api(method, path, payload=None):
            if method == "GET" and path == "/issues/15167":
                return 200, issue
            if method == "GET" and path == "/issues/15167/comments?per_page=100":
                return 200, comments
            raise AssertionError(f"unexpected API call: {method} {path}")

        current_params = {**original_params, "retry_of_issue_number": 15167}
        key = release_workflow_idempotency_key("owner/bootstrap", current_params)
        verified = verify_release_retry_predecessor(api, 15167, "owner/bootstrap", current_params, key)
        self.assertEqual(verified["issue_number"], "15167")
        self.assertEqual(verified["request_digest"], request_digest(body))

    def test_predecessor_mismatch_or_missing_receipt_fails_closed(self):
        body, original_params = self._release_request()
        issue = {"state": "closed", "body": body}
        comments = [{"user": {"login": "github-actions[bot]"}, "body": "gateway-reconciliation:v1\n{}"}]

        def api(method, path, payload=None):
            if method == "GET" and path == "/issues/15167":
                return 200, issue
            if method == "GET" and path == "/issues/15167/comments?per_page=100":
                return 200, comments
            raise AssertionError(f"unexpected API call: {method} {path}")

        current_params = {**original_params, "retry_of_issue_number": 15167, "target_sha": "a" * 40}
        key = release_workflow_idempotency_key("owner/bootstrap", current_params)
        with self.assertRaisesRegex(ClaimError, "RELEASE_RETRY_PREDECESSOR_NOT_AUTHORIZED"):
            verify_release_retry_predecessor(api, 15167, "owner/bootstrap", current_params, key)

    def test_existing_predecessor_idempotency_tombstone_is_reused_only_for_verified_retry(self):
        fake = FakeGitHub()
        body, params = self._release_request()
        original_digest = request_digest(body)
        key = release_workflow_idempotency_key("owner/bootstrap", params)
        old_metadata = {
            "issue_number": "15167",
            "run_id": "51736091401",
            "run_attempt": "1",
            "request_id_sha256": hashlib.sha256(b"bootstrap-release-original-01").hexdigest(),
            "target_repository": "owner/bootstrap",
            "operation": "rest.releases.publish_from_workflow",
            "request_digest": original_digest,
            "gateway_sha": "1" * 40,
            "lifecycle_state": "prepared",
        }
        tag = claim_tag_name("idempotency", key)
        commit_sha = "c" * 40
        fake.refs[f"refs/tags/{tag}"] = commit_sha
        fake.commits[commit_sha] = {
            "message": format_claim_message("idempotency", key, old_metadata)
        }
        expected = {
            "issue_number": "15168",
            "run_id": "51737000000",
            "run_attempt": "1",
            "request_id_sha256": hashlib.sha256(b"bootstrap-release-retry-01").hexdigest(),
            "target_repository": "owner/bootstrap",
            "operation": "rest.releases.publish_from_workflow",
            "request_digest": "d" * 64,
            "gateway_sha": "2" * 40,
            "lifecycle_state": "prepared",
            "kind": "idempotency",
            "key_sha256": hashlib.sha256(key.encode()).hexdigest(),
        }
        reused = resolve_existing_claim(
            fake, tag, expected,
            authorized_retry={"issue_number": "15167", "request_digest": original_digest},
        )
        self.assertTrue(reused["reused_authorized_retry"])
        self.assertEqual(reused["predecessor_issue_number"], "15167")
        self.assertEqual(fake.refs[f"refs/tags/{tag}"], commit_sha)


class ClaimResponse:
    status = 201
    headers = {}

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class AtomicClaimMutationEvidenceTests(unittest.TestCase):
    def test_claim_controller_records_commit_write_and_exact_commit_readback(self):
        MUTATION_EVIDENCE.clear()
        responses = [ClaimResponse({"sha": "a" * 40}),
                     ClaimResponse({"sha": "a" * 40, "message": "prepared"})]
        with patch("scripts.acquire_gateway_claim.urllib.request.urlopen", side_effect=responses):
            api_request("token", "owner/target", "POST", "/git/commits", {"message": "prepared", "tree": TREE_SHA, "parents": [MAIN_SHA]})
            api_request("token", "owner/target", "GET", "/git/commits/" + "a" * 40)
        self.assertEqual(len(MUTATION_EVIDENCE), 1)
        evidence = MUTATION_EVIDENCE[0]
        self.assertEqual(evidence["client"], "atomic_claim_controller")
        self.assertEqual(evidence["outcome"], "accepted")
        self.assertEqual(evidence["readbacks"][0]["observation"], "found")


class AtomicGatewayClaimTests(unittest.TestCase):
    def test_prepared_claim_binds_operation_digest_and_gateway_revision(self):
        prepared = {
            **metadata(),
            "operation": "rest.refs.delete",
            "request_digest": "a" * 64,
            "gateway_sha": "b" * 40,
            "lifecycle_state": "prepared",
        }
        encoded = format_claim_message("request", "request-opaque-01", prepared)
        parsed = parse_claim_message(encoded)
        self.assertEqual(parsed["operation"], "rest.refs.delete")
        self.assertEqual(parsed["request_digest"], "a" * 64)
        self.assertEqual(parsed["gateway_sha"], "b" * 40)
        self.assertEqual(parsed["lifecycle_state"], "prepared")

    def test_claim_refs_are_deterministic_hashed_and_do_not_leak_keys(self):
        ref = claim_tag_name("idempotency", IDEMPOTENCY_KEY)
        self.assertEqual(ref, claim_tag_name("idempotency", IDEMPOTENCY_KEY))
        self.assertTrue(ref.startswith("gateway-claims-idempotency-"))
        self.assertNotIn(IDEMPOTENCY_KEY, ref)

    def test_claim_commit_message_contains_only_key_hash(self):
        message = format_claim_message("idempotency", IDEMPOTENCY_KEY, metadata())
        self.assertTrue(message.startswith("gateway-claim:v1\n"))
        self.assertNotIn(IDEMPOTENCY_KEY, message)
        parsed = parse_claim_message(message)
        self.assertEqual(parsed["kind"], "idempotency")
        self.assertEqual(parsed["key_sha256"], hashlib.sha256(IDEMPOTENCY_KEY.encode()).hexdigest())

    def test_two_concurrent_admissions_for_same_key_have_exactly_one_winner(self):
        fake = FakeGitHub()

        def attempt(run_id):
            try:
                result = acquire_claim(
                    fake,
                    kind="request",
                    key=REQUEST_ID,
                    metadata=metadata(run_id=run_id, issue_number=run_id),
                    main_sha=MAIN_SHA,
                    tree_sha=TREE_SHA,
                )
                return ("acquired", result)
            except ClaimError as error:
                return ("rejected", str(error))

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, ["1001", "1002"]))

        self.assertEqual([status for status, _ in outcomes].count("acquired"), 1)
        self.assertEqual([status for status, _ in outcomes].count("rejected"), 1)
        self.assertEqual(len(fake.refs), 1)
        self.assertEqual(fake.create_ref_calls, 2)

    def test_ambiguous_create_with_same_run_readback_is_recovered(self):
        fake = FakeGitHub()
        fake.fail_after_store = True
        fake.not_found_reads = 2
        result = acquire_claim(
            fake,
            kind="request",
            key=REQUEST_ID,
            metadata=metadata(),
            main_sha=MAIN_SHA,
            tree_sha=TREE_SHA,
        )
        self.assertTrue(result["recovered_after_ambiguous_create"])
        self.assertEqual(len(fake.refs), 1)
        self.assertEqual(fake.create_ref_calls, 1)

    def test_confirmed_absent_ref_is_retried_once_with_the_same_sha(self):
        fake = FakeGitHub()
        fake.fail_before_store = True
        result = acquire_claim(fake, kind="request", key=REQUEST_ID, metadata=metadata(),
                              main_sha=MAIN_SHA, tree_sha=TREE_SHA)
        self.assertTrue(result["recovered_after_ambiguous_create"])
        self.assertEqual(fake.create_ref_calls, 2)
        self.assertEqual(len(fake.refs), 1)

    def test_unavailable_readback_fails_closed_without_ref_retry(self):
        fake = FakeGitHub()
        fake.fail_before_store = True
        fake.fail_readback = True
        with self.assertRaisesRegex(ClaimError, "CLAIM_READBACK_AMBIGUOUS"):
            acquire_claim(fake, kind="request", key=REQUEST_ID, metadata=metadata(),
                          main_sha=MAIN_SHA, tree_sha=TREE_SHA)
        self.assertEqual(fake.create_ref_calls, 1)
        self.assertEqual(fake.refs, {})

    def test_same_issue_and_exact_request_can_resume_claim_across_workflow_runs(self):
        fake = FakeGitHub()
        first = {
            **metadata(run_id="1001", issue_number="55"),
            "operation": "rest.releases.publish_from_workflow",
            "request_digest": "a" * 64,
            "gateway_sha": "b" * 40,
        }
        retry = {
            **metadata(run_id="2002", issue_number="55"),
            "operation": "rest.releases.publish_from_workflow",
            "request_digest": "a" * 64,
            "gateway_sha": "c" * 40,
        }
        first_claim = acquire_claim(
            fake, kind="idempotency", key="release-workflow-v1:" + "d" * 64,
            metadata=first, main_sha=MAIN_SHA, tree_sha=TREE_SHA,
        )
        retry_claim = acquire_claim(
            fake, kind="idempotency", key="release-workflow-v1:" + "d" * 64,
            metadata=retry, main_sha=MAIN_SHA, tree_sha=TREE_SHA,
        )
        self.assertFalse(first_claim["recovered_after_ambiguous_create"])
        self.assertTrue(retry_claim["recovered_after_ambiguous_create"])
        self.assertEqual(first_claim["ref"], retry_claim["ref"])

    def test_same_issue_cannot_reuse_claim_for_changed_request_digest(self):
        fake = FakeGitHub()
        first = {
            **metadata(run_id="1001", issue_number="55"),
            "operation": "rest.releases.publish_from_workflow",
            "request_digest": "a" * 64,
        }
        changed = {
            **metadata(run_id="2002", issue_number="55"),
            "operation": "rest.releases.publish_from_workflow",
            "request_digest": "e" * 64,
        }
        key = "release-workflow-v1:" + "f" * 64
        acquire_claim(fake, kind="idempotency", key=key, metadata=first,
                      main_sha=MAIN_SHA, tree_sha=TREE_SHA)
        with self.assertRaisesRegex(ClaimError, "CLAIM_ALREADY_HELD"):
            acquire_claim(fake, kind="idempotency", key=key, metadata=changed,
                          main_sha=MAIN_SHA, tree_sha=TREE_SHA)

    def test_partial_idempotency_claim_failure_keeps_request_tombstone(self):
        fake = FakeGitHub()
        other = metadata(run_id="2002", issue_number="77")
        acquire_claim(
            fake,
            kind="idempotency",
            key=IDEMPOTENCY_KEY,
            metadata=other,
            main_sha=MAIN_SHA,
            tree_sha=TREE_SHA,
        )
        acquire_claim(
            fake,
            kind="request",
            key=REQUEST_ID,
            metadata=metadata(),
            main_sha=MAIN_SHA,
            tree_sha=TREE_SHA,
        )
        with self.assertRaisesRegex(ClaimError, "CLAIM_ALREADY_HELD"):
            acquire_claim(
                fake,
                kind="idempotency",
                key=IDEMPOTENCY_KEY,
                metadata=metadata(),
                main_sha=MAIN_SHA,
                tree_sha=TREE_SHA,
            )
        self.assertIn(f"refs/tags/{claim_tag_name('request', REQUEST_ID)}", fake.refs)
        self.assertIn(f"refs/tags/{claim_tag_name('idempotency', IDEMPOTENCY_KEY)}", fake.refs)

    def test_preview_does_not_claim_bootstrap_idempotency_key(self):
        preview = {
            "operation": "bootstrap.adoption",
            "params": {"operation": "preview"},
        }
        apply = {
            "operation": "bootstrap.adoption",
            "params": {"operation": "apply", "idempotency_key": IDEMPOTENCY_KEY},
        }
        template_apply = {
            "operation": "bootstrap.adoption",
            "params": {"operation": "template_update_apply", "idempotency_key": IDEMPOTENCY_KEY},
        }
        self.assertFalse(should_claim_idempotency(preview))
        self.assertTrue(should_claim_idempotency(apply))
        self.assertTrue(should_claim_idempotency(template_apply))

    def test_claim_token_is_gateway_scoped_and_least_privilege(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        start = workflow.index("Mint Gateway-scoped contents-write claim token")
        end = workflow.index("Acquire atomic Gateway request and idempotency claims", start)
        claim_token_step = workflow[start:end]
        self.assertIn("owner: ${{ github.repository_owner }}", claim_token_step)
        self.assertIn("repositories: ${{ github.event.repository.name }}", claim_token_step)
        self.assertIn("permission-metadata: read", claim_token_step)
        self.assertIn("permission-contents: write", claim_token_step)
        self.assertNotIn("permission-issues:", claim_token_step)
        self.assertNotIn("permission-actions:", claim_token_step)

    def test_apply_workflow_requires_claim_before_target_token_and_executor(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        claim = workflow.index("Acquire atomic Gateway request and idempotency claims")
        target_token = workflow.index("Mint a single-repository, minimum-permission GitHub App token")
        executor = workflow.index("Execute only the registered GitHub API operation")
        self.assertLess(claim, target_token)
        self.assertLess(target_token, executor)
        self.assertIn("permission-contents: write", workflow)
        self.assertIn("steps.atomic-claim.outcome == 'success'", workflow)
        self.assertIn("steps.atomic-claim.outputs.error_category", workflow)
        self.assertIn("steps.atomic-claim.outputs.error_code", workflow)
        self.assertIn("path: .gateway-claim-controller", workflow)
        self.assertIn("ref: main", workflow)
        self.assertIn("python .gateway-claim-controller/scripts/acquire_gateway_claim.py", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn('--target-repository "$EXPECTED_REPOSITORY"', workflow)
        self.assertIn('EXPECTED_REPOSITORY: ${{ inputs.repository }}', workflow)


class WorkflowDispatchIdempotencyClaimTests(unittest.TestCase):
    def test_concurrent_semantically_identical_dispatches_have_one_winner(self):
        fake = FakeGitHub()
        first = {"operation": "workflow.dispatch", "request_id": "dispatch-a",
                 "target": {"repository": "owner/target"},
                 "params": {"workflow": "build.yml", "ref": "main", "inputs": {"profile": "stress"}}}
        second = {**first, "request_id": "dispatch-b"}
        key = workflow_dispatch_idempotency_key(first)

        def attempt(issue_number, run_id):
            try:
                return acquire_claim(fake, kind="idempotency", key=key,
                    metadata=metadata(run_id=run_id, issue_number=issue_number),
                    main_sha=MAIN_SHA, tree_sha=TREE_SHA)
            except ClaimError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda item: attempt(*item), [("55", "1001"), ("56", "1002")]))
        self.assertEqual(sum(isinstance(item, dict) for item in outcomes), 1)
        self.assertEqual(outcomes.count("CLAIM_ALREADY_HELD"), 1)
        self.assertEqual(len(fake.refs), 1)

    def test_claim_failures_have_specific_safe_categories(self):
        from scripts.acquire_gateway_claim import claim_failure_outputs
        self.assertEqual(claim_failure_outputs("DUPLICATE_IDEMPOTENCY_KEY")["error_category"], "DUPLICATE_IDEMPOTENCY_KEY")
        self.assertEqual(claim_failure_outputs("CLAIM_ALREADY_HELD")["error_category"], "DUPLICATE_REQUEST_ID")
        self.assertEqual(claim_failure_outputs("CLAIM_REF_CREATE_DENIED")["error_category"], "CLAIM_ADMISSION_FAILURE")

    def test_every_dispatch_is_claimed_even_without_an_explicit_key(self):
        self.assertTrue(should_claim_idempotency({"operation": "workflow.dispatch", "params": {}}))
        self.assertTrue(should_claim_idempotency({"operation": "workflow.dispatch",
            "params": {"idempotency_key": "openstrategist-replay-20261213-01"}}))

    def test_derived_key_is_stable_across_request_ids_and_scoped_to_target(self):
        first = {"operation": "workflow.dispatch", "request_id": "request-a",
                 "target": {"repository": "owner/target"},
                 "params": {"workflow": "build.yml", "ref": "main", "inputs": {"profile": "stress"}}}
        second = {**first, "request_id": "request-b"}
        self.assertEqual(workflow_dispatch_idempotency_key(first), workflow_dispatch_idempotency_key(second))
        second["target"] = {"repository": "owner/other"}
        self.assertNotEqual(workflow_dispatch_idempotency_key(first), workflow_dispatch_idempotency_key(second))

    def test_derived_key_changes_when_workflow_ref_or_inputs_change(self):
        request = {"operation": "workflow.dispatch", "target": {"repository": "owner/target"},
                   "params": {"workflow": "build.yml", "ref": "main", "inputs": {"profile": "stress"}}}
        baseline = workflow_dispatch_idempotency_key(request)
        changed = json.loads(json.dumps(request))
        changed["params"]["inputs"]["profile"] = "faults"
        self.assertNotEqual(baseline, workflow_dispatch_idempotency_key(changed))

    def test_explicit_key_is_a_scoped_intentional_replay_identity(self):
        request = {"operation": "workflow.dispatch", "target": {"repository": "owner/target"},
                   "params": {"workflow": "build.yml", "ref": "main", "inputs": {},
                              "idempotency_key": "replay-20261213-02"}}
        key = workflow_dispatch_idempotency_key(request)
        self.assertIn("owner/target", key)
        self.assertIn("replay-20261213-02", key)
        request["params"]["idempotency_key"] = "replay-20261213-03"
        self.assertNotEqual(key, workflow_dispatch_idempotency_key(request))

    def test_concurrent_semantically_identical_dispatch_claims_have_one_winner(self):
        fake = FakeGitHub()
        request_a = {"operation": "workflow.dispatch", "target": {"repository": "owner/target"},
                     "params": {"workflow": "build.yml", "ref": "main", "inputs": {"profile": "stress"}}}
        key = workflow_dispatch_idempotency_key(request_a)

        def attempt(run_id):
            try:
                return acquire_claim(fake, kind="idempotency", key=key,
                    metadata=metadata(run_id=run_id, issue_number=run_id), main_sha=MAIN_SHA, tree_sha=TREE_SHA)
            except ClaimError as error:
                return error

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, ["3001", "3002"]))
        self.assertEqual(sum(not isinstance(value, ClaimError) for value in outcomes), 1)
        self.assertEqual(sum(isinstance(value, ClaimError) for value in outcomes), 1)


if __name__ == "__main__":
    unittest.main()
