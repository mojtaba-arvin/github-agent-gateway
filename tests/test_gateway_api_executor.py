from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway.api_contract import BOOTSTRAP_SOURCE_COMMIT, BOOTSTRAP_SOURCE_REPOSITORY, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, MARKER, parse_request
from gateway.api_executor import GitHubAPIError, GitHubClient, GitHubResponseTooLarge, _actions_policy_preflight, _actions_policy_preserves_existing, _decode_github_blob_content, _is_ordered_line_subset, _pagination_path_is_allowed, _run_name_contains_request_input, _workflow_declares_dispatch_input, execute
from gateway.task import TaskError

REPO = "example-org/example-repo"
SHA = "a" * 40

def template_update_key(base_sha, digest):
    payload = {
        "target_repository": REPO,
        "source_repository": BOOTSTRAP_SOURCE_REPOSITORY,
        "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
        "destination_base_sha": base_sha,
        "plan_digest": digest,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "template-update-v1:" + hashlib.sha256(canonical).hexdigest()


def request(operation: str, params: dict, request_id: str = "gateway-20261207-acceptance", repository: str = REPO):
    import json
    payload = {"schema_version": 1, "request_id": request_id, "operation": operation,
               "target": {"repository": repository}, "params": params}
    return parse_request(MARKER + "\n" + json.dumps(payload))


def delete_params(**overrides):
    values = {
        "ref": "heads/old-branch",
        "expected_sha": SHA,
        "expected_default_branch_sha": SHA,
        "lifecycle_disposition": "DELETE",
        "lifecycle_evidence": f"Reviewed old-branch at {SHA}; no unique changes, linked issue work, or active workflows remain.",
        "confirm_no_linked_issue_work": True,
    }
    values.update(overrides)
    if "expected_sha" in overrides and "lifecycle_evidence" not in overrides:
        values["lifecycle_evidence"] = f"Reviewed old-branch at {values['expected_sha']}; no unique changes, linked issue work, or active workflows remain."
    return values


class MutationJournalPersistenceTests(unittest.TestCase):
    def test_append_only_journal_events_are_separate_jsonl_records(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory) / "execution.jsonl"
            env = {
                "GATEWAY_EXECUTION_JOURNAL_PATH": str(journal),
                "GATEWAY_REQUEST_ID": "gateway-journal-lines",
                "GATEWAY_REQUEST_DIGEST": "a" * 64,
                "GATEWAY_TARGET_REPOSITORY": REPO,
                "GATEWAY_OPERATION": "rest.request",
                "GATEWAY_IDEMPOTENCY_KEY": "journal-lines-key",
                "GATEWAY_SOURCE_ISSUE_NUMBER": "18",
                "GATEWAY_CURRENT_RUN_ID": "12346",
            }
            client = GitHubClient("token")
            entry = {
                "sequence": 1, "path": f"/repos/{REPO}/labels",
                "request_sha256": "c" * 64, "outcome": "in_flight", "readbacks": [],
            }
            with patch.dict(os.environ, env):
                client._persist_journal_event("mutation_started", entry)
                entry["outcome"] = "accepted"
                client._persist_journal_event("mutation_finished", entry)
            lines = journal.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual([json.loads(line)["event"] for line in lines],
                             ["mutation_started", "mutation_finished"])


    def test_semantic_verification_is_fsynced_as_exact_request_bound_journal_event(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory) / "execution.jsonl"
            env = {
                "GATEWAY_EXECUTION_JOURNAL_PATH": str(journal),
                "GATEWAY_REQUEST_ID": "gateway-journal-test",
                "GATEWAY_REQUEST_DIGEST": "a" * 64,
                "GATEWAY_TARGET_REPOSITORY": REPO,
                "GATEWAY_OPERATION": "rest.request",
                "GATEWAY_IDEMPOTENCY_KEY": "journal-key",
                "GATEWAY_SOURCE_ISSUE_NUMBER": "17",
                "GATEWAY_CURRENT_RUN_ID": "12345",
            }
            client = GitHubClient("token")
            mutation_path = f"/repos/{REPO}/labels"
            readback_path = f"/repos/{REPO}/labels/release"
            client.mutation_evidence.append({
                "sequence": 1,
                "path": mutation_path,
                "request_sha256": "b" * 64,
                "outcome": "accepted",
                "readbacks": [{
                    "method": "GET", "path": readback_path, "http_status": 200,
                    "observation": "read",
                }],
            })
            with patch.dict(os.environ, env):
                digest = client.record_semantic_verification(
                    mutation_path, readback_path, ["name", "object.sha", "description"],
                    {"name": "release", "object": {"sha": "b" * 40}, "description": None},
                )
            records = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["event"], "semantic_verified")
            self.assertEqual(records[0]["request_id"], "gateway-journal-test")
            self.assertEqual(records[0]["run_id"], "12345")
            self.assertEqual(records[0]["mutation"]["semantic_verification"]["projection_sha256"], digest)


class MutationJournalLineFramingTests(unittest.TestCase):
    def test_multiple_events_are_written_as_independent_jsonl_records(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory) / "execution.jsonl"
            env = {
                "GATEWAY_EXECUTION_JOURNAL_PATH": str(journal),
                "GATEWAY_REQUEST_ID": "gateway-journal-framing-test",
                "GATEWAY_REQUEST_DIGEST": "a" * 64,
                "GATEWAY_TARGET_REPOSITORY": REPO,
                "GATEWAY_OPERATION": "rest.request",
                "GATEWAY_IDEMPOTENCY_KEY": "journal-key",
                "GATEWAY_SOURCE_ISSUE_NUMBER": "17",
                "GATEWAY_CURRENT_RUN_ID": "12345",
            }
            client = GitHubClient("token")
            with patch.dict(os.environ, env):
                client._persist_journal_event("mutation_started", {"sequence": 1, "request_sha256": "b" * 64})
                client._persist_journal_event("mutation_finished", {"sequence": 1, "request_sha256": "b" * 64})
            lines = journal.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            records = [json.loads(line) for line in lines]
            self.assertEqual([record["event"] for record in records],
                             ["mutation_started", "mutation_finished"])
            self.assertEqual([record["mutation"]["sequence"] for record in records], [1, 1])


class BranchContentPreservationTests(unittest.TestCase):
    def test_identical_content_is_preserved(self):
        content = b"first line\nsecond line\n"
        self.assertTrue(_is_ordered_line_subset(content, content))

    def test_default_branch_strict_superset_preserves_branch_lines_in_order(self):
        branch = b"first line\nsecond line\n"
        default = b"header\nfirst line\nnew tracking line\nsecond line\nfooter\n"
        self.assertTrue(_is_ordered_line_subset(branch, default))

    def test_missing_or_reordered_branch_line_is_not_preserved(self):
        branch = b"first line\nsecond line\n"
        self.assertFalse(_is_ordered_line_subset(branch, b"first line\nnew line\n"))
        self.assertFalse(_is_ordered_line_subset(branch, b"second line\nfirst line\n"))

    def test_github_blob_base64_accepts_line_wrapped_content(self):
        raw = b"first line\nsecond line\n"
        encoded = base64.b64encode(raw).decode("ascii")
        wrapped = "\n".join(encoded[index:index + 8] for index in range(0, len(encoded), 8))
        self.assertEqual(_decode_github_blob_content(wrapped), raw)

    def test_github_blob_base64_still_rejects_non_base64_characters(self):
        with self.assertRaises(base64.binascii.Error):
            _decode_github_blob_content("YWJj!GVm")

    def test_github_blob_base64_rejects_non_ascii_whitespace(self):
        with self.assertRaises(base64.binascii.Error):
            _decode_github_blob_content("YWJj\\u00a0ZGVm")

    def test_binary_or_invalid_utf8_content_fails_closed(self):
        self.assertFalse(_is_ordered_line_subset(b"\xff", b"\xff\x00"))


class GitHubResponseTooLargeTests(unittest.TestCase):
    def test_client_reports_typed_response_limit_with_exact_path(self):
        class Response:
            status = 200
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self, size):
                return b"x" * size

        class Opener:
            def open(self, request, timeout):
                return Response()

        path = "/repos/example-org/example-repo/compare/main...large-branch"
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=Opener()), \
             patch("gateway.api_executor.record_api_request"):
            client = GitHubClient("token")
            with self.assertRaises(GitHubResponseTooLarge) as raised:
                client.get(path)

        self.assertEqual(raised.exception.method, "GET")
        self.assertEqual(raised.exception.path, path)
        self.assertEqual(raised.exception.limit_bytes, 1_000_000)
        self.assertEqual(raised.exception.actual_bytes, 1_000_001)
        self.assertEqual(raised.exception.code, "PREFLIGHT_RESPONSE_TOO_LARGE")


class PaginationLinkSecurityTests(unittest.TestCase):
    def test_paginate_accepts_actions_workflows_collection_envelope(self):
        client = GitHubClient("token")
        expected = [{"id": 77, "path": ".github/workflows/release-distribution.yml", "state": "active"}]
        with patch.object(client, "request", return_value=({"total_count": 1, "workflows": expected}, {})):
            self.assertEqual(client.paginate(f"/repos/{REPO}/actions/workflows"), expected)

    def test_pagination_links_are_bound_to_exact_repository_and_endpoint(self):
        original = "/repos/owner/repo/deployments?per_page=5"
        self.assertTrue(_pagination_path_is_allowed(
            "https://api.github.com/repositories/123/deployments?per_page=5&page=2", original, 123))
        self.assertTrue(_pagination_path_is_allowed(
            "https://api.github.com/repos/owner/repo/deployments?per_page=5&page=2", original, 123))
        self.assertFalse(_pagination_path_is_allowed(
            "https://api.github.com/repositories/456/deployments?per_page=5&page=2", original, 123))
        self.assertFalse(_pagination_path_is_allowed(
            "https://api.github.com/repos/other/repo/deployments?per_page=5&page=2", original, 123))
        self.assertFalse(_pagination_path_is_allowed(
            "https://api.github.com/repos/owner/repo/issues?per_page=5&page=2", original, 123))
        self.assertFalse(_pagination_path_is_allowed(
            "https://evil.invalid/repositories/123/deployments?per_page=5&page=2", original, 123))


class FakeClient:
    def __init__(self, token=None):
        self.calls = []
        self.get_calls = []
        self.paginate_calls = []
        self.deleted_ref = False
        self.deleted_label = False
        self.deleted_release = False
        self.release_assets = []
        self.workflow_runs_calls = 0
        self.dispatch_payload = None
        self.dispatch_api_version = None
        self.cancelled_run = False
        self.deleted_environment = False
        self.environment_referenced = False
        self.environment_has_deployments = False
        self.default_branch_moved = False
        self.default_branch_reads = 0
        self.environment_changed_during_preflight = False
        self.environment_reads = 0
        self.milestone_deleted = False
        self.milestone = {"number":3,"open_issues":0,"closed_issues":0,"title":"test","description":"","state":"open","due_on":None}
        self.pages_site = None
        self.immutable_releases_enabled = False
        self.immutable_release_readback_override = None
        self.ruleset_deleted = False
        self.review_comments = []
        self.open_issues = []
        self.search_calls = []
        self.search_issue_incomplete = False
        self.search_issue_total_count = None
        self.issue = {"number":7,"title":"generic-rest-test","body":"old body","state":"open","labels":[],"assignees":[],"milestone":None}
        self.apply_generic_updates = True
        self.semantic_verifications = []
        self.ruleset = {"id":17,"name":"Gateway acceptance","target":"branch","enforcement":"disabled",
            "conditions":{"ref_name":{"include":["refs/heads/feat/issue-14626-*"],"exclude":[]}},
            "rules":[{"type":"required_signatures"}]}

    def get(self, path):
        self.get_calls.append(path)
        if path.startswith("/search/issues?"):
            self.search_calls.append(path)
            items = [
                dict(
                    issue,
                    repository_url=issue.get("repository_url")
                    or f"https://api.github.com/repos/{REPO}",
                )
                for issue in self.open_issues
            ]
            total_count = (
                self.search_issue_total_count
                if self.search_issue_total_count is not None
                else len(items)
            )
            return {
                "total_count": total_count,
                "incomplete_results": self.search_issue_incomplete,
                "items": items,
            }
        if path == "/repos/example-org/example-repo":
            return {"full_name": REPO, "default_branch": "main", "node_id": "MDEwOlJlcG9zaXRvcnkx"}
        if path.endswith("/environments/old-env"):
            if self.deleted_environment:
                raise GitHubAPIError(404,"not found")
            self.environment_reads+=1
            updated="2026-12-08T09:00:00Z" if self.environment_changed_during_preflight and self.environment_reads>1 else "2026-12-08T08:00:00Z"
            return {"name":"old-env","created_at":"2026-12-01T00:00:00Z","updated_at":updated,
                "protection_rules":[{"id":7,"type":"required_reviewers"}],
                "deployment_branch_policy":{"protected_branches":False,"custom_branch_policies":True},
                "can_admins_bypass":False}
        if path.endswith("/git/ref/heads/main"):
            self.default_branch_reads+=1
            if self.default_branch_moved and self.default_branch_reads>1:
                return {"object":{"type":"commit","sha":"c"*40}}
            return {"object":{"type":"commit","sha":SHA}}
        if path.endswith("/git/ref/tags/v0.1.0"):
            return {"object":{"type":"commit","sha":SHA}}
        if path.endswith("/git/trees/"+SHA+"?recursive=1"):
            return {"truncated":False,"tree":[{"path":".github/workflows/ci.yml","type":"blob","sha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}]}
        if path.endswith("/git/blobs/"+"b"*40):
            content="name: ci\non: push\n"
            if self.environment_referenced:
                content+="jobs:\n  apply:\n    environment:\n      name: old-env\n"
            return {"encoding":"base64","content":base64.b64encode(content.encode()).decode()}
        if "/git/blobs/" in path:
            blob_sha = path.rsplit("/", 1)[-1]
            return {
                "sha": blob_sha,
                "encoding": "base64",
                "content": base64.b64encode(blob_sha.encode("ascii")).decode(),
            }
        if "/actions/workflows/" in path and "/runs?event=workflow_dispatch&per_page=20" in path:
            self.workflow_runs_calls += 1
            if self.workflow_runs_calls == 1:
                return {"workflow_runs": []}
            return {"workflow_runs": [{"id": 123, "workflow_id": 77, "path": ".github/workflows/ci.yml@refs/heads/main",
                "repository": {"full_name": REPO}, "head_branch": "main", "head_sha": SHA,
                "display_title": "ci / gateway-20261207-acceptance",
                "html_url": "https://github.com/example-org/example-repo/actions/runs/123"}]}
        if "/actions/workflows/ci.yml" in path:
            return {"id": 77, "state": "active", "path": ".github/workflows/ci.yml"}
        if "/git/commits/" in path:
            commit_sha = path.rsplit("/", 1)[-1]
            return {"sha": commit_sha, "tree": {"sha": "c" * 40 if commit_sha == SHA else "d" * 40}}
        if path.endswith("/git/trees/" + "c" * 40 + "?recursive=1") or path.endswith("/git/trees/" + "d" * 40 + "?recursive=1"):
            return {"truncated": False, "tree": [{"path": "README.md", "type": "blob", "mode": "100644", "sha": "e" * 40}]}
        if path.endswith("/git/trees/" + "c" * 40) or path.endswith("/git/trees/" + "d" * 40):
            return {"truncated": False, "tree": [{"path": "README.md", "type": "blob", "mode": "100644", "sha": "e" * 40}]}
        if "/commits/" in path:
            return {"sha": SHA}
        if "/contents/.github/workflows/ci.yml" in path:
            yaml = "run-name: ci / ${{ inputs.gateway_request_id }}\non:\n  workflow_dispatch:\n    inputs:\n      gateway_request_id:\n      gateway_source_issue_number:\n      gateway_requester_id:\n      gateway_requester_login:\n      gateway_installation_id:\n"
            return {"content": base64.b64encode(yaml.encode()).decode()}
        if path.endswith("/actions/runs/123"):
            return {"id": 123, "workflow_id": 77, "path": ".github/workflows/ci.yml@refs/heads/main",
                    "repository": {"full_name": REPO}, "event": "workflow_dispatch",
                    "status": "completed" if self.cancelled_run else "in_progress",
                    "conclusion": "cancelled" if self.cancelled_run else None,
                    "head_sha": SHA, "head_branch": "main", "html_url": "https://github.com/example-org/example-repo/actions/runs/123"}
        if path.endswith("/orgs/example-org"):
            return {"login": "example-org"}
        if path.endswith("/git/ref/heads/feat/issue-14626"):
            return {"ref": "refs/heads/feat/issue-14626", "object": {"sha": SHA}}
        if path.endswith("/contents/gateway-acceptance.txt?ref=feat%2Fissue-14626"):
            return {"path": "gateway-acceptance.txt", "sha": "b" * 40, "encoding": "base64", "content": "Z2F0ZXdheQ=="}
        if "/git/ref/heads/old-branch" in path:
            if self.deleted_ref:
                raise GitHubAPIError(404, "not found")
            return {"object": {"sha": SHA}}
        if path.endswith("/git/ref/tags/v1.0"):
            if not any(method == "POST" and call_path.endswith("/git/refs") for method, call_path, _, _ in self.calls):
                raise GitHubAPIError(404, "not found")
            return {"object": {"sha": "b" * 40, "type": "tag"}}
        if path.endswith("/git/ref/tags/gateway-acceptance-20261214"):
            if not any(method == "POST" and call_path.endswith("/git/refs") for method, call_path, _, _ in self.calls):
                raise GitHubAPIError(404, "not found")
            return {"object": {"sha": "b" * 40, "type": "tag"}}
        if path.endswith("/git/tags/" + "b" * 40):
            return {"object": {"sha": SHA, "type": "commit"}}
        if path.endswith("/branches/old-branch"):
            return {"name": "old-branch", "protected": False}
        if path.endswith("/compare/main...old-branch"):
            return {"status": "identical", "ahead_by": 0, "behind_by": 0, "commits": [], "files": []}
        if path.endswith("/immutable-releases"):
            if self.immutable_release_readback_override is not None:
                return dict(self.immutable_release_readback_override)
            if self.immutable_releases_enabled:
                return {"enabled": True, "enforced_by_owner": False}
            raise GitHubAPIError(404, "not found")
        if path.endswith("/pages"):
            if self.pages_site is None:
                raise GitHubAPIError(404, "not found")
            return dict(self.pages_site)
        if path.endswith("/labels/bugfix"):
            return {"name": "bugfix", "color": "ff0000"}
        if path.endswith("/labels/bug"):
            if self.deleted_label:
                raise GitHubAPIError(404, "not found")
            return {"name": "bug", "color": "ff0000"}
        if path.endswith("/issues/7"):
            return dict(self.issue)
        if path.endswith("/pulls/7"):
            return {"head": {"sha": SHA}}
        if path.endswith("/releases/7"):
            if self.deleted_release:
                raise GitHubAPIError(404, "not found")
            return {"id": 7, "assets": list(self.release_assets)}
        if path.endswith("/milestones/3"):
            if self.milestone_deleted:
                raise GitHubAPIError(404,"not found")
            return dict(self.milestone)
        if path.endswith("/rulesets/17"):
            if self.ruleset_deleted:
                raise GitHubAPIError(404,"not found")
            return dict(self.ruleset)
        if path.endswith("/deployments/2"):
            if any(m=="DELETE" and p.endswith("/deployments/2") for m,p,_,_ in self.calls):
                raise GitHubAPIError(404,"not found")
            return {"id":2,"sha":SHA,"environment":"production"}
        if path.endswith("/deployments/88"):
            return {"id":88,"sha":SHA,"environment":"gateway-smoke","ref":"main","task":"deploy"}
        if path.endswith("/deployments/3"):
            return {"id":3,"sha":SHA,"environment":"production"}
        if "/actions/runs?branch=" in path:
            return {"total_count": 0, "workflow_runs": []}
        raise AssertionError("unexpected GET " + path)

    def paginate(self, path):
        self.paginate_calls.append(path)
        if "/commits/" in path and path.endswith("/pulls?per_page=100"):
            return []
        if path.endswith("/environments/old-env/deployment-branch-policies"):
            return []
        if path.endswith("/environments/pypi/deployment-branch-policies"):
            return json.loads(json.dumps(self.branch_policies))
        if path.endswith("/environments"):
            return [{"name":"old-env","created_at":"2026-12-01T00:00:00Z","updated_at":"2026-12-08T08:00:00Z","protection_rules":[{"id":7,"type":"required_reviewers"}],"deployment_branch_policy":{"protected_branches":False,"custom_branch_policies":True},"can_admins_bypass":False}]
        if "/actions/workflows/" in path and path.endswith("/runs?event=workflow_dispatch"):
            self.workflow_runs_calls += 1
            if self.workflow_runs_calls == 1:
                return []
            return [{"id": 123, "workflow_id": 77, "path": ".github/workflows/ci.yml@refs/heads/main",
                     "repository": {"full_name": REPO}, "head_branch": "main", "head_sha": SHA,
                     "display_title": "ci / gateway-20261207-acceptance",
                     "html_url": "https://github.com/example-org/example-repo/actions/runs/123"}]
        if path.endswith("/actions/runs/123/jobs"):
            return [{"name": "test", "status": "in_progress", "conclusion": None}]
        if path.endswith("/rulesets?includes_parents=true"):
            return []
        if path.endswith("/branches?per_page=100"):
            return [{"name": "old-branch", "commit": {"sha": SHA}}]
        if path.endswith("/issues?state=open&per_page=100"):
            return []
        if "/actions/runs?branch=" in path:
            return []
        if path.endswith("/pulls?state=open&per_page=100"):
            return []
        if path.endswith("/check-runs"):
            return [{"id": 9, "name": "CI", "status": "completed", "conclusion": "success"}]
        if path.endswith("/check-runs/9/annotations"):
            return [{"path": "main.py", "annotation_level": "warning"}]
        if "?environment=old-env" in path:
            return [{"id":77,"sha":SHA,"environment":"old-env"}] if self.environment_has_deployments else []
        if path.endswith("/deployments") or "/deployments?" in path:
            return [{"id": 2, "sha": SHA, "environment": "production", "creator":{"login":"test-bot"}, "performed_via_github_app":{"permissions":{"deployments":"write"}}}]
        if path.endswith("/deployments/2/statuses"):
            if any(m=="POST" and p.endswith("/deployments/2/statuses") for m,p,_,_ in self.calls):
                return [{"state":"inactive","id":22}]
            return [{"state": "success"}]
        if path.endswith("/deployments/3/statuses"):
            return [{"state":"in_progress"}]
        if path.endswith("/deployments/2"):
            if any(m=="DELETE" and p.endswith("/deployments/2") for m,p,_,_ in self.calls):
                raise GitHubAPIError(404,"not found")
            return {"id":2,"sha":SHA,"environment":"production"}
        if path.endswith("/pulls/7/files"):
            return [{"filename": "main.py", "patch": "@@ -1,2 +1,2 @@\n keep\n+added\n"}]
        if path.endswith("/pulls/7/comments"):
            return list(self.review_comments)
        if path.endswith("/labels"):
            return []
        if path.endswith("/tags"):
            return []
        raise AssertionError("unexpected PAGINATE " + path)

    def record_semantic_verification(self, mutation_path, readback_path, fields, readback):
        self.semantic_verifications.append({
            "mutation_path": mutation_path,
            "readback_path": readback_path,
            "fields": list(fields),
            "readback": dict(readback),
        })
        return "a" * 64

    def request(self, method, path, payload=None, **kwargs):
        self.calls.append((method, path, payload, kwargs))
        if method == "GET" and path.endswith("/collaborators/example-user/permission"):
            return {"permission": "admin", "role_name": "admin", "user": {
                "login": "example-user", "id": 1234, "email": "must-not-be-returned",
            }}, {}
        if method == "GET" and path.endswith("/collaborators/mismatched-user/permission"):
            return {"permission": "admin", "role_name": "admin", "user": {
                "login": "someone-else", "id": 1234,
            }}, {}
        if path.endswith("/pulls/7/comments") and method == "POST":
            comment={"id":42,"commit_id":payload["commit_id"],"path":payload["path"],
                     "line":payload["line"],"side":payload["side"],"body":payload["body"]}
            self.review_comments.append(comment)
            return dict(comment), {}
        if path.endswith("/issues/7") and method == "PATCH":
            if self.apply_generic_updates:
                self.issue.update(payload or {})
            return dict(self.issue), {}
        if path.endswith("/actions/workflows/ci.yml/dispatches"):
            self.dispatch_payload = dict(payload or {})
            self.dispatch_api_version = kwargs.get("api_version")
            if self.dispatch_payload.get("return_run_details"):
                return {
                    "workflow_run_id": 123,
                    "run_url": "https://api.github.com/repos/example-org/example-repo/actions/runs/123",
                    "html_url": "https://github.com/example-org/example-repo/actions/runs/123",
                }, {}
            return None, {}
        if path.endswith("/actions/runs/123/cancel"):
            self.cancelled_run = True
            return None, {}
        if path.endswith("/deployments") and method == "POST":
            return {"id":88,"sha":SHA,"environment":"gateway-smoke","ref":"main","task":"deploy"}, {}
        if path.endswith("/deployments/2/statuses") and method == "POST":
            return {"id":22,"state":payload["state"]}, {}
        if path.endswith("/deployments/2") and method == "DELETE":
            return None, {}
        if path.endswith("/environments/old-env") and method == "DELETE":
            self.deleted_environment=True
            return None, {}
        if path.endswith("/git/refs/heads/old-branch") and method == "DELETE":
            self.deleted_ref = True
            return None, {}
        if path.endswith("/rulesets") and method == "POST":
            self.ruleset.update(payload or {})
            return dict(self.ruleset), {}
        if path.endswith("/rulesets/17") and method == "PUT":
            self.ruleset.update(payload or {})
            return dict(self.ruleset), {}
        if path.endswith("/rulesets/17") and method == "DELETE":
            self.ruleset_deleted = True
            return None, {}
        if path.endswith("/milestones") and method == "POST":
            self.milestone.update(payload or {})
            return dict(self.milestone), {}
        if path.endswith("/milestones/3") and method == "PATCH":
            self.milestone.update(payload or {})
            return dict(self.milestone), {}
        if path.endswith("/milestones/3") and method == "DELETE":
            self.milestone_deleted = True
            return None, {}
        if path.endswith("/immutable-releases") and method == "PUT":
            self.immutable_releases_enabled = True
            return None, {}
        if path.endswith("/pages") and method in {"POST", "PUT"}:
            if self.pages_site is None:
                self.pages_site = {"html_url": "https://example-org.github.io/example-repo/", "cname": None}
            self.pages_site["build_type"] = (payload or {}).get("build_type")
            if payload and "cname" in payload:
                self.pages_site["cname"] = payload["cname"]
            if payload and "https_enforced" in payload:
                self.pages_site["https_enforced"] = payload["https_enforced"]
            self.pages_site["status"] = "built"
            return {"status": "created" if method == "POST" else "updated"}, {}
        if path.endswith("/labels") and method == "POST":
            return {"name": "bug", "color": "ff0000"}, {}
        if path.endswith("/git/tags") and method == "POST":
            return {"sha": "b" * 40, "object": {"type": "commit", "sha": SHA}}, {}
        if path.endswith("/git/refs") and method == "POST":
            if payload and payload.get("ref") == "refs/heads/feat/issue-14626":
                return {"ref": "refs/heads/feat/issue-14626", "object": {"sha": SHA}}, {}
            return {"ref": "refs/tags/v1.0", "object": {"sha": "b" * 40}}, {}
        if path.endswith("/contents/gateway-acceptance.txt") and method == "PUT":
            return {"content": {"path": "gateway-acceptance.txt"},
                    "commit": {"sha": SHA}}, {}
        if path.endswith("/pulls/7/comments") and method == "POST":
            return {"id": 42, "path": "main.py", "line": 2}, {}
        if path.endswith("/labels/bug") and method == "PATCH":
            return {"name": "bugfix", "color": "ff0000"}, {}
        if path.endswith("/labels/bug") and method == "DELETE":
            self.deleted_label = True
            return None, {}
        if path.endswith("/releases/7") and method == "DELETE":
            self.deleted_release = True
            return None, {}
        if "/releases/7/assets?" in path and method == "POST":
            self.release_assets.append({"id": 88, "name": "small.txt", "size": len(kwargs.get("raw") or b"")})
            return {"id": 88}, {}
        if path == "/graphql":
            query=(payload or {}).get("query","")
            variables=(payload or {}).get("variables",{})
            if "node(id:$id)" in query and "repository{nameWithOwner}" in query:
                node_id=variables.get("id")
                if node_id == "MISSING_NODE":
                    return {"data":{"node":None}}, {}
                repository="other-org/other-repo" if node_id == "CROSS_REPO_NODE" else "example-org/example-repo"
                return {"data":{"node":{"repository":{"nameWithOwner":repository}}}}, {}
            if "node(id:$id)" in query and "owner{... on Organization{login}}" in query:
                project_id=variables.get("id")
                owner={"login":"other-org"} if project_id == "PVT_OTHER" else (
                    None if project_id == "PVT_USER" else {"login":"example-org"})
                return {"data":{"node":{"id":project_id,"owner":owner}}}, {}
            if "projectV2(number:" in query and "fields(first:100)" in query:
                return {"data":{"organization":{"projectV2":{"id":"PVT_1","number":7,"title":"Planning",
                    "fields":{"nodes":[{"id":"FIELD_1","name":"Status","dataType":"SINGLE_SELECT"}]}}}}}, {}
            if "projectV2(number:" in query:
                return {"data":{"organization":{"projectV2":{"id":"PVT_1"}}}}, {}
            if "projectsV2(first:100)" in query:
                return {"data":{"organization":{"projectsV2":{"nodes":[{"id":"PVT_1"}]}}}}, {}
            if "node(id:$project)" in query and "fields(first:100)" in query:
                return {"data":{"node":{"id":"PVT_1","fields":{"nodes":[{"id":"FIELD_1","name":"Status"}]}}}}, {}
            if "node(id:$item)" in query and "content{" in query:
                return {"data":{"node":{"id":"ITEM_1","content":{"id":"ISSUE_NODE"}}}}, {}
            if "node(id:$item)" in query and "fieldValueByName" in query:
                return {"data":{"node":{"id":"ITEM_1","fieldValueByName":{"__typename":"ProjectV2ItemFieldTextValue","text":"In progress"}}}}, {}
            if "node(id:$item){id}" in query:
                return {"data":{"node":None}}, {}
            if "mutation" in query and "addProjectV2Item" in query:
                return {"data":{"addProjectV2Item":{"item":{"id":"ITEM_1"}}}}, {}
            if "mutation" in query and "updateProjectV2ItemFieldValue" in query:
                return {"data":{"updateProjectV2ItemFieldValue":{"projectV2Item":{"id":"ITEM_1"}}}}, {}
            if "mutation" in query and "deleteProjectV2Item" in query:
                return {"data":{"deleteProjectV2Item":{"deletedItemId":"ITEM_1"}}}, {}
            if "mutation CreateIssue" in query:
                return {"data": {"createIssue": {"issue": {"number": 1234, "title": "temporary"}}}}, {}
            return {"data": {"organization": {"projectsV2": {
                "nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}, {}
        raise AssertionError("unexpected REQUEST " + method + " " + path)


class EnvironmentLifecycleTests(unittest.TestCase):
    def _delete_params(self):
        environment={"name":"old-env","protection_rules":[{"id":7,"type":"required_reviewers"}],
            "deployment_branch_policy":{"protected_branches":False,"custom_branch_policies":True},
            "can_admins_bypass":False}
        digest=hashlib.sha256(json.dumps(environment,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
        return {"environment_name":"old-env","expected_updated_at":"2026-12-08T08:00:00Z",
            "expected_config_sha256":digest,"confirm_delete_protection_rules":True,
            "confirm_delete_environment_secrets":True}

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_environment_list_and_get_expose_configuration_digest(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            listed=execute(request("rest.environments.list",{}),"app-token")
            inspected=execute(request("rest.environments.get",{"environment_name":"old-env"}),"app-token")
        self.assertEqual(listed["data"][0]["name"],"old-env")
        self.assertEqual(inspected["data"]["environment"]["name"],"old-env")
        self.assertEqual(len(inspected["data"]["config_sha256"]),64)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_environment_without_custom_branch_policy_can_be_read_and_updated(self):
        class NoCustomPolicyClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.environment = {
                    "name":"m3-evaluator",
                    "updated_at":"2026-12-13T16:00:00Z",
                    "protection_rules":[],
                    "deployment_branch_policy":None,
                    "can_admins_bypass":True,
                }
                self.branch_policies=[]
                self.next_policy_id=1

            def get(self,path):
                if path.endswith("/environments/m3-evaluator"):
                    return json.loads(json.dumps(self.environment))
                return super().get(path)

            def paginate(self,path):
                if path.endswith("/environments/m3-evaluator/deployment-branch-policies"):
                    policy=self.environment.get("deployment_branch_policy")
                    if not isinstance(policy,dict) or policy.get("custom_branch_policies") is not True:
                        raise GitHubAPIError(404,"deployment branch policy endpoint is disabled")
                    return json.loads(json.dumps(self.branch_policies))
                return super().paginate(path)

            def request(self,method,path,payload=None,**kwargs):
                if path.endswith("/environments/m3-evaluator") and method=="PUT":
                    self.environment.update(payload)
                    self.environment["updated_at"]="2026-12-13T17:00:00Z"
                    rules=[]
                    if payload["wait_timer"]:
                        rules.append({"type":"wait_timer","wait_timer":payload["wait_timer"]})
                    if payload["reviewers"]:
                        rules.append({"type":"required_reviewers","reviewers":payload["reviewers"]})
                    self.environment["protection_rules"]=rules
                    return dict(self.environment),{}
                if path.endswith("/environments/m3-evaluator/deployment-branch-policies") and method=="POST":
                    item={"id":self.next_policy_id,"name":payload["name"]}
                    self.next_policy_id+=1
                    self.branch_policies.append(item)
                    return dict(item),{}
                return super().request(method,path,payload,**kwargs)

        client=NoCustomPolicyClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            inspected=execute(request("rest.environments.get",{"environment_name":"m3-evaluator"}),"app-token")
            self.assertEqual(inspected["data"]["branch_policies"],[])
            updated=execute(request("rest.environments.update",{
                "environment_name":"m3-evaluator",
                "expected_updated_at":inspected["data"]["environment"]["updated_at"],
                "expected_config_sha256":inspected["data"]["config_sha256"],
                "expected_branch_policies":[],
                "wait_timer":0,
                "prevent_self_review":False,
                "reviewers":[],
                "deployment_branch_policy":{"protected_branches":False,"custom_branch_policies":True},
                "branch_policies":[{"name":"research/reboot-core","type":"branch"}],
                "can_admins_bypass":False,
            }),"app-token")
        self.assertEqual(updated["data"]["branch_policies"],[{"id":1,"name":"research/reboot-core"}])
        self.assertEqual(updated["data"]["branch_policy_types_submitted"],[{"name":"research/reboot-core","type":"branch"}])
        self.assertFalse(updated["data"]["branch_policy_types_verified"])
        self.assertFalse(updated["data"]["environment"]["can_admins_bypass"])

    def test_environment_with_enabled_custom_policy_fails_closed_on_404(self):
        class MissingCustomPolicyClient(FakeClient):
            def get(self,path):
                if path.endswith("/environments/enabled-policy"):
                    return {
                        "name":"enabled-policy",
                        "updated_at":"2026-12-13T16:00:00Z",
                        "protection_rules":[],
                        "deployment_branch_policy":{"protected_branches":False,"custom_branch_policies":True},
                        "can_admins_bypass":False,
                    }
                return super().get(path)

            def paginate(self,path):
                if path.endswith("/environments/enabled-policy/deployment-branch-policies"):
                    raise GitHubAPIError(404,"missing enabled policy inventory")
                return super().paginate(path)

        with patch("gateway.api_executor.GitHubClient",return_value=MissingCustomPolicyClient()):
            with self.assertRaises(GitHubAPIError):
                execute(request("rest.environments.get",{"environment_name":"enabled-policy"}),"app-token")

    def test_environment_delete_requires_no_deployments_or_workflow_references(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            result=execute(request("rest.environments.delete",self._delete_params()),"app-token")
        self.assertEqual(result["status"],"ok")
        self.assertTrue(result["data"]["deleted"])
        self.assertTrue(result["data"]["verified"])
        self.assertTrue(client.deleted_environment)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_environment_delete_refuses_workflow_references_and_deployment_records(self):
        for reference,deployment in ((True,False),(False,True)):
            client=FakeClient()
            client.environment_referenced=reference
            client.environment_has_deployments=deployment
            with self.subTest(reference=reference,deployment=deployment), patch("gateway.api_executor.GitHubClient",return_value=client):
                with self.assertRaises(TaskError):
                    execute(request("rest.environments.delete",self._delete_params()),"app-token")
            self.assertFalse(client.deleted_environment)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_environment_delete_revalidates_default_branch_and_environment(self):
        for changed_branch,changed_environment in ((True,False),(False,True)):
            client=FakeClient()
            client.default_branch_moved=changed_branch
            client.environment_changed_during_preflight=changed_environment
            with self.subTest(changed_branch=changed_branch,changed_environment=changed_environment), patch("gateway.api_executor.GitHubClient",return_value=client):
                with self.assertRaises(TaskError):
                    execute(request("rest.environments.delete",self._delete_params()),"app-token")
            self.assertFalse(client.deleted_environment)


class PaginatedGraphQLClient(FakeClient):
    def __init__(self, total_pages=2, repeat_cursor=False):
        super().__init__()
        self.graphql_page = 0
        self.total_pages = total_pages
        self.repeat_cursor = repeat_cursor

    def request(self, method, path, payload=None, **kwargs):
        if path == "/graphql":
            self.calls.append((method, path, payload, kwargs))
            self.graphql_page += 1
            has_next = self.graphql_page < self.total_pages
            cursor = "cursor-1" if self.repeat_cursor else f"cursor-{self.graphql_page}"
            return {"data": {"repository": {"labels": {
                "nodes": [{"name": f"label-{self.graphql_page}"}],
                "pageInfo": {"hasNextPage": has_next, "endCursor": cursor if has_next else None},
            }}}}, {"x-ratelimit-remaining": "4999", "x-ratelimit-reset": "1796788800"}
        return super().request(method, path, payload, **kwargs)


class CollaboratorPermissionExecutionTests(unittest.TestCase):
    def test_collaborator_permission_returns_minimized_identity_bound_result(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "GET", "path": "/collaborators/example-user/permission",
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["data"], {
            "permission": "admin",
            "role_name": "admin",
            "user": {"login": "example-user", "id": 1234},
        })
        self.assertNotIn("email", json.dumps(result))
        self.assertEqual(client.calls[0][1], "/repos/example-org/example-repo/collaborators/example-user/permission")

    def test_collaborator_permission_rejects_response_for_another_user(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "does not match the requested user"):
                execute(request("rest.request", {
                    "method": "GET", "path": "/collaborators/mismatched-user/permission",
                }), "app-token")


class TargetBranchPolicyExecutionTests(unittest.TestCase):
    def test_branch_creation_reverifies_pinned_source_before_mutation_and_returns_evidence(self):
        target = "mojtaba-arvin/ai-service-marketplace"
        pin = "1c491eef3a34d8d7d9fc764909cfd3bbf7531bac"
        source = (Path(__file__).parent / "fixtures" / "ai-service-marketplace-validate_branch_name.py").read_bytes()
        encoded = base64.b64encode(source).decode("ascii")
        branch_name = "work/issue-19336-execution"

        class TargetPolicyClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.events = []

            def get(self, path):
                self.get_calls.append(path)
                self.events.append(("GET", path))
                if path == f"/repos/{target}":
                    return {"full_name": target, "default_branch": "main", "private": False}
                if path == f"/repos/{target}/contents/scripts/validate_branch_name.py?ref=main":
                    return {
                        "type": "file",
                        "encoding": "base64",
                        "sha": pin,
                        "content": encoded,
                    }
                if path == f"/repos/{target}/git/ref/heads/{branch_name}":
                    return {
                        "ref": f"refs/heads/{branch_name}",
                        "object": {"type": "commit", "sha": SHA},
                    }
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                self.events.append((method, path))
                if method == "POST" and path.endswith("/git/refs"):
                    self.calls.append((method, path, payload, kwargs))
                    return {"ref": payload["ref"], "object": {"sha": payload["sha"]}}, {}
                return super().request(method, path, payload, **kwargs)

        client = TargetPolicyClient()
        params = {
            "method": "POST",
            "path": "/git/refs",
            "body": {"ref": f"refs/heads/{branch_name}", "sha": SHA},
            "expected_policy_blob_sha": pin,
        }
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", params, repository=target), "app-token")

        self.assertEqual(result["status"], "ok")
        evidence = result["data"]["branch_policy_evidence"]
        self.assertTrue(evidence["verified"])
        self.assertEqual(evidence["source_blob_sha"], pin)
        self.assertEqual(evidence["source_ref"], "main")
        self.assertEqual(evidence["matched_rule_id"], "issue-execution")
        mutation_index = next(i for i, event in enumerate(client.events) if event[0] == "POST")
        source_index = next(
            i for i, event in enumerate(client.events)
            if event[0] == "GET" and "/contents/scripts/validate_branch_name.py?" in event[1]
        )
        self.assertLess(source_index, mutation_index)

    def test_changed_target_policy_source_blocks_branch_creation_before_post(self):
        target = "mojtaba-arvin/ai-service-marketplace"
        pin = "1c491eef3a34d8d7d9fc764909cfd3bbf7531bac"

        class ChangedPolicyClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.events = []

            def get(self, path):
                self.get_calls.append(path)
                self.events.append(("GET", path))
                if path == f"/repos/{target}":
                    return {"full_name": target, "default_branch": "main", "private": False}
                if "/contents/scripts/validate_branch_name.py?" in path:
                    return {
                        "type": "file",
                        "encoding": "base64",
                        "sha": "0" * 40,
                        "content": base64.b64encode(b"changed").decode("ascii"),
                    }
                return super().get(path)

        client = ChangedPolicyClient()
        params = {
            "method": "POST",
            "path": "/git/refs",
            "body": {"ref": "refs/heads/work/issue-19336-execution", "sha": SHA},
            "expected_policy_blob_sha": pin,
        }
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "live target validator source does not match the pinned blob"):
                execute(request("rest.request", params, repository=target), "app-token")

        self.assertFalse(any(event[0] == "POST" for event in client.events))


class GenericRestRateLimitExecutionTests(unittest.TestCase):
    def test_rest_secondary_rate_limit_is_structured_without_retry(self):
        class Limited(FakeClient):
            def request(self, method, path, payload=None, **kwargs):
                self.calls.append((method, path, payload, kwargs))
                raise GitHubAPIError(403, "You have exceeded a secondary rate limit", {
                    "Retry-After": "45", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1796788800",
                })
        client = Limited()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "GET", "path": "/issues/1", "query": {},
            }), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "RATE_LIMITED")
        self.assertEqual(result["data"]["rate_limit"]["retry_after"], "45")
        self.assertEqual(len(client.calls), 1)

    def test_rest_permission_denial_is_not_misclassified_as_rate_limit(self):
        class Denied(FakeClient):
            def request(self, method, path, payload=None, **kwargs):
                self.calls.append((method, path, payload, kwargs))
                raise GitHubAPIError(403, "Resource not accessible by integration", {
                    "X-RateLimit-Remaining": "4999",
                })
        client = Denied()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "GET", "path": "/issues/1", "query": {},
            }), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "FORBIDDEN")
        self.assertEqual(len(client.calls), 1)


class ProcessPauseFakeClient(FakeClient):
    def __init__(self, value=None, *, mismatch_after_write=False, deny=False):
        super().__init__()
        self.pause_exists = value is not None
        self.pause_value = value
        self.mismatch_after_write = mismatch_after_write
        self.pause_reads = 0
        self.deny = deny

    def get(self, path):
        if path.endswith("/actions/variables/NEW_WORK_PAUSED"):
            self.get_calls.append(path)
            if self.deny:
                raise GitHubAPIError(403, "Resource not accessible by integration")
            self.pause_reads += 1
            if not self.pause_exists:
                raise GitHubAPIError(404, "Not Found")
            value = self.pause_value
            if self.mismatch_after_write and self.pause_reads >= 2:
                value = "false" if value == "true" else "true"
            return {"name": "NEW_WORK_PAUSED", "value": value}
        return super().get(path)

    def request(self, method, path, payload=None, **kwargs):
        if path.endswith("/actions/variables") and method == "POST":
            self.calls.append((method, path, payload, kwargs))
            if self.pause_exists:
                raise GitHubAPIError(422, "Validation Failed")
            self.pause_exists = True
            self.pause_value = payload["value"]
            return {"name": "NEW_WORK_PAUSED", "value": self.pause_value}, {}
        if path.endswith("/actions/variables/NEW_WORK_PAUSED") and method == "PATCH":
            self.calls.append((method, path, payload, kwargs))
            if not self.pause_exists:
                raise GitHubAPIError(404, "Not Found")
            self.pause_value = payload["value"]
            return {"name": "NEW_WORK_PAUSED", "value": self.pause_value}, {}
        return super().request(method, path, payload, **kwargs)


class ProcessPauseExecutionTests(unittest.TestCase):
    def test_get_missing_process_pause_returns_unconfigured_boolean_state(self):
        client = ProcessPauseFakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("repository.process_pause.get", {}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"], {
            "variable_name": "NEW_WORK_PAUSED",
            "exists": False,
            "paused": False,
            "verified": True,
        })
        self.assertEqual(client.calls, [])

    def test_get_process_pause_returns_only_minimized_boolean_state(self):
        client = ProcessPauseFakeClient("true")
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("repository.process_pause.get", {}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"], {
            "variable_name": "NEW_WORK_PAUSED",
            "exists": True,
            "paused": True,
            "verified": True,
        })
        self.assertNotIn("value", result["data"])

    def test_set_missing_process_pause_creates_and_verifies_exact_boolean(self):
        client = ProcessPauseFakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("repository.process_pause.set", {"value": True}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["paused"], True)
        self.assertTrue(result["data"]["created"])
        self.assertTrue(result["data"]["changed"])
        self.assertTrue(result["data"]["verified"])
        self.assertEqual([call[0] for call in client.calls], ["POST"])
        self.assertEqual(client.calls[0][2], {"name": "NEW_WORK_PAUSED", "value": "true"})

    def test_set_existing_process_pause_updates_and_verifies(self):
        client = ProcessPauseFakeClient("false")
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("repository.process_pause.set", {"value": True}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["paused"], True)
        self.assertFalse(result["data"]["created"])
        self.assertTrue(result["data"]["changed"])
        self.assertTrue(result["data"]["verified"])
        self.assertEqual([call[0] for call in client.calls], ["PATCH"])
        self.assertEqual(client.calls[0][2], {"name": "NEW_WORK_PAUSED", "value": "true"})

    def test_set_same_process_pause_is_idempotent(self):
        client = ProcessPauseFakeClient("true")
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("repository.process_pause.set", {"value": True}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data"]["changed"])
        self.assertFalse(result["data"]["created"])
        self.assertEqual(client.calls, [])

    def test_set_process_pause_fails_closed_on_readback_mismatch(self):
        client = ProcessPauseFakeClient("false", mismatch_after_write=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client), self.assertRaises(TaskError):
            execute(request("repository.process_pause.set", {"value": True}), "app-token")
        self.assertEqual(client.pause_value, "true")

    def test_process_pause_permission_denial_is_not_treated_as_missing(self):
        client = ProcessPauseFakeClient(deny=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client), self.assertRaises(GitHubAPIError) as raised:
            execute(request("repository.process_pause.get", {}), "app-token")
        self.assertEqual(raised.exception.status, 403)


class GraphQLRateLimitExecutionTests(unittest.TestCase):
    def test_graphql_secondary_rate_limit_is_structured_and_never_retried(self):
        class Limited(FakeClient):
            def request(self, method, path, payload=None, **kwargs):
                if path == "/graphql":
                    self.calls.append((method, path, payload, kwargs))
                    raise GitHubAPIError(403, "You have exceeded a secondary rate limit", {
                        "Retry-After": "60", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1796788800",
                    })
                return super().request(method, path, payload, **kwargs)
        client = Limited()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self_query_request(), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "RATE_LIMITED")
        self.assertEqual(result["data"]["rate_limit"]["retry_after"], "60")
        self.assertEqual(len(client.calls), 1)

    def test_graphql_permission_denial_is_not_misclassified_as_rate_limit(self):
        class Denied(FakeClient):
            def request(self, method, path, payload=None, **kwargs):
                if path == "/graphql":
                    self.calls.append((method, path, payload, kwargs))
                    raise GitHubAPIError(403, "Resource not accessible by integration", {
                        "X-RateLimit-Remaining": "4999",
                    })
                return super().request(method, path, payload, **kwargs)
        client = Denied()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self_query_request(), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "FORBIDDEN")
        self.assertEqual(len(client.calls), 1)


def self_query_request():
    query = "query RepoMeta($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { name } }"
    return request("graphql.request", {
        "query": query, "variables": {"owner": "example-org", "name": "example-repo"},
        "permissions": {"metadata": "read"},
    })


class GenericGraphQLPaginationExecutionTests(unittest.TestCase):
    def pagination_request(self, max_pages=5):
        query = "query RepoLabels($owner: String!, $name: String!, $first: Int!, $after: String) { repository(owner: $owner, name: $name) { labels(first: $first, after: $after) { nodes { name } pageInfo { hasNextPage endCursor } } } }"
        return request("graphql.request", {
            "query": query,
            "variables": {"owner": "example-org", "name": "example-repo", "first": 1, "after": None},
            "permissions": {"issues": "read"},
            "pagination": {"connection_path": ["repository", "labels"], "after_variable": "after",
                           "first_variable": "first", "max_pages": max_pages},
        })

    def test_graphql_cursor_helper_fetches_all_pages_and_preserves_rate_limit_headers(self):
        client = PaginatedGraphQLClient(total_pages=2)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self.pagination_request(), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["pagination"]["complete"])
        self.assertEqual(result["data"]["pagination"]["page_count"], 2)
        self.assertEqual(len(result["data"]["pages"]), 2)
        self.assertEqual(client.calls[1][2]["variables"]["after"], "cursor-1")
        self.assertEqual(result["data"]["pages"][0]["rate_limit"]["x-ratelimit-remaining"], "4999")

    def test_graphql_cursor_helper_returns_explicit_partial_result_at_page_limit(self):
        client = PaginatedGraphQLClient(total_pages=3)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self.pagination_request(max_pages=1), "app-token")
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["data"]["pagination"]["complete"])
        self.assertEqual(result["data"]["pagination"]["next_cursor"], "cursor-1")
        self.assertEqual(result["data"]["pagination"]["page_count"], 1)

    def test_graphql_cursor_helper_rejects_repeated_cursor(self):
        client = PaginatedGraphQLClient(total_pages=3, repeat_cursor=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "repeated cursor"):
                execute(self.pagination_request(), "app-token")


class GenericRestPagesExecutionTests(unittest.TestCase):
    def test_pages_create_and_update_verify_fixed_endpoint_readback(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            created = execute(request("rest.request", {
                "method": "POST", "path": "/pages", "body": {"build_type": "workflow"},
            }), "app-token")
            updated = execute(request("rest.request", {
                "method": "PUT", "path": "/pages",
                "body": {"build_type": "workflow", "cname": "agentnative.cv", "https_enforced": True},
            }), "app-token")
        self.assertTrue(created["data"]["verified"])
        self.assertTrue(updated["data"]["verified"])
        self.assertEqual(created["data"]["readback"]["build_type"], "workflow")
        self.assertEqual(updated["data"]["readback"]["build_type"], "workflow")
        self.assertEqual(updated["data"]["readback"]["cname"], "agentnative.cv")
        self.assertIs(updated["data"]["readback"]["https_enforced"], True)
        self.assertIn("/repos/example-org/example-repo/pages", client.get_calls)
        pages_mutations = [call for call in client.calls if call[1].endswith("/pages") and call[0] in {"POST", "PUT"}]
        self.assertEqual(pages_mutations[0][3].get("api_version"), None)
        self.assertEqual(pages_mutations[1][3].get("api_version"), "2026-03-10")

    def test_pages_create_fails_closed_when_readback_does_not_match(self):
        class MismatchedPagesReadback(FakeClient):
            def get(self, path):
                if path.endswith("/pages"):
                    self.get_calls.append(path)
                    return {"build_type": "legacy"}
                return super().get(path)

        client = MismatchedPagesReadback()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "did not confirm requested build_type"):
                execute(request("rest.request", {
                    "method": "POST", "path": "/pages", "body": {"build_type": "workflow"},
                }), "app-token")
        self.assertEqual(len([call for call in client.calls if call[0] == "POST" and call[1].endswith("/pages")]), 1)


class GenericRestRefAndContentsExecutionTests(unittest.TestCase):
    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_generic_ref_create_and_contents_put_read_back_on_selected_branch(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            created = execute(request("rest.request", {
                "method": "POST", "path": "/git/refs",
                "body": {"ref": "refs/heads/feat/issue-14626", "sha": SHA},
            }), "app-token")
            written = execute(request("rest.request", {
                "method": "PUT", "path": "/contents/gateway-acceptance.txt",
                "body": {"message": "gateway acceptance", "content": "Z2F0ZXdheQ==",
                         "branch": "feat/issue-14626"},
            }), "app-token")
        self.assertTrue(created["data"]["verified"])
        self.assertEqual(created["data"]["readback"]["object"]["sha"], SHA)
        self.assertTrue(written["data"]["verified"])
        self.assertEqual(written["data"]["readback"]["sha"], "b" * 40)
        self.assertIn("/repos/example-org/example-repo/contents/gateway-acceptance.txt?ref=feat%2Fissue-14626",
                      client.get_calls)


class GenericGraphQLMutationExecutionTests(unittest.TestCase):
    def mutation_request(self, repository_id: str):
        query = "mutation CreateIssue($repositoryId: ID!, $title: String!, $body: String!) { createIssue(input: {repositoryId: $repositoryId, title: $title, body: $body}) { issue { number title } } }"
        return request("graphql.request", {
            "query": query,
            "variables": {"repositoryId": repository_id, "title": "temporary", "body": "acceptance"},
            "permissions": {"issues": "write"},
        })

    def test_graphql_mutation_is_bound_to_live_target_repository_node_id(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self.mutation_request("MDEwOlJlcG9zaXRvcnkx"), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["data"]["createIssue"]["issue"]["number"], 1234)
        graphql_calls = [call for call in client.calls if call[1] == "/graphql"]
        self.assertEqual(len(graphql_calls), 1)
        self.assertEqual(graphql_calls[0][0], "POST")

    def test_graphql_mutation_rejects_a_different_repository_node_id_before_network_write(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "does not match the exact target repository"):
                execute(self.mutation_request("MDEwOlJlcG9zaXRvcnky"), "app-token")
        self.assertFalse(any(path == "/graphql" for _, path, _, _ in client.calls))


class P0WorkflowExecutionTests(unittest.TestCase):
    def test_run_name_correlation_accepts_input_with_fallback_expression(self):
        workflow = "run-name: Ingestion / ${{ inputs.gateway_request_id || github.run_number }}\non:\n  workflow_dispatch:\n    inputs:\n      gateway_request_id:\n"
        self.assertTrue(_run_name_contains_request_input(workflow, "gateway_request_id"))
        self.assertFalse(_run_name_contains_request_input(workflow, "other_request_id"))


    def test_run_name_correlation_accepts_distinct_recovery_input(self):
        workflow = "run-name: Gateway queue / ${{ inputs.gateway_request_id || inputs.gateway_recovery_request_id || github.run_id }}\non:\n  workflow_dispatch:\n    inputs:\n      gateway_request_id:\n      gateway_recovery_request_id:\n"
        self.assertTrue(_run_name_contains_request_input(workflow, "gateway_request_id"))
        self.assertTrue(_run_name_contains_request_input(workflow, "gateway_recovery_request_id"))
        self.assertFalse(_run_name_contains_request_input(workflow, "other_request_id"))

    def test_batch_admission_recovery_workflow_supports_exact_gateway_run_correlation(self):
        workflow_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "gateway-inbox-batch-admission-recovery.yml"
        workflow = workflow_path.read_text(encoding="utf-8")
        self.assertTrue(_run_name_contains_request_input(workflow, "gateway_request_id"))
        for input_name in ("gateway_request_id", "source_issue_number", "actor_id", "actor_login"):
            self.assertTrue(_workflow_declares_dispatch_input(workflow, input_name), input_name)
        self.assertNotIn("schedule:", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("Manual recovery shares the single-writer queue lock", workflow)
        self.assertIn("group: gateway-inbox-state-reconciliation", workflow)
        queue_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "gateway-inbox-batch-queue.yml"
        queue = queue_path.read_text(encoding="utf-8")
        self.assertIn('cron: "*/5 * * * *"', queue)
        self.assertIn("run: python scripts/recover_gateway_batch_admissions.py", queue)
        self.assertIn("queue: max", queue)
    def test_workflow_dispatch_rejects_commit_sha_before_any_api_call(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "branch or tag name"):
                request("workflow.dispatch", {
                    "workflow": "ci.yml",
                    "ref": SHA,
                    "inputs": {},
                    "request_id_input": "gateway_request_id",
                })
        self.assertEqual(client.calls, [])
        self.assertEqual(client.get_calls, [])

    def test_workflow_dispatch_injects_authenticated_target_installation_id(self):
        client = FakeClient()
        params = {
            "workflow": "ci.yml",
            "ref": "main",
            "inputs": {"task_body": "trusted-bootstrap-repair:v1"},
            "request_id_input": "gateway_request_id",
            "source_issue_number_input": "gateway_source_issue_number",
            "actor_id_input": "gateway_requester_id",
            "actor_login_input": "gateway_requester_login",
            "installation_id_input": "gateway_installation_id",
        }
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result = execute(
                request("workflow.dispatch", params),
                "app-token",
                source_issue_number=18460,
                actor_id=6056661,
                actor_login="mojtaba-arvin",
                target_installation_id=987654,
            )
        self.assertEqual(result["status"], "dispatched")
        self.assertEqual(client.dispatch_payload["inputs"]["gateway_installation_id"], "987654")
        self.assertEqual(client.dispatch_payload["inputs"]["gateway_source_issue_number"], "18460")
        self.assertEqual(client.dispatch_payload["inputs"]["gateway_requester_id"], "6056661")
        self.assertEqual(client.dispatch_payload["inputs"]["gateway_requester_login"], "mojtaba-arvin")
        self.assertNotIn("installation_id", client.dispatch_payload["inputs"])


    def test_workflow_dispatch_uses_returned_run_details_without_post_dispatch_polling(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id"}), "app-token")
        self.assertEqual(result["status"], "dispatched")
        self.assertEqual(result["data"]["run_id"], 123)
        self.assertEqual(result["data"]["correlation_source"], "workflow_dispatch_response")
        self.assertTrue(any(path.endswith("/git/ref/heads/main") for path in client.get_calls))
        self.assertFalse(any("/commits/main" in path for path in client.get_calls))
        run_reads = [path for path in client.get_calls if "/runs?event=workflow_dispatch" in path]
        self.assertEqual(len(run_reads), 1)
        self.assertIn("per_page=20", run_reads[0])
        self.assertFalse(any("/runs?event=workflow_dispatch" in path for path in client.paginate_calls))
        self.assertTrue(client.dispatch_payload["return_run_details"])
        self.assertEqual(client.dispatch_api_version, "2026-03-10")
        self.assertTrue(any(path.endswith("/actions/runs/123") for path in client.get_calls))

    def test_tag_dispatch_validates_default_branch_workflow_and_correlates_tag_ref(self):
        class TagDispatch(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/v0.1.0"):
                    raise GitHubAPIError(404, "not found")
                response = super().get(path)
                if path.endswith("/actions/runs/123"):
                    response["head_branch"] = "v0.1.0"
                return response

        client = TagDispatch()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "v0.1.0", "inputs": {},
                "request_id_input": "gateway_request_id"}), "app-token")

        self.assertEqual(result["status"], "dispatched")
        self.assertEqual(result["data"]["target_ref"], "v0.1.0")
        self.assertEqual(result["data"]["head_sha"], SHA)
        self.assertTrue(any(path.endswith("/git/ref/tags/v0.1.0") for path in client.get_calls))
        self.assertFalse(any("/commits/v0.1.0" in path for path in client.get_calls))
        self.assertTrue(any(
            path.endswith("/contents/.github/workflows/ci.yml?ref=main")
            for path in client.get_calls
        ))
        self.assertFalse(any(
            path.endswith("/contents/.github/workflows/ci.yml?ref=v0.1.0")
            for path in client.get_calls
        ))

    def test_workflow_dispatch_waits_for_returned_run_details_readback(self):
        class DelayedRunReadback(FakeClient):
            def __init__(self):
                super().__init__()
                self.run_id_reads = 0

            def get(self, path):
                if path.endswith("/actions/runs/123"):
                    self.run_id_reads += 1
                    if self.run_id_reads <= 4:
                        raise GitHubAPIError(404, "run is not visible yet")
                return super().get(path)

        client = DelayedRunReadback()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep") as sleep:
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id"}), "app-token")

        self.assertEqual(result["status"], "dispatched")
        self.assertEqual(result["data"]["run_id"], 123)
        self.assertEqual(result["data"]["readback_attempts"], 5)
        self.assertEqual(client.run_id_reads, 5)
        self.assertEqual(sleep.call_count, 4)

    def test_workflow_dispatch_keeps_permanent_run_readback_404_unconfirmed(self):
        class MissingRun(FakeClient):
            def __init__(self):
                super().__init__()
                self.run_id_reads = 0

            def get(self, path):
                if path.endswith("/actions/runs/123"):
                    self.run_id_reads += 1
                    raise GitHubAPIError(404, "run not found")
                return super().get(path)

        client = MissingRun()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep") as sleep:
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id"}), "app-token")

        self.assertEqual(result["status"], "result_unconfirmed")
        self.assertEqual(result["data"]["run_id"], 123)
        self.assertEqual(result["data"]["run_url"], "https://github.com/example-org/example-repo/actions/runs/123")
        self.assertEqual(result["data"]["readback_attempts"], 5)
        self.assertEqual(result["data"]["readback_http_status"], 404)
        self.assertFalse(result["data"]["retry_authorized"])
        self.assertEqual(client.run_id_reads, 5)
        self.assertEqual(sleep.call_count, 4)
        dispatches = [call for call in client.calls if call[1].endswith("/actions/workflows/ci.yml/dispatches")]
        self.assertEqual(len(dispatches), 1)

    def test_workflow_dispatch_does_not_retry_non_404_run_readback_errors(self):
        class ForbiddenRun(FakeClient):
            def __init__(self):
                super().__init__()
                self.run_id_reads = 0

            def get(self, path):
                if path.endswith("/actions/runs/123"):
                    self.run_id_reads += 1
                    raise GitHubAPIError(403, "forbidden")
                return super().get(path)

        client = ForbiddenRun()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep") as sleep:
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id"}), "app-token")

        self.assertEqual(result["status"], "result_unconfirmed")
        self.assertEqual(result["data"]["readback_attempts"], 1)
        self.assertEqual(result["data"]["readback_http_status"], 403)
        self.assertFalse(result["data"]["retry_authorized"])
        self.assertEqual(client.run_id_reads, 1)
        self.assertEqual(sleep.call_count, 0)

    @patch("gateway.api_executor.time.sleep")
    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_workflow_dispatch_correlates_exact_run_id_from_response(self, _sleep):
        result = execute(request("workflow.dispatch", {
            "workflow": "ci.yml", "ref": "main", "inputs": {},
            "request_id_input": "gateway_request_id"}), "app-token")
        self.assertEqual(result["status"], "dispatched")
        self.assertEqual(result["data"]["run_id"], 123)
        self.assertEqual(result["data"]["head_sha"], SHA)
        self.assertEqual(result["data"]["repository"], REPO)
        self.assertEqual(result["data"]["workflow_id"], 77)
        self.assertEqual(result["data"]["workflow_path"], ".github/workflows/ci.yml")
        self.assertEqual(result["data"]["target_ref"], "main")
        self.assertEqual(result["data"]["run_url"], "https://github.com/example-org/example-repo/actions/runs/123")

    def test_workflow_dispatch_does_not_correlate_a_foreign_repository_run(self):
        class ForeignRepository(FakeClient):
            def get(self, path):
                response = super().get(path)
                if path.endswith("/actions/runs/123"):
                    response["repository"] = {"full_name": "other-org/other-repo"}
                return response
        with patch("gateway.api_executor.GitHubClient", ForeignRepository), patch("gateway.api_executor.time.sleep"):
            result = execute(request("workflow.dispatch", {"workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id"}), "app-token")
        self.assertEqual(result["status"], "result_unconfirmed")
        self.assertFalse(result["data"]["retry_authorized"])
        self.assertEqual(result["data"]["repository"], REPO)

    def test_workflow_dispatch_does_not_correlate_a_different_workflow_path(self):
        class WrongWorkflow(FakeClient):
            def get(self, path):
                response = super().get(path)
                if path.endswith("/actions/runs/123"):
                    response["path"] = ".github/workflows/other.yml@refs/heads/main"
                return response
        with patch("gateway.api_executor.GitHubClient", WrongWorkflow), patch("gateway.api_executor.time.sleep"):
            result = execute(request("workflow.dispatch", {"workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id"}), "app-token")
        self.assertEqual(result["status"], "result_unconfirmed")
        self.assertFalse(result["data"]["retry_authorized"])

    def test_workflow_dispatch_does_not_accept_mismatched_run_detail_urls(self):
        class MismatchedRunURL(FakeClient):
            def request(self, method, path, payload=None, **kwargs):
                response, headers = super().request(method, path, payload, **kwargs)
                if path.endswith("/actions/workflows/ci.yml/dispatches") and isinstance(response, dict):
                    response["html_url"] = "https://github.com/example-org/example-repo/actions/runs/124"
                return response, headers
        with patch("gateway.api_executor.GitHubClient", MismatchedRunURL), patch("gateway.api_executor.time.sleep"):
            result = execute(request("workflow.dispatch", {"workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id"}), "app-token")
        self.assertEqual(result["status"], "result_unconfirmed")
        self.assertFalse(result["data"]["retry_authorized"])

    def test_workflow_dispatch_falls_back_when_api_does_not_return_run_details(self):
        class LegacyDispatch(FakeClient):
            def request(self, method, path, payload=None, **kwargs):
                if path.endswith("/actions/workflows/ci.yml/dispatches"):
                    self.calls.append((method, path, payload, kwargs))
                    self.dispatch_payload = dict(payload or {})
                    self.dispatch_api_version = kwargs.get("api_version")
                    return None, {}
                return super().request(method, path, payload, **kwargs)
        client = LegacyDispatch()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id"}), "app-token")
        self.assertEqual(result["status"], "dispatched")
        self.assertEqual(result["data"]["run_id"], 123)
        self.assertEqual(result["data"]["correlation_source"], "run_name_fallback")

    def test_workflow_dispatch_encodes_boolean_and_number_inputs_as_rest_strings(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml",
                "ref": "main",
                "inputs": {"enabled": True, "disabled": False, "attempts": 2, "ratio": 0.5, "mode": "complete"},
                "request_id_input": "gateway_request_id",
            }), "app-token")
        self.assertEqual(result["status"], "dispatched")
        dispatch = next(call for call in client.calls if call[1].endswith("/actions/workflows/ci.yml/dispatches"))
        self.assertEqual(dispatch[2]["inputs"], {
            "enabled": "true", "disabled": "false", "attempts": "2", "ratio": "0.5",
            "mode": "complete", "gateway_request_id": "gateway-20261207-acceptance",
        })

    def test_workflow_dispatch_injects_authenticated_source_issue_and_actor_context(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml",
                "ref": "main",
                "inputs": {"gateway_permission_issue_number": "588"},
                "request_id_input": "gateway_request_id",
                "source_issue_number_input": "gateway_source_issue_number",
                "actor_id_input": "gateway_requester_id",
                "actor_login_input": "gateway_requester_login",
            }), "app-token", source_issue_number=600, actor_id=6056661, actor_login="mojtaba-arvin")
        self.assertEqual(result["status"], "dispatched")
        dispatch = next(call for call in client.calls if call[1].endswith("/actions/workflows/ci.yml/dispatches"))
        self.assertEqual(dispatch[2]["inputs"], {
            "gateway_permission_issue_number": "588",
            "gateway_request_id": "gateway-20261207-acceptance",
            "gateway_source_issue_number": "600",
            "gateway_requester_id": "6056661",
            "gateway_requester_login": "mojtaba-arvin",
        })

    def test_workflow_dispatch_rejects_undeclared_gateway_context_inputs(self):
        class MissingInputs(FakeClient):
            def get(self, path):
                if "/contents/.github/workflows/ci.yml" in path:
                    yaml = "run-name: ci / ${{ inputs.gateway_request_id }}\non:\n  workflow_dispatch:\n    inputs:\n      gateway_request_id:\n"
                    return {"content": base64.b64encode(yaml.encode()).decode()}
                return super().get(path)
        client = MissingInputs()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "does not declare Gateway-injected"):
                execute(request("workflow.dispatch", {
                    "workflow": "ci.yml", "ref": "main", "inputs": {},
                    "request_id_input": "gateway_request_id",
                    "source_issue_number_input": "gateway_source_issue_number",
                    "actor_id_input": "gateway_requester_id",
                    "actor_login_input": "gateway_requester_login",
                }), "app-token", source_issue_number=600, actor_id=6056661, actor_login="mojtaba-arvin")
        self.assertFalse(any(path.endswith("/actions/workflows/ci.yml/dispatches")
                             for _, path, _, _ in client.calls))

    def test_workflow_dispatch_rejects_missing_authenticated_source_context(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "source Issue context is unavailable"):
                execute(request("workflow.dispatch", {
                    "workflow": "ci.yml", "ref": "main", "inputs": {},
                    "request_id_input": "gateway_request_id",
                    "source_issue_number_input": "gateway_source_issue_number",
                    "actor_id_input": "gateway_requester_id",
                    "actor_login_input": "gateway_requester_login",
                }), "app-token")
        self.assertFalse(any(path.endswith("/actions/workflows/ci.yml/dispatches")
                             for _, path, _, _ in client.calls))

    def test_workflow_dispatch_waits_for_delayed_run_visibility(self):
        class Delayed(FakeClient):
            def request(self, method, path, payload=None, **kwargs):
                if path.endswith("/actions/workflows/ci.yml/dispatches"):
                    self.calls.append((method, path, payload, kwargs))
                    return None, {}
                return super().request(method, path, payload, **kwargs)

            def get(self, path):
                if path.endswith("/actions/workflows/ci.yml/runs?event=workflow_dispatch&per_page=20"):
                    self.workflow_runs_calls += 1
                    if self.workflow_runs_calls <= 4:
                        return {"workflow_runs": []}
                    return {"workflow_runs": [{"id": 123, "workflow_id": 77, "path": ".github/workflows/ci.yml@refs/heads/main",
                             "repository": {"full_name": REPO}, "head_branch": "main", "head_sha": SHA,
                             "display_title": "ci / gateway-20261207-acceptance",
                             "html_url": "https://github.com/example-org/example-repo/actions/runs/123"}]}
                return super().get(path)
        client=Delayed()
        with patch("gateway.api_executor.GitHubClient",return_value=client), patch("gateway.api_executor.time.sleep") as sleep:
            result=execute(request("workflow.dispatch",{
                "workflow":"ci.yml","ref":"main","inputs":{},"request_id_input":"gateway_request_id"
            }),"app-token")
        self.assertEqual(result["status"],"dispatched")
        self.assertEqual(result["data"]["run_id"],123)
        self.assertEqual(client.workflow_runs_calls,5)
        self.assertEqual(sleep.call_count,4)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_workflow_run_get_and_cancel_are_scoped_to_target_repository(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            observed = execute(request("workflow.run.get", {"run_id": 123}), "app-token")
            cancelled = execute(request("workflow.run.cancel", {"run_id": 123}), "app-token")
        self.assertEqual(observed["data"]["status"], "in_progress")
        self.assertEqual(cancelled["data"]["run_id"], 123)
        self.assertTrue(any(method == "POST" and path.endswith("/actions/runs/123/cancel")
                            for method, path, _, _ in client.calls))


    def test_workflow_cancel_force_cancels_only_orphaned_queued_run_with_zero_jobs(self):
        class OrphanedQueuedRun(FakeClient):
            def __init__(self):
                super().__init__()
                self.force_cancelled = False

            def get(self, path):
                if path.endswith("/actions/runs/123"):
                    return {
                        "id": 123,
                        "status": "completed" if self.force_cancelled else "queued",
                        "conclusion": "cancelled" if self.force_cancelled else None,
                        "head_sha": SHA,
                        "head_branch": "main",
                        "html_url": "https://github.com/example-org/example-repo/actions/runs/123",
                    }
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/actions/runs/123/jobs"):
                    return []
                return super().paginate(path)

            def request(self, method, path, payload=None, **kwargs):
                if path.endswith("/actions/runs/123/cancel"):
                    self.calls.append((method, path, payload, kwargs))
                    raise GitHubAPIError(409, "Cannot cancel a workflow run that has not been queued yet.")
                if path.endswith("/actions/runs/123/force-cancel"):
                    self.calls.append((method, path, payload, kwargs))
                    self.force_cancelled = True
                    return None, {}
                return super().request(method, path, payload, **kwargs)

        client=OrphanedQueuedRun()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result=execute(request("workflow.run.cancel", {"run_id":123}),"app-token")
        self.assertEqual(result["status"],"cancelled")
        self.assertTrue(result["data"]["cancelled"])
        self.assertTrue(any(method == "POST" and path.endswith("/actions/runs/123/force-cancel")
                            for method,path,_,_ in client.calls))

    def test_workflow_cancel_does_not_force_cancel_queued_run_with_jobs(self):
        class QueuedRunWithJobs(FakeClient):
            def __init__(self):
                super().__init__()
                self.force_cancelled = False

            def get(self, path):
                if path.endswith("/actions/runs/123"):
                    return {"id":123,"status":"queued","conclusion":None,"head_sha":SHA,
                            "head_branch":"main","html_url":"https://github.com/example-org/example-repo/actions/runs/123"}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/actions/runs/123/jobs"):
                    return [{"id":456,"name":"execute","status":"queued","conclusion":None}]
                return super().paginate(path)

            def request(self, method, path, payload=None, **kwargs):
                if path.endswith("/actions/runs/123/cancel"):
                    self.calls.append((method,path,payload,kwargs))
                    raise GitHubAPIError(409,"conflict")
                if path.endswith("/actions/runs/123/force-cancel"):
                    self.force_cancelled = True
                return super().request(method,path,payload,**kwargs)

        client=QueuedRunWithJobs()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(GitHubAPIError):
                execute(request("workflow.run.cancel", {"run_id":123}),"app-token")
        self.assertFalse(client.force_cancelled)

    def test_orphaned_workflow_run_delete_requires_closed_unmerged_pr_absent_branch_and_zero_jobs(self):
        branch = "fix/issue-136-pin-gateway-contracts"
        pr = {
            "number": 174,
            "state": "closed",
            "merged": False,
            "merged_at": None,
            "head": {"ref": branch, "sha": SHA, "repo": {"full_name": REPO}},
            "base": {"repo": {"full_name": REPO}},
        }

        class OrphanedRun(FakeClient):
            def __init__(self):
                super().__init__()
                self.deleted_run = False
                self.pr = dict(pr)

            def get(self, path):
                self.get_calls.append(path)
                if path.endswith("/actions/runs/123"):
                    if self.deleted_run:
                        raise GitHubAPIError(404, "not found")
                    return {
                        "id": 123,
                        "repository": {"full_name": REPO},
                        "event": "pull_request",
                        "status": "queued",
                        "conclusion": None,
                        "head_branch": branch,
                        "head_sha": SHA,
                        "path": ".github/workflows/policy.yml@refs/pull/174/merge",
                        "html_url": f"https://github.com/{REPO}/actions/runs/123",
                    }
                if path.endswith("/pulls/174"):
                    return self.pr
                if path.endswith("/git/ref/heads/" + branch):
                    raise GitHubAPIError(404, "not found")
                return super().get(path)

            def paginate(self, path):
                self.paginate_calls.append(path)
                if path.endswith("/actions/runs/123/jobs"):
                    return []
                return super().paginate(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "DELETE" and path.endswith("/actions/runs/123"):
                    self.calls.append((method, path, payload, kwargs))
                    self.deleted_run = True
                    return None, {}
                return super().request(method, path, payload, **kwargs)

        client = OrphanedRun()
        params = {
            "run_id": 123,
            "expected_head_branch": branch,
            "expected_head_sha": SHA,
            "source_pull_request_number": 174,
        }
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("workflow.run.delete_orphaned", params), "app-token")

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["deleted"])
        self.assertTrue(result["data"]["verified_absent"])
        self.assertEqual(result["data"]["assigned_job_count"], 0)
        self.assertEqual(result["data"]["outcome"], "deleted_and_verified_absent")
        self.assertTrue(client.deleted_run)
        self.assertEqual(
            sum(1 for method, path, _, _ in client.calls if method == "DELETE" and path.endswith("/actions/runs/123")),
            1,
        )
        self.assertGreaterEqual(sum(path.endswith("/actions/runs/123") for path in client.get_calls), 3)

    def test_orphaned_workflow_run_delete_fails_closed_for_each_unsafe_precondition(self):
        branch = "fix/issue-136-pin-gateway-contracts"
        base_pr = {
            "number": 174,
            "state": "closed",
            "merged": False,
            "merged_at": None,
            "head": {"ref": branch, "sha": SHA, "repo": {"full_name": REPO}},
            "base": {"repo": {"full_name": REPO}},
        }

        class UnsafeRun(FakeClient):
            def __init__(self, *, run_status="queued", head_sha=SHA, branch_exists=False, jobs=None, pr=None, change_on_second_read=False):
                super().__init__()
                self.run_status = run_status
                self.head_sha = head_sha
                self.branch_exists = branch_exists
                self.jobs = jobs or []
                self.pr = pr or dict(base_pr)
                self.delete_attempted = False
                self.change_on_second_read = change_on_second_read
                self.run_reads = 0

            def get(self, path):
                self.get_calls.append(path)
                if path.endswith("/actions/runs/123"):
                    self.run_reads += 1
                    status = "completed" if self.change_on_second_read and self.run_reads >= 2 else self.run_status
                    return {
                        "id": 123, "repository": {"full_name": REPO}, "event": "pull_request",
                        "status": status, "conclusion": None, "head_branch": branch,
                        "head_sha": self.head_sha, "path": ".github/workflows/policy.yml",
                    }
                if path.endswith("/pulls/174"):
                    return self.pr
                if path.endswith("/git/ref/heads/" + branch):
                    if self.branch_exists:
                        return {"object": {"sha": SHA}}
                    raise GitHubAPIError(404, "not found")
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/actions/runs/123/jobs"):
                    return self.jobs
                return super().paginate(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "DELETE" and path.endswith("/actions/runs/123"):
                    self.delete_attempted = True
                    raise AssertionError("unsafe workflow run must never be deleted")
                return super().request(method, path, payload, **kwargs)

        params = {
            "run_id": 123,
            "expected_head_branch": branch,
            "expected_head_sha": SHA,
            "source_pull_request_number": 174,
        }
        unsafe_clients = [
            UnsafeRun(run_status="in_progress"),
            UnsafeRun(head_sha="b" * 40),
            UnsafeRun(branch_exists=True),
            UnsafeRun(jobs=[{"id": 1, "status": "queued"}]),
            UnsafeRun(pr={**base_pr, "state": "open"}),
            UnsafeRun(pr={**base_pr, "merged": True, "merged_at": "2026-12-01T00:00:00Z"}),
            UnsafeRun(pr={**base_pr, "head": {**base_pr["head"], "sha": "c" * 40}}),
            UnsafeRun(change_on_second_read=True),
        ]
        for client in unsafe_clients:
            with self.subTest(client=client), patch("gateway.api_executor.GitHubClient", return_value=client):
                with self.assertRaises(TaskError):
                    execute(request("workflow.run.delete_orphaned", params), "app-token")
            self.assertFalse(client.delete_attempted)

    def test_orphaned_workflow_run_delete_returns_unconfirmed_without_retry_when_readback_remains(self):
        branch = "fix/issue-136-pin-gateway-contracts"
        class DeleteAcceptedButStillVisible(FakeClient):
            def __init__(self):
                super().__init__()
                self.delete_calls = 0

            def get(self, path):
                self.get_calls.append(path)
                if path.endswith("/actions/runs/123"):
                    return {
                        "id": 123, "repository": {"full_name": REPO}, "event": "pull_request",
                        "status": "queued", "conclusion": None, "head_branch": branch,
                        "head_sha": SHA,
                    }
                if path.endswith("/pulls/174"):
                    return {
                        "number": 174, "state": "closed", "merged": False, "merged_at": None,
                        "head": {"ref": branch, "sha": SHA, "repo": {"full_name": REPO}},
                        "base": {"repo": {"full_name": REPO}},
                    }
                if path.endswith("/git/ref/heads/" + branch):
                    raise GitHubAPIError(404, "not found")
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/actions/runs/123/jobs"):
                    return []
                return super().paginate(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "DELETE" and path.endswith("/actions/runs/123"):
                    self.delete_calls += 1
                    return None, {}
                return super().request(method, path, payload, **kwargs)

        client = DeleteAcceptedButStillVisible()
        params = {
            "run_id": 123,
            "expected_head_branch": branch,
            "expected_head_sha": SHA,
            "source_pull_request_number": 174,
        }
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("workflow.run.delete_orphaned", params), "app-token")
        self.assertEqual(result["status"], "result_unconfirmed")
        self.assertFalse(result["data"]["deleted"])
        self.assertFalse(result["data"]["retry_authorized"])
        self.assertEqual(client.delete_calls, 1)

    def test_workflow_cancel_returns_result_unconfirmed_when_run_remains_active(self):
        class SlowCancellation(FakeClient):
            def request(self, method, path, payload=None, **kwargs):
                if path.endswith("/actions/runs/123/cancel"):
                    self.calls.append((method, path, payload, kwargs))
                    return None, {}
                return super().request(method, path, payload, **kwargs)

        client = SlowCancellation()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result = execute(request("workflow.run.cancel", {"run_id": 123}), "app-token")
        self.assertEqual(result["status"], "result_unconfirmed")
        self.assertFalse(result["data"]["cancelled"])
        self.assertEqual(result["data"]["outcome"], "cancellation_pending")
        self.assertEqual(result["data"]["repository"], REPO)
        self.assertEqual(result["data"]["workflow_id"], 77)
        self.assertEqual(result["data"]["workflow_path"], ".github/workflows/ci.yml")
        self.assertEqual(result["data"]["run_url"], "https://github.com/example-org/example-repo/actions/runs/123")
        self.assertFalse(result["data"]["retry_authorized"])
        self.assertEqual(result["data"]["status"], "in_progress")
        self.assertIn("has not reached a terminal state", result["warning"])
        self.assertEqual(sum(1 for method, path, _, _ in client.calls if path.endswith("/cancel")), 1)

    def test_workflow_cancel_reports_non_cancelled_terminal_run_as_ok(self):
        class AlreadySuccessful(FakeClient):
            def get(self, path):
                if path.endswith("/actions/runs/123"):
                    return {"id": 123, "status": "completed", "conclusion": "success",
                            "head_sha": SHA, "head_branch": "main",
                            "html_url": "https://github.com/example-org/example-repo/actions/runs/123"}
                return super().get(path)

        client = AlreadySuccessful()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("workflow.run.cancel", {"run_id": 123}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data"]["cancelled"])
        self.assertEqual(result["data"]["outcome"], "already_terminal")
        self.assertEqual(result["data"]["conclusion"], "success")
        self.assertFalse(any(method == "POST" and path.endswith("/cancel") for method, path, _, _ in client.calls))

    def test_workflow_cancel_waits_for_cancelled_terminal_conclusion(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep"):
            result=execute(request("workflow.run.cancel", {"run_id":123}),"app-token")
        self.assertEqual(result["status"],"cancelled")
        self.assertTrue(result["data"]["cancelled"])
        self.assertEqual(result["data"]["outcome"], "cancelled")
        self.assertEqual(result["data"]["conclusion"],"cancelled")


class P1RestCapabilityTests(unittest.TestCase):
    def test_nested_release_branch_delete_preserves_ref_path_separators_and_verifies_absence(self):
        branch = "release/0.1.1-rc.5"
        default_branch = "release/default"

        class NestedReleaseRef(FakeClient):
            def get(self, path):
                self.get_calls.append(path)
                if path == "/repos/example-org/example-repo":
                    return {"full_name": REPO, "default_branch": default_branch, "node_id": "MDEwOlJlcG9zaXRvcnkx"}
                if path.endswith("/git/ref/heads/" + branch):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": SHA}}
                if path.endswith("/git/ref/heads/" + default_branch):
                    return {"object": {"sha": SHA}}
                if path.endswith("/branches/" + branch):
                    return {"name": branch, "protected": False}
                if path.endswith("/compare/" + default_branch + "..." + branch):
                    return {"status": "identical", "ahead_by": 0, "behind_by": 0, "commits": [], "files": []}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": branch, "commit": {"sha": SHA}}]
                return super().paginate(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "DELETE" and path.endswith("/git/refs/heads/" + branch):
                    self.calls.append((method, path, payload, kwargs))
                    self.deleted_ref = True
                    return None, {}
                return super().request(method, path, payload, **kwargs)

        client = NestedReleaseRef()
        params = delete_params(ref="heads/" + branch)
        params["lifecycle_evidence"] = (
            f"Reviewed {branch} at {SHA}; no unique changes, linked issue work, or active workflows remain."
        )
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", params), "app-token")

        expected_ref_path = "/git/ref/heads/" + branch
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["deleted_ref"], "heads/" + branch)
        self.assertTrue(client.deleted_ref)
        self.assertGreaterEqual(sum(path.endswith(expected_ref_path) for path in client.get_calls), 3)
        self.assertTrue(any(path.endswith("/compare/" + default_branch + "..." + branch) for path in client.get_calls))
        self.assertTrue(any(path.endswith("/git/ref/heads/" + default_branch) for path in client.get_calls))
        # Path separators stay raw; query-parameter branch values remain percent-encoded.
        self.assertTrue(any("actions/runs?branch=release%2F0.1.1-rc.5" in path for path in client.get_calls))
        self.assertTrue(any(method == "DELETE" and path.endswith("/git/refs/heads/" + branch)
                            for method, path, _, _ in client.calls))

    def test_nested_release_ref_lookup_preserves_slashes_and_reports_observed_sha(self):
        observed_sha = "f" * 40

        class NestedReleaseRef(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/release/0.1.1-rc.5"):
                    self.nested_ref_path = path
                    return {"object": {"sha": observed_sha}}
                return super().get(path)

        client = NestedReleaseRef()
        params = delete_params(ref="heads/release/0.1.1-rc.5")
        params["lifecycle_evidence"] = (
            f"Reviewed release/0.1.1-rc.5 at {SHA}; no unique changes, linked issue work, or active workflows remain."
        )
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError) as raised:
                execute(request("rest.refs.delete", params), "app-token")

        self.assertTrue(client.nested_ref_path.endswith("/git/ref/heads/release/0.1.1-rc.5"))
        self.assertEqual(raised.exception.stage, "branch_ref_precondition")
        self.assertEqual(raised.exception.code, "STALE_BRANCH_SHA")
        self.assertIn(f"expected {SHA}", str(raised.exception))
        self.assertIn(f"observed {observed_sha}", str(raised.exception))

    def test_ref_delete_attaches_fixed_stage_to_forbidden_api_error(self):
        class DeniedRulesets(FakeClient):
            def paginate(self, path):
                if path.endswith("/rulesets?includes_parents=true"):
                    raise GitHubAPIError(403, "sensitive private response body", {
                        "X-Accepted-GitHub-Permissions": "administration=read"
                    })
                return super().paginate(path)

        client = DeniedRulesets()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(GitHubAPIError) as raised:
                execute(request("rest.refs.delete", {
                    **delete_params()
                }), "app-token")
        self.assertEqual(raised.exception.status, 403)
        self.assertEqual(raised.exception.stage, "active_ruleset_inventory")


    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_batch_authorized_default_branch_name_must_match_live_repository(self):
        params = delete_params()
        params["batch_authorization_issue_number"] = 123
        params["batch_authorization_sha256"] = "a" * 64
        params["batch_authorization_default_branch"] = "trunk"
        with self.assertRaisesRegex(TaskError, "live default-branch name differs"):
            execute(request("rest.refs.delete", params), "app-token")

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_owner_standing_policy_allows_guarded_delete_without_confirmation_fields(self):
        params = delete_params()
        params.pop("confirm_no_linked_issue_work")
        attestation = {
            "authorization_type": "owner_standing_policy",
            "policy_version": "owner-branch-lifecycle-authorization:v1",
            "policy_sha256": "d" * 64,
            "owner_id": 6056661,
            "owner_login": "mojtaba-arvin",
            "target_owner_login": "mojtaba-arvin",
            "non_atomic_sha_preflight_acknowledged": True,
        }
        result = execute(
            request("rest.refs.delete", params),
            "app-token",
            actor_id=6056661,
            actor_login="mojtaba-arvin",
            owner_standing_authorization=attestation,
        )
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")
        self.assertEqual(result["data"]["owner_standing_authorization"], attestation)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_safe_ref_delete_rejects_protection_and_verifies_absence(self):
        result = execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")
        self.assertFalse(result["data"]["atomic_sha_guard"])
        self.assertTrue(result["data"]["expected_sha_guard"])
        self.assertTrue(result["data"]["branch_inventory_complete"])
        self.assertTrue(result["data"]["open_issue_inventory_complete"])
        self.assertTrue(result["data"]["active_workflow_inventory_complete"])
        self.assertEqual(result["data"]["ahead_by"], 0)
        self.assertEqual(result["data"]["comparison_mode"], "merge_base")
        self.assertEqual(result["data"]["lifecycle_disposition"], "DELETE")

    def test_ref_delete_uses_bounded_search_for_branch_and_expected_sha(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(client.search_calls), 2)
        self.assertTrue(
            all(path.startswith("/search/issues?") and "per_page=20" in path for path in client.search_calls)
        )
        self.assertTrue(any("old-branch" in path for path in client.search_calls))
        self.assertTrue(any(SHA in path for path in client.search_calls))
        self.assertFalse(any("/issues?state=open&per_page=100" in path for path in client.paginate_calls))

    def test_ref_delete_fails_closed_when_dependency_search_is_incomplete(self):
        client = FakeClient()
        client.search_issue_incomplete = True
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError) as raised:
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertEqual(raised.exception.stage, "open_issue_dependency_inventory")
        self.assertEqual(raised.exception.code, "OPEN_ISSUE_DEPENDENCY_INVENTORY_INCOMPLETE")
        self.assertFalse(client.deleted_ref)

    def test_ref_delete_fails_closed_when_dependency_search_returns_foreign_repository_issue(self):
        client = FakeClient()
        client.open_issues = [{
            "number": 534,
            "title": "unrelated",
            "body": "",
            "repository_url": "https://api.github.com/repos/other-org/other-repo",
        }]
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError) as raised:
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertEqual(raised.exception.stage, "open_issue_dependency_inventory")
        self.assertEqual(raised.exception.code, "OPEN_ISSUE_DEPENDENCY_INVENTORY_INVALID")
        self.assertFalse(client.deleted_ref)

    def test_ref_delete_fails_closed_when_dependency_search_is_truncated(self):
        client = FakeClient()
        client.search_issue_total_count = 21
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError) as raised:
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertEqual(raised.exception.code, "OPEN_ISSUE_DEPENDENCY_INVENTORY_INCOMPLETE")
        self.assertFalse(client.deleted_ref)

    def test_ref_delete_ignores_only_trusted_machine_state_index_issues(self):
        state_issue = {
            "number": 530,
            "title": "chore: bootstrap pending-work state",
            "body": "orphaned branch heads/old-branch at " + SHA,
            "user": {"login": "github-actions[bot]"},
            "labels": [{"name": "bootstrap:state"}],
        }

        class StateIndex(FakeClient):
            def __init__(self):
                super().__init__()
                self.open_issues = [state_issue]

        for state_label in ("bootstrap:state", "gateway:state"):
            state_issue["labels"] = [{"name": state_label}]
            client = StateIndex()
            with self.subTest(state_label=state_label), patch(
                "gateway.api_executor.GitHubClient", return_value=client
            ):
                result = execute(request("rest.refs.delete", delete_params()), "app-token")
            self.assertEqual(result["status"], "ok")
            self.assertTrue(client.deleted_ref)
            self.assertEqual(result["data"]["ignored_machine_state_index_issue_count"], 1)

    def test_ref_delete_still_blocks_human_or_unlabelled_bot_issues(self):
        issues = [
            {
                "number": 531,
                "title": "follow-up for old-branch",
                "body": "branch SHA " + SHA,
                "user": {"login": "mojtaba-arvin"},
                "labels": [{"name": "bootstrap:state"}],
            },
            {
                "number": 532,
                "title": "automation references old-branch",
                "body": "branch SHA " + SHA,
                "user": {"login": "github-actions[bot]"},
                "labels": [{"name": "automation"}],
            },
        ]
        for issue in issues:
            class BlockingIssue(FakeClient):
                def __init__(self):
                    super().__init__()
                    self.open_issues = [issue]

            with self.subTest(issue=issue["number"]), patch(
                "gateway.api_executor.GitHubClient", return_value=BlockingIssue()
            ):
                with self.assertRaisesRegex(TaskError, "open Issue other than this deletion request"):
                    execute(request("rest.refs.delete", delete_params()), "app-token")

    def test_ref_delete_does_not_match_a_prefix_related_branch_as_a_dependency(self):
        target_branch = "fix/issue-6236-openstrategist-collector-bundle-identity"
        unrelated_issue = {
            "number": 533,
            "title": f"delete heads/{target_branch}-rebased",
            "body": f"the ref heads/{target_branch}-rebased has separate lifecycle evidence",
            "user": {"login": "mojtaba-arvin"},
            "labels": [],
        }

        class PrefixRelatedIssue(FakeClient):
            def __init__(self):
                super().__init__()
                self.open_issues = [unrelated_issue]

            def get(self, path):
                self.get_calls.append(path)
                if path.endswith("/git/ref/heads/" + target_branch):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": SHA}}
                if path.endswith("/branches/" + target_branch):
                    return {"name": target_branch, "protected": False}
                if path.endswith("/compare/main..." + target_branch):
                    return {"status": "identical", "ahead_by": 0, "behind_by": 0, "commits": [], "files": []}
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "DELETE" and path.endswith("/git/refs/heads/" + target_branch):
                    self.deleted_ref = True
                    return None, {}
                return super().request(method, path, payload, **kwargs)

            def paginate(self, path):
                if path.endswith("/issues?state=open&per_page=100"):
                    return [unrelated_issue]
                if path.endswith("/branches?per_page=100"):
                    return [{"name": target_branch, "commit": {"sha": SHA}}]
                return super().paginate(path)

        params = delete_params(
            ref="heads/" + target_branch,
            lifecycle_evidence=f"Reviewed heads/{target_branch} at {SHA}; no linked work remains.",
        )
        client = PrefixRelatedIssue()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", params), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(client.deleted_ref)

    def test_ref_delete_evaluates_full_ruleset_include_and_exclude_patterns(self):
        class MainOnly(FakeClient):
            def paginate(self, path):
                if path.endswith("/rulesets?includes_parents=true"):
                    return [{"id": 28862906, "target": "branch", "enforcement": "active"}]
                return super().paginate(path)
            def get(self, path):
                if path.endswith("/rulesets/28862906"):
                    return {"id": 28862906, "target": "branch", "enforcement": "active",
                            "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}}
                return super().get(path)
        client = MainOnly()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")

        class AllBranches(MainOnly):
            def get(self, path):
                if path.endswith("/rulesets/28862906"):
                    return {"id": 28862906, "target": "branch", "enforcement": "active",
                            "conditions": {"ref_name": {"include": ["~ALL"], "exclude": []}}}
                return super().get(path)
        with patch("gateway.api_executor.GitHubClient", return_value=AllBranches()):
            with self.assertRaises(Exception):
                execute(request("rest.refs.delete", delete_params()), "app-token")

        class UnknownConditions(MainOnly):
            def get(self, path):
                if path.endswith("/rulesets/28862906"):
                    return {"id": 28862906, "target": "branch", "enforcement": "active"}
                return super().get(path)
        with patch("gateway.api_executor.GitHubClient", return_value=UnknownConditions()):
            with self.assertRaises(Exception):
                execute(request("rest.refs.delete", delete_params()), "app-token")

    def test_ref_delete_rejects_sha_mismatch_before_mutation(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.refs.delete", delete_params(expected_sha="b" * 40)), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_rejects_unique_commits_even_when_sha_matches(self):
        class UniqueCommits(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    return {"object": {"sha": "b" * 40}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 3, "behind_by": 1,
                            "commits": [{}, {}, {}], "files": [{"filename": "unique-work.py"}]}
                if path.endswith("/git/trees/" + "d" * 40):
                    return {"truncated": False, "tree": [{"path": "unique-work.py", "type": "blob", "mode": "100644", "sha": "f" * 40}]}
                return super().get(path)
            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": "b" * 40}}]
                return super().paginate(path)
        client = UniqueCommits()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.refs.delete", delete_params(expected_sha="b" * 40)), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_accepts_exact_branch_head_merged_to_default_even_after_later_file_edits(self):
        branch_sha = "b" * 40
        merge_sha = "c" * 40

        class MergedBranchPR(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": branch_sha}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 1, "behind_by": 1,
                            "commits": [{"sha": branch_sha}], "files": [{"filename": "CHANGELOG.md"}]}
                if path.endswith("/compare/" + merge_sha + "...main"):
                    return {"status": "ahead", "ahead_by": 2, "behind_by": 0,
                            "merge_base_commit": {"sha": merge_sha}}
                if path.endswith("/git/trees/" + "c" * 40):
                    return {"truncated": False, "tree": [{"path": "CHANGELOG.md", "type": "blob",
                            "mode": "100644", "sha": "d" * 40}]}
                if path.endswith("/git/trees/" + "d" * 40):
                    return {"truncated": False, "tree": [{"path": "CHANGELOG.md", "type": "blob",
                            "mode": "100644", "sha": "e" * 40}]}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/commits/" + branch_sha + "/pulls?per_page=100"):
                    return [{"number": 5488, "merged_at": "2026-12-14T05:00:00Z",
                             "base": {"ref": "main"}, "head": {"sha": branch_sha},
                             "merge_commit_sha": merge_sha}]
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": branch_sha}}]
                return super().paginate(path)

        client = MergedBranchPR()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", delete_params(expected_sha=branch_sha)), "app-token")
        data = result["data"]
        self.assertTrue(client.deleted_ref)
        self.assertTrue(data["merged_pr_content_preserved"])
        self.assertEqual(data["merged_pr_number"], 5488)
        self.assertEqual(data["merged_pr_head_sha"], branch_sha)
        self.assertEqual(data["merged_pr_merge_commit_sha"], merge_sha)
        self.assertTrue(data["changed_paths_preserved"])
        self.assertFalse(data["unique_content_discarded"])

    def test_ref_delete_accepts_branch_ancestor_in_merged_pr_history(self):
        branch_sha = "b" * 40
        pr_head_sha = "d" * 40
        merge_sha = "c" * 40

        class AncestorMergedPR(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": branch_sha}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 1, "behind_by": 1,
                            "commits": [{"sha": branch_sha}], "files": [{"filename": "CHANGELOG.md"}]}
                if path.endswith("/compare/" + merge_sha + "...main"):
                    return {"status": "ahead", "ahead_by": 2, "behind_by": 0,
                            "merge_base_commit": {"sha": merge_sha}}
                if path.endswith("/git/trees/" + "c" * 40):
                    return {"truncated": False, "tree": [{"path": "CHANGELOG.md", "type": "blob",
                            "mode": "100644", "sha": "d" * 40}]}
                if path.endswith("/git/trees/" + "d" * 40):
                    return {"truncated": False, "tree": [{"path": "CHANGELOG.md", "type": "blob",
                            "mode": "100644", "sha": "e" * 40}]}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/commits/" + branch_sha + "/pulls?per_page=100"):
                    # GitHub's commit-associated PR endpoint proves this branch head
                    # is an ancestor commit included in the later merged PR.
                    return [{"number": 5493, "merged_at": "2026-12-14T05:20:00Z",
                             "base": {"ref": "main"}, "head": {"sha": pr_head_sha},
                             "merge_commit_sha": merge_sha}]
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": branch_sha}}]
                return super().paginate(path)

        client = AncestorMergedPR()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", delete_params(expected_sha=branch_sha)), "app-token")
        self.assertTrue(client.deleted_ref)
        self.assertTrue(result["data"]["merged_pr_content_preserved"])
        self.assertEqual(result["data"]["merged_pr_number"], 5493)
        self.assertEqual(result["data"]["merged_pr_head_sha"], pr_head_sha)

    def test_ref_delete_does_not_treat_unmerged_or_wrong_base_pr_as_preserved(self):
        branch_sha = "b" * 40
        merge_sha = "c" * 40

        class UnmergedOrWrongBasePR(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    return {"object": {"sha": branch_sha}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 1, "behind_by": 1,
                            "commits": [{"sha": branch_sha}], "files": [{"filename": "unique-work.py"}]}
                if path.endswith("/git/trees/" + "c" * 40):
                    return {"truncated": False, "tree": [{"path": "unique-work.py", "type": "blob",
                            "mode": "100644", "sha": "d" * 40}]}
                if path.endswith("/git/trees/" + "d" * 40):
                    return {"truncated": False, "tree": [{"path": "unique-work.py", "type": "blob",
                            "mode": "100644", "sha": "e" * 40}]}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/commits/" + branch_sha + "/pulls?per_page=100"):
                    return [
                        {"number": 10, "merged_at": None, "base": {"ref": "main"},
                         "head": {"sha": branch_sha}, "merge_commit_sha": merge_sha},
                        {"number": 11, "merged_at": "2026-12-14T05:00:00Z", "base": {"ref": "release"},
                         "head": {"sha": branch_sha}, "merge_commit_sha": merge_sha},
                    ]
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": branch_sha}}]
                return super().paginate(path)

        client = UnmergedOrWrongBasePR()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "branch has unique tree content not preserved"):
                execute(request("rest.refs.delete", delete_params(expected_sha=branch_sha)), "app-token")
        self.assertFalse(client.deleted_ref)

    def test_owner_standing_discard_requires_explicit_confirmation(self):
        branch_sha = "b" * 40

        class DiscardedUniqueCommits(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": branch_sha}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 3, "behind_by": 1,
                            "commits": [{}, {}, {}], "files": [{"filename": "unique-work.py"}]}
                if path.endswith("/git/trees/" + "d" * 40):
                    return {"truncated": False, "tree": [{"path": "unique-work.py", "type": "blob", "mode": "100644", "sha": "f" * 40}]}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": branch_sha}}]
                if path.endswith("/git/matching-refs/tags/archive/"):
                    return [{"ref": "refs/tags/" + tag, "object": {"sha": tag_sha, "type": "tag"}}]
                return super().paginate(path)

        params = delete_params(expected_sha=branch_sha)
        params.update(
            lifecycle_disposition="DISCARD",
            lifecycle_evidence="Unique content unique-work.py is obsolete and no longer wanted on old-branch at " + branch_sha + "; no active linked work remains.",
        )
        standing_authorization = {
            "authorization_type": "owner_standing_policy",
            "policy_version": "owner-branch-lifecycle-authorization:v1",
            "policy_sha256": "d" * 64,
            "owner_id": 6056661,
            "owner_login": "mojtaba-arvin",
            "target_owner_login": "mojtaba-arvin",
            "non_atomic_sha_preflight_acknowledged": True,
        }
        client = DiscardedUniqueCommits()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "branch has unique tree content not preserved"):
                execute(
                    request("rest.refs.delete", params), "app-token",
                    owner_standing_authorization=standing_authorization,
                )
        self.assertFalse(client.deleted_ref)

        params["confirm_unique_content_discard"] = True
        client = DiscardedUniqueCommits()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(
                request("rest.refs.delete", params), "app-token",
                owner_standing_authorization=standing_authorization,
            )
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")
        self.assertEqual(result["data"]["lifecycle_disposition"], "DISCARD")
        self.assertTrue(result["data"]["unique_content_discarded"])
        self.assertEqual(result["data"]["discarded_unique_paths"], ["unique-work.py"])
        self.assertFalse(result["data"]["changed_paths_preserved"])
        self.assertFalse(result["data"]["archive_tag_used"])

    def test_ref_delete_allows_changed_path_absent_from_both_complete_trees(self):
        branch_sha = "b" * 40
        default_sha = "c" * 40
        default_tree_sha = "d" * 40
        branch_tree_sha = "e" * 40

        class DeletedOnBothSides(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/main"):
                    return {"object": {"sha": default_sha}}
                if path.endswith("/git/ref/heads/old-branch"):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": branch_sha}}
                if path.endswith("/compare/main...old-branch"):
                    return {
                        "status": "diverged",
                        "ahead_by": 1,
                        "behind_by": 1,
                        "commits": [{}],
                        "files": [{"filename": "schemas/removed.schema.json"}],
                    }
                if path.endswith("/git/commits/" + default_sha):
                    return {"tree": {"sha": default_tree_sha}}
                if path.endswith("/git/commits/" + branch_sha):
                    return {"tree": {"sha": branch_tree_sha}}
                if path.endswith("/git/trees/" + default_tree_sha):
                    return {"truncated": False, "tree": []}
                if path.endswith("/git/trees/" + branch_tree_sha):
                    return {"truncated": False, "tree": []}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": branch_sha}}]
                return super().paginate(path)

        params = delete_params(
            expected_sha=branch_sha,
            expected_default_branch_sha=default_sha,
            lifecycle_evidence=(
                "Reviewed old-branch at " + branch_sha + " and main at " + default_sha
                + "; schemas/removed.schema.json is absent from both complete commit trees."
            ),
        )
        client = DeletedOnBothSides()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", params), "app-token")
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")
        self.assertTrue(result["data"]["changed_paths_preserved"])
        self.assertFalse(result["data"]["unique_content_discarded"])
        self.assertEqual(result["data"]["lifecycle_disposition"], "DELETE")

    def test_ref_delete_rejects_discard_when_no_unique_content_exists(self):
        params = delete_params()
        params.update(
            lifecycle_disposition="DISCARD",
            confirm_unique_content_discard=True,
            lifecycle_evidence="Owner explicitly discards old-branch at " + SHA + "; no unique paths remain.",
        )
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "no unique tree content"):
                execute(request("rest.refs.delete", params), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_allows_unique_content_with_exact_annotated_archive_tag(self):
        tag = "archive/issue-654-superseded-pr682-20261212"
        tag_sha = "c" * 40
        branch_sha = "b" * 40

        class ArchivedUniqueCommits(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": branch_sha}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 3, "behind_by": 1,
                            "commits": [{}, {}, {}], "files": [{"filename": "unique-work.py"}]}
                if path.endswith("/git/trees/" + "d" * 40):
                    return {"truncated": False, "tree": [{"path": "unique-work.py", "type": "blob", "mode": "100644", "sha": "f" * 40}]}
                if path.endswith("/git/tags/" + tag_sha):
                    return {
                        "tag": tag,
                        "object": {"type": "commit", "sha": branch_sha},
                        "message": "\n".join([
                            "Archive superseded branch head.",
                            "Ref: refs/heads/old-branch",
                            "Commit: " + branch_sha,
                            "Disposition: archive",
                            "Release: false",
                        ]),
                    }
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": branch_sha}}]
                if path.endswith("/git/matching-refs/tags/archive/"):
                    return [{"ref": "refs/tags/" + tag, "object": {"sha": tag_sha, "type": "tag"}}]
                return super().paginate(path)

        params = delete_params(expected_sha=branch_sha)
        params.update(archive_tag=tag, expected_archive_tag_sha=tag_sha)
        client = ArchivedUniqueCommits()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", params), "app-token")
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")
        self.assertTrue(result["data"]["archive_tag_verified"])
        self.assertTrue(result["data"]["archive_tag_used"])
        self.assertFalse(result["data"]["changed_paths_preserved"])
        self.assertEqual(result["data"]["archive_tag"], tag)
        self.assertEqual(result["data"]["archive_tag_object_sha"], tag_sha)
        self.assertEqual(result["data"]["archive_target_commit_sha"], branch_sha)
        self.assertFalse(any("/git/blobs/" in path for path in client.get_calls))

    def test_ref_delete_rejects_lightweight_or_mismatched_archive_tags(self):
        tag = "archive/issue-654"
        tag_sha = "c" * 40
        branch_sha = "b" * 40

        class InvalidArchiveTag(FakeClient):
            def __init__(self, mode):
                super().__init__()
                self.mode = mode

            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    return {"object": {"sha": branch_sha}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 3, "behind_by": 1,
                            "commits": [{}, {}, {}], "files": [{"filename": "unique-work.py"}]}
                if path.endswith("/git/trees/" + "d" * 40):
                    return {"truncated": False, "tree": [{"path": "unique-work.py", "type": "blob", "mode": "100644", "sha": "f" * 40}]}
                if path.endswith("/git/tags/" + tag_sha):
                    return {
                        "tag": tag,
                        "object": {"type": "commit", "sha": "d" * 40 if self.mode == "wrong_target" else branch_sha},
                        "message": "Ref: refs/heads/other-branch\nCommit: " + branch_sha + "\nDisposition: archive\nRelease: false",
                    }
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": branch_sha}}]
                if path.endswith("/git/matching-refs/tags/archive/"):
                    return [{"ref": "refs/tags/" + tag, "object": {"sha": tag_sha, "type": "commit" if self.mode == "lightweight" else "tag"}}]
                return super().paginate(path)

        for mode in ("lightweight", "wrong_target", "wrong_annotation"):
            params = delete_params(expected_sha=branch_sha)
            params.update(archive_tag=tag, expected_archive_tag_sha=tag_sha)
            client = InvalidArchiveTag(mode)
            with self.subTest(mode=mode), patch("gateway.api_executor.GitHubClient", return_value=client):
                with self.assertRaisesRegex(TaskError, "archive tag"):
                    execute(request("rest.refs.delete", params), "app-token")
            self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_allows_history_only_when_changed_path_entries_are_identical(self):
        class IntegratedHistory(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": "b" * 40}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 2, "behind_by": 1,
                            "commits": [{}, {}], "files": [{"filename": "README.md"}]}
                if path.endswith("/git/trees/" + "c" * 40):
                    return {"truncated": False, "tree": [
                        {"path": "README.md", "type": "blob", "mode": "100644", "sha": "e" * 40},
                        {"path": "later-base-only.md", "type": "blob", "mode": "100644", "sha": "f" * 40},
                    ]}
                if path.endswith("/git/trees/" + "d" * 40):
                    return {"truncated": False, "tree": [
                        {"path": "README.md", "type": "blob", "mode": "100644", "sha": "e" * 40},
                    ]}
                return super().get(path)
            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": "b" * 40}}]
                return super().paginate(path)
        client = IntegratedHistory()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", delete_params(expected_sha="b" * 40)), "app-token")
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")
        self.assertTrue(result["data"]["history_only"])
        self.assertTrue(result["data"]["changed_paths_preserved"])
        self.assertEqual(result["data"]["tree_inspection"], "bounded_path_scoped_nonrecursive")
        self.assertEqual(result["data"]["tree_lookup_count"], 2)
        self.assertFalse(any("?recursive=1" in path for path in client.get_calls))

    def test_ref_delete_resolves_nested_changed_paths_without_recursive_tree_reads(self):
        class NestedPath(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": "b" * 40}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 1, "behind_by": 1,
                            "commits": [{}], "files": [{"filename": "dir/sub/file.txt"}]}
                nested = {
                    "c" * 40: [{"path": "dir", "type": "tree", "mode": "040000", "sha": "1" * 40}],
                    "1" * 40: [{"path": "sub", "type": "tree", "mode": "040000", "sha": "2" * 40}],
                    "2" * 40: [{"path": "file.txt", "type": "blob", "mode": "100644", "sha": "e" * 40}],
                    "d" * 40: [{"path": "dir", "type": "tree", "mode": "040000", "sha": "3" * 40}],
                    "3" * 40: [{"path": "sub", "type": "tree", "mode": "040000", "sha": "4" * 40}],
                    "4" * 40: [{"path": "file.txt", "type": "blob", "mode": "100644", "sha": "e" * 40}],
                }
                for tree_sha, entries in nested.items():
                    if path.endswith("/git/trees/" + tree_sha):
                        return {"truncated": False, "tree": entries}
                return super().get(path)
            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": "b" * 40}}]
                return super().paginate(path)
        client = NestedPath()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", delete_params(expected_sha="b" * 40)), "app-token")
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")
        self.assertEqual(result["data"]["tree_lookup_count"], 6)
        self.assertFalse(any("?recursive=1" in path for path in client.get_calls))

    def test_ref_delete_checks_previous_filename_for_renames(self):
        class RenamePath(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    if self.deleted_ref:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": "b" * 40}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 1, "behind_by": 1,
                            "commits": [{}], "files": [{"filename": "new.txt", "previous_filename": "old.txt", "status": "renamed"}]}
                if path.endswith("/git/trees/" + "c" * 40):
                    return {"truncated": False, "tree": [
                        {"path": "old.txt", "type": "blob", "mode": "100644", "sha": "e" * 40},
                        {"path": "new.txt", "type": "blob", "mode": "100644", "sha": "f" * 40},
                    ]}
                if path.endswith("/git/trees/" + "d" * 40):
                    return {"truncated": False, "tree": [
                        {"path": "new.txt", "type": "blob", "mode": "100644", "sha": "f" * 40},
                    ]}
                return super().get(path)
            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": "b" * 40}}]
                return super().paginate(path)
        client = RenamePath()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.refs.delete", delete_params(expected_sha="b" * 40)), "app-token")
        self.assertFalse(client.deleted_ref)

    def test_ref_delete_queries_only_active_workflow_statuses_with_bounded_pages(self):
        class ActiveWorkflowInventory(FakeClient):
            def __init__(self):
                super().__init__()
                self.workflow_paths = []
            def get(self, path):
                if "/actions/runs?branch=" in path:
                    self.workflow_paths.append(path)
                    return {"total_count": 0, "workflow_runs": []}
                return super().get(path)
        client = ActiveWorkflowInventory()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")
        self.assertEqual(
            client.workflow_paths,
            ["/repos/example-org/example-repo/actions/runs?branch=old-branch&status=" + status + "&per_page=20"
             for status in ("queued", "in_progress", "waiting", "pending", "requested")],
        )

    def test_ref_delete_refuses_a_server_filtered_active_workflow_run(self):
        class ActiveWorkflowInventory(FakeClient):
            def __init__(self):
                super().__init__()
                self.workflow_paths = []
            def get(self, path):
                if "/actions/runs?branch=" in path:
                    self.workflow_paths.append(path)
                    if "status=in_progress" in path:
                        return {"total_count": 1, "workflow_runs": [
                            {"id": 77, "head_branch": "old-branch", "head_sha": SHA}
                        ]}
                    return {"total_count": 0, "workflow_runs": []}
                return super().get(path)
        client = ActiveWorkflowInventory()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "active or pending workflow run"):
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertFalse(client.deleted_ref)
        self.assertEqual(len(client.workflow_paths), 2)

    def test_ref_delete_ignores_active_runs_on_other_branches_and_mismatched_target_sha(self):
        class UnrelatedAndStaleRuns(FakeClient):
            def get(self, path):
                if "/actions/runs?branch=" in path:
                    if "status=queued" in path:
                        unrelated = [
                            {"id": 80 + index, "head_branch": f"unrelated-{index}", "head_sha": SHA}
                            for index in range(20)
                        ]
                        return {"total_count": 20, "workflow_runs": unrelated}
                    if "status=in_progress" in path:
                        return {"total_count": 1, "workflow_runs": [
                            {"id": 101, "head_branch": "old-branch", "head_sha": "b" * 40}
                        ]}
                    return {"total_count": 0, "workflow_runs": []}
                return super().get(path)
        client = UnrelatedAndStaleRuns()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(client.deleted_ref)

    def test_ref_delete_fails_closed_when_exact_branch_active_inventory_exceeds_bound(self):
        class OversizedActiveInventory(FakeClient):
            def get(self, path):
                if "/actions/runs?branch=" in path and "status=queued" in path:
                    return {"total_count": 21, "workflow_runs": [
                        {"id": 82, "head_branch": "old-branch", "head_sha": SHA}
                    ]}
                return super().get(path)
        client = OversizedActiveInventory()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "exact branch old-branch.*expected SHA.*page_count=1.*total_count=21"):
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertFalse(client.deleted_ref)
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_rejects_incomplete_comparison_window(self):
        class IncompleteCompare(FakeClient):
            def get(self, path):
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 2, "behind_by": 0,
                            "commits": [{}], "files": []}
                return super().get(path)
        client = IncompleteCompare()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_rejects_truncated_nonrecursive_path_tree(self):
        class TruncatedTree(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/old-branch"):
                    return {"object": {"sha": "b" * 40}}
                if path.endswith("/compare/main...old-branch"):
                    return {"status": "ahead", "ahead_by": 1, "behind_by": 0,
                            "commits": [{}], "files": [{"filename": "README.md"}]}
                if path.endswith("/git/trees/" + "c" * 40):
                    return {"truncated": True, "tree": []}
                return super().get(path)
            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return [{"name": "old-branch", "commit": {"sha": "b" * 40}}]
                return super().paginate(path)
        client = TruncatedTree()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.refs.delete", delete_params(expected_sha="b" * 40)), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_rejects_open_issue_dependency(self):
        class LinkedIssue(FakeClient):
            def __init__(self):
                super().__init__()
                self.open_issues = [{
                    "number": 61,
                    "title": "E-007 work",
                    "body": "Preserve old-branch until issue is complete.",
                    "repository_url": f"https://api.github.com/repos/{REPO}",
                }]
        client = LinkedIssue()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_ignores_its_own_source_issue_but_not_other_dependencies(self):
        class SourceIssue(FakeClient):
            def __init__(self):
                super().__init__()
                self.open_issues = [{
                    "number": 42,
                    "title": "retire old-branch",
                    "body": "request for old-branch",
                    "repository_url": f"https://api.github.com/repos/{REPO}",
                }]
        client = SourceIssue()
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch.dict(
            "os.environ", {"GATEWAY_SOURCE_ISSUE_NUMBER": "42"}
        ):
            result = execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertEqual(result["data"]["deleted_ref"], "heads/old-branch")

    def test_ref_delete_rejects_active_workflow_and_incomplete_branch_inventory(self):
        class ActiveWorkflow(FakeClient):
            def get(self, path):
                if "/actions/runs?branch=" in path:
                    return {"total_count": 1, "workflow_runs": [
                        {"id": 78, "head_branch": "old-branch", "head_sha": SHA, "pull_requests": []}
                    ]}
                return super().get(path)
        client = ActiveWorkflow()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

        class MissingBranch(FakeClient):
            def paginate(self, path):
                if path.endswith("/branches?per_page=100"):
                    return []
                return super().paginate(path)
        client = MissingBranch()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_revalidates_default_branch_sha_and_requires_lifecycle_evidence(self):
        class MovedDefault(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/heads/main") and self.default_branch_reads >= 1:
                    return {"object": {"sha": "c" * 40}}
                return super().get(path)
        client = MovedDefault()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.refs.delete", delete_params()), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

        with self.assertRaises(TaskError):
            request("rest.refs.delete", delete_params(lifecycle_evidence="not enough"))

    def test_ref_delete_rejects_protected_branch_and_open_pr(self):
        from gateway.api_executor import TaskError
        request_to_delete=request("rest.refs.delete", delete_params())
        class Protected(FakeClient):
            def get(self,path):
                if path.endswith("/branches/old-branch"):
                    return {"name": "old-branch", "protected": True}
                return super().get(path)
        with patch("gateway.api_executor.GitHubClient", return_value=Protected()):
            with self.assertRaises(TaskError):
                execute(request_to_delete,"app-token")
        class OpenPR(FakeClient):
            def paginate(self,path):
                if path.endswith("/pulls?state=open&per_page=100"):
                    return [{"head":{"ref":"old-branch"},"base":{"ref":"main"}}]
                return super().paginate(path)
        with patch("gateway.api_executor.GitHubClient", return_value=OpenPR()):
            with self.assertRaises(TaskError):
                execute(request_to_delete,"app-token")

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_label_create_reads_back_definition(self):
        result = execute(request("rest.labels.create", {"name": "bug", "color": "ff0000"}), "app-token")
        self.assertEqual(result["data"]["name"], "bug")

    def test_label_update_reads_back_renamed_definition(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.labels.update", {"name": "bug", "new_name": "bugfix"}), "app-token")
        self.assertEqual(result["data"]["name"], "bugfix")

    def test_label_delete_verifies_absence(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.labels.delete", {"name": "bug"}), "app-token")
        self.assertTrue(result["data"]["deleted"])

    def test_nested_tag_delete_preserves_ref_path_separators(self):
        tag = "release/0.1.1-rc.5"
        encoded = "release/0.1.1-rc.5"

        class NestedTagClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.deleted_tag = False

            def paginate(self, path):
                if path.endswith("/releases"):
                    return []
                return super().paginate(path)

            def get(self, path):
                self.get_calls.append(path)
                if path.endswith("/git/ref/tags/" + encoded):
                    if self.deleted_tag:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": "b" * 40}}
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                self.calls.append((method, path, payload, kwargs))
                if method == "DELETE" and path.endswith("/git/refs/tags/" + encoded):
                    self.deleted_tag = True
                    return None, {}
                return super().request(method, path, payload, **kwargs)

        client = NestedTagClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.tags.delete", {"tag": tag, "expected_sha": "b" * 40}), "app-token")

        self.assertEqual(result["status"], "ok")
        self.assertTrue(client.deleted_tag)
        self.assertTrue(any(path.endswith("/git/ref/tags/" + encoded) for path in client.get_calls))
        self.assertTrue(any(method == "DELETE" and path.endswith("/git/refs/tags/" + encoded)
                            for method, path, _, _ in client.calls))

    @patch("gateway.api_executor.time.sleep")
    def test_tag_delete_retries_stale_readback_without_replaying_delete(self, _sleep):
        class EventuallyConsistentTagClient(FakeClient):
            def paginate(self, path):
                if path.endswith("/releases"):
                    return []
                return super().paginate(path)
            def __init__(self):
                super().__init__()
                self.deleted_tag = False
                self.reads_after_delete = 0
            def get(self, path):
                if path.endswith("/git/ref/tags/v1.0"):
                    if not self.deleted_tag:
                        return {"object": {"sha": "b" * 40}}
                    self.reads_after_delete += 1
                    if self.reads_after_delete == 1:
                        return {"object": {"sha": "b" * 40}}
                    raise GitHubAPIError(404, "not found")
                return super().get(path)
            def request(self, method, path, payload=None, **kwargs):
                self.calls.append((method, path, payload, kwargs))
                if method == "DELETE" and path.endswith("/git/refs/tags/v1.0"):
                    self.deleted_tag = True
                    return None, {}
                return super().request(method, path, payload, **kwargs)
        client = EventuallyConsistentTagClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.tags.delete", {"tag": "v1.0", "expected_sha": "b" * 40}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(client.reads_after_delete, 2)
        self.assertEqual(sum(call[0] == "DELETE" for call in client.calls), 1)

    @patch("gateway.api_executor.time.sleep")
    def test_tag_delete_fails_closed_when_ref_persists(self, _sleep):
        class PersistentTagClient(FakeClient):
            def paginate(self, path):
                if path.endswith("/releases"):
                    return []
                return super().paginate(path)
            def get(self, path):
                if path.endswith("/git/ref/tags/v1.0"):
                    return {"object": {"sha": "b" * 40}}
                return super().get(path)
            def request(self, method, path, payload=None, **kwargs):
                self.calls.append((method, path, payload, kwargs))
                if method == "DELETE" and path.endswith("/git/refs/tags/v1.0"):
                    return None, {}
                return super().request(method, path, payload, **kwargs)
        client = PersistentTagClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.tags.delete", {"tag": "v1.0", "expected_sha": "b" * 40}), "app-token")
        self.assertEqual(sum(call[0] == "DELETE" for call in client.calls), 1)

    def test_tag_create_uses_immutable_tag_object_and_ref(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.tags.create", {
                "tag": "gateway-acceptance-20261214", "target_sha": SHA, "message": "test release", "idempotency_key": "tag-create-20261214-04"}), "app-token")
        self.assertEqual(result["data"]["tag"], "gateway-acceptance-20261214")
        self.assertTrue(result["data"]["verified"])
        tag_payload=next(payload for method,path,payload,_ in client.calls if method=="POST" and path.endswith("/git/tags"))
        self.assertEqual(tag_payload["object"],SHA)
        self.assertEqual(tag_payload["type"],"commit")
        self.assertNotIsInstance(tag_payload["object"],dict)
        self.assertTrue(any(path.endswith("/git/refs") and method == "POST"
                            for method, path, _, _ in client.calls))

    def test_nested_tag_create_reads_back_hierarchical_ref_without_encoding_slashes(self):
        tag = "archive/feature/nested-tag-proof"
        tag_object_sha = "b" * 40

        class NestedTagCreateClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.tag_ref_created = False

            def get(self, path):
                self.get_calls.append(path)
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                if path.endswith("/git/ref/tags/" + tag):
                    if not self.tag_ref_created:
                        raise GitHubAPIError(404, "not found")
                    return {"ref": "refs/tags/" + tag,
                            "object": {"sha": tag_object_sha, "type": "tag"}}
                if path.endswith("/git/tags/" + tag_object_sha):
                    return {"object": {"sha": SHA, "type": "commit"}}
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                self.calls.append((method, path, payload, kwargs))
                if method == "POST" and path.endswith("/git/tags"):
                    return {"sha": tag_object_sha}, {}
                if method == "POST" and path.endswith("/git/refs"):
                    self.tag_ref_created = True
                    return {"ref": "refs/tags/" + tag,
                            "object": {"sha": tag_object_sha, "type": "tag"}}, {}
                return super().request(method, path, payload, **kwargs)

        client = NestedTagCreateClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.tags.create", {
                "tag": tag, "target_sha": SHA, "message": "archive only",
                "idempotency_key": "nested-tag-create-20261223-01",
            }), "app-token")

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["tag_object_sha"], tag_object_sha)
        self.assertEqual(result["data"]["target_sha"], SHA)
        self.assertTrue(any(path.endswith("/git/ref/tags/" + tag) for path in client.get_calls))
        self.assertFalse(any("%2F" in path for path in client.get_calls))


    def test_version_tag_rejects_version_marker_mismatch_before_any_write(self):
        class VersionMarkerClient(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/tags/v1.2.3"):
                    raise GitHubAPIError(404, "not found")
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                if path.endswith("/contents/VERSION?ref=" + SHA):
                    return {"encoding": "base64", "content": "\n" + base64.b64encode(b"1.2.4\n").decode() + "\n"}
                return super().get(path)

        client = VersionMarkerClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.tags.create", {
                    "tag": "v1.2.3", "target_sha": SHA, "message": "release",
                    "idempotency_key": "tag-create-20261214-05",
                }), "app-token")
        self.assertFalse(any(method == "POST" for method, _, _, _ in client.calls))

    def test_version_tag_accepts_base64_transport_line_breaks(self):
        encoded = base64.b64encode(b"1.2.3\n").decode()
        variants = {
            "trailing_lf": encoded + "\n",
            "trailing_crlf": encoded + "\r\n",
            "wrapped_crlf": encoded[:8] + "\r\n" + encoded[8:] + "\n",
        }
        tag_object_sha = "b" * 40

        class VersionMarkerClient(FakeClient):
            def __init__(self, content):
                super().__init__()
                self.version_content = content
                self.tag_created = False

            def get(self, path):
                if path.endswith("/git/ref/tags/v1.2.3"):
                    if not self.tag_created:
                        raise GitHubAPIError(404, "not found")
                    return {"object": {"sha": tag_object_sha, "type": "tag"}}
                if path.endswith("/git/tags/" + tag_object_sha):
                    return {"object": {"sha": SHA, "type": "commit"}}
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                if path.endswith("/contents/VERSION?ref=" + SHA):
                    return {"encoding": "base64", "content": self.version_content}
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "POST" and path.endswith("/git/refs"):
                    self.calls.append((method, path, payload, kwargs))
                    self.tag_created = True
                    return {"ref": "refs/tags/v1.2.3", "object": {"sha": tag_object_sha}}, {}
                return super().request(method, path, payload, **kwargs)

        for label, content in variants.items():
            with self.subTest(format=label):
                client = VersionMarkerClient(content)
                with patch("gateway.api_executor.GitHubClient", return_value=client):
                    result = execute(request("rest.tags.create", {
                        "tag": "v1.2.3", "target_sha": SHA, "message": "release",
                        "idempotency_key": "tag-create-20261214-06",
                    }), "app-token")
                self.assertTrue(result["data"]["verified"])
                self.assertTrue(any(method == "POST" and path.endswith("/git/refs")
                                    for method, path, _, _ in client.calls))

    def test_release_create_accepts_wrapped_version_and_changelog_base64(self):
        tag_object_sha = "b" * 40
        version_b64 = base64.b64encode(b"1.2.3\n").decode()
        changelog = b"# Changelog\n\n## [1.2.3] - 2026-12-14\n\n### Fixed\n- Release metadata.\n"
        changelog_b64 = base64.b64encode(changelog).decode()
        wrapped_version = version_b64[:8] + "\r\n" + version_b64[8:] + "\n"
        wrapped_changelog = "\r\n".join(
            changelog_b64[index:index + 24] for index in range(0, len(changelog_b64), 24)
        ) + "\r\n"

        class ReleaseValidationClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.release = None

            def get(self, path):
                if path.endswith("/git/ref/tags/v1.2.3"):
                    return {"object": {"type": "tag", "sha": tag_object_sha}}
                if path.endswith("/git/tags/" + tag_object_sha):
                    return {"object": {"type": "commit", "sha": SHA}}
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                if path.endswith("/contents/VERSION?ref=" + SHA):
                    return {"encoding": "base64", "content": wrapped_version}
                if path.endswith("/contents/CHANGELOG.md?ref=" + SHA):
                    return {"encoding": "base64", "content": wrapped_changelog}
                if path.endswith("/releases/77"):
                    return dict(self.release)
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/releases"):
                    return []
                return super().paginate(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "POST" and path.endswith("/releases"):
                    self.calls.append((method, path, payload, kwargs))
                    self.release = {"id": 77, **payload}
                    return dict(self.release), {}
                return super().request(method, path, payload, **kwargs)

        client = ReleaseValidationClient()
        params = {
            "tag_name": "v1.2.3", "name": "v1.2.3",
            "body": "## [1.2.3] - 2026-12-14\n\n### Fixed\n- Release metadata.",
            "draft": True, "prerelease": False, "target_commitish": SHA,
            "idempotency_key": "release-create-20261214-04",
        }
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.releases.create", params), "app-token")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["target_sha"], SHA)
        self.assertTrue(result["data"]["draft"])

    def test_version_tag_rejects_invalid_base64_and_invalid_utf8_before_any_write(self):
        invalid_contents = {
            "malformed_base64": base64.b64encode(b"1.2.3\n").decode() + "!",
            "invalid_utf8": base64.b64encode(b"\xff\xfe").decode(),
            "space_is_not_transport_whitespace": base64.b64encode(b"1.2.3\n").decode() + " ",
        }

        class VersionMarkerClient(FakeClient):
            def __init__(self, content):
                super().__init__()
                self.version_content = content

            def get(self, path):
                if path.endswith("/git/ref/tags/v1.2.3"):
                    raise GitHubAPIError(404, "not found")
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                if path.endswith("/contents/VERSION?ref=" + SHA):
                    return {"encoding": "base64", "content": self.version_content}
                return super().get(path)

        for label, content in invalid_contents.items():
            with self.subTest(format=label):
                client = VersionMarkerClient(content)
                with patch("gateway.api_executor.GitHubClient", return_value=client):
                    with self.assertRaises(TaskError):
                        execute(request("rest.tags.create", {
                            "tag": "v1.2.3", "target_sha": SHA, "message": "release",
                            "idempotency_key": "tag-create-20261214-07",
                        }), "app-token")
                self.assertFalse(any(method == "POST" for method, _, _, _ in client.calls))

    def test_release_create_verifies_tag_target_version_prerelease_and_changelog(self):
        tag_object_sha = "b" * 40
        class ReleaseValidationClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.release = None

            def get(self, path):
                if path.endswith("/git/ref/tags/v1.2.3"):
                    return {"object": {"type": "tag", "sha": tag_object_sha}}
                if path.endswith("/git/tags/" + tag_object_sha):
                    return {"object": {"type": "commit", "sha": SHA}}
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                if path.endswith("/contents/VERSION?ref=" + SHA):
                    return {"encoding": "base64", "content": "\n" + base64.b64encode(b"1.2.3\n").decode() + "\n"}
                if path.endswith("/contents/CHANGELOG.md?ref=" + SHA):
                    return {"encoding": "base64", "content": "\n" + base64.b64encode(
                        b"# Changelog\n\n## [1.2.3] - 2026-12-14\n\n### Fixed\n- Release metadata.\n"
                    ).decode() + "\n"}
                if path.endswith("/releases/77"):
                    return dict(self.release)
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/releases"):
                    return []
                return super().paginate(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "POST" and path.endswith("/releases"):
                    self.calls.append((method, path, payload, kwargs))
                    self.release = {"id": 77, **payload}
                    return dict(self.release), {}
                return super().request(method, path, payload, **kwargs)

        client = ReleaseValidationClient()
        params = {
            "tag_name": "v1.2.3", "name": "v1.2.3",
            "body": "## [1.2.3] - 2026-12-14\n\n### Fixed\n- Release metadata.",
            "prerelease": False, "idempotency_key": "release-create-20261214-02",
        }
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.releases.create", params), "app-token")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["target_sha"], SHA)
        self.assertEqual(result["data"]["name"], "v1.2.3")
        self.assertEqual(result["data"]["prerelease"], False)
        posted = next(payload for method, path, payload, _ in client.calls if method == "POST" and path.endswith("/releases"))
        self.assertEqual(posted["target_commitish"] if "target_commitish" in posted else SHA, SHA)

    def test_release_update_preserves_tag_name_and_exact_tag_target(self):
        class ReleaseMetadataUpdateClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.release = {
                    "id": 77, "tag_name": "v1.2.3", "name": "v1.2.3",
                    "draft": True, "prerelease": False, "body": "old notes",
                }

            def get(self, path):
                if path.endswith("/releases/77"):
                    return dict(self.release)
                if path.endswith("/git/ref/tags/v1.2.3"):
                    return {"object": {"type": "commit", "sha": SHA}}
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "PATCH" and path.endswith("/releases/77"):
                    self.calls.append((method, path, payload, kwargs))
                    self.release.update(payload or {})
                    return dict(self.release), {}
                return super().request(method, path, payload, **kwargs)

        client = ReleaseMetadataUpdateClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.releases.update", {
                "release_id": 77, "body": "updated notes", "draft": True, "prerelease": False,
            }), "app-token")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["tag_target_sha"], SHA)
        self.assertEqual(result["data"]["tag_name"], "v1.2.3")
        self.assertEqual(result["data"]["name"], "v1.2.3")
        patch_payload = next(payload for method, path, payload, _ in client.calls
                             if method == "PATCH" and path.endswith("/releases/77"))
        self.assertEqual(patch_payload["tag_name"], "v1.2.3")
        self.assertEqual(patch_payload["name"], "v1.2.3")

    def test_release_update_rejects_tag_detachment_after_metadata_patch(self):
        class DetachingReleaseClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.release = {
                    "id": 77, "tag_name": "v1.2.3", "name": "v1.2.3",
                    "draft": True, "prerelease": False, "body": "old notes",
                }

            def get(self, path):
                if path.endswith("/releases/77"):
                    return dict(self.release)
                if path.endswith("/git/ref/tags/v1.2.3"):
                    return {"object": {"type": "commit", "sha": SHA}}
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "PATCH" and path.endswith("/releases/77"):
                    self.calls.append((method, path, payload, kwargs))
                    self.release.update(payload or {})
                    self.release["tag_name"] = "untagged-detached"
                    return dict(self.release), {}
                return super().request(method, path, payload, **kwargs)

        client = DetachingReleaseClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "updated Release metadata failed exact tag/name"):
                execute(request("rest.releases.update", {
                    "release_id": 77, "body": "updated notes", "draft": True, "prerelease": False,
                }), "app-token")
        self.assertTrue(any(method == "PATCH" and path.endswith("/releases/77")
                            for method, path, _, _ in client.calls))

    def test_release_publish_revalidates_exact_tag_and_metadata_before_publish(self):
        tag_commit = SHA
        class ReleasePublishClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.release = {
                    "id": 77, "tag_name": "v1.2.3", "name": "v1.2.3",
                    "draft": True, "prerelease": False,
                    "body": "## [1.2.3] - 2026-12-14\n\n### Fixed\n- Release metadata.",
                }

            def get(self, path):
                if path.endswith("/releases/77"):
                    return dict(self.release)
                if path.endswith("/git/ref/tags/v1.2.3"):
                    return {"object": {"type": "commit", "sha": tag_commit}}
                if path.endswith("/commits/" + tag_commit):
                    return {"sha": tag_commit}
                if path.endswith("/contents/VERSION?ref=" + tag_commit):
                    return {"encoding": "base64", "content": "\n" + base64.b64encode(b"1.2.3\n").decode() + "\n"}
                if path.endswith("/contents/CHANGELOG.md?ref=" + tag_commit):
                    return {"encoding": "base64", "content": "\n" + base64.b64encode(
                        b"# Changelog\n\n## [1.2.3] - 2026-12-14\n\n### Fixed\n- Release metadata.\n"
                    ).decode() + "\n"}
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "PATCH" and path.endswith("/releases/77"):
                    self.calls.append((method, path, payload, kwargs))
                    self.release.update(payload)
                    return dict(self.release), {}
                return super().request(method, path, payload, **kwargs)

        client = ReleasePublishClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.releases.publish", {"release_id": 77}), "app-token")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["target_sha"], tag_commit)
        self.assertFalse(result["data"]["draft"])
        self.assertEqual(sum(1 for method, path, _, _ in client.calls if method == "PATCH" and path.endswith("/releases/77")), 1)

    def test_release_publish_supports_product_scoped_debug_metadata(self):
        class DebugReleaseClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.release = {
                    "id": 77, "tag_name": "app-debug-v0.1.0-beta.3-code.5",
                    "name": "app-debug-v0.1.0-beta.3-code.5", "draft": True,
                    "prerelease": True,
                    "body": "## [0.1.0-beta.3] - 2026-12-21\\n\\n### Added\\n- Public debug channel.",
                }

            def get(self, path):
                if path.endswith("/releases/77"):
                    return dict(self.release)
                if path.endswith("/git/ref/tags/app-debug-v0.1.0-beta.3-code.5"):
                    return {"object": {"type": "commit", "sha": SHA}}
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                if path.endswith("/contents/app-debug/VERSION?ref=" + SHA):
                    return {"encoding": "base64", "content": base64.b64encode(b"0.1.0-beta.3\n").decode()}
                if path.endswith("/contents/app-debug/VERSION_CODE?ref=" + SHA):
                    return {"encoding": "base64", "content": base64.b64encode(b"5\n").decode()}
                if path.endswith("/contents/app-debug/CHANGELOG.md?ref=" + SHA):
                    return {"encoding": "base64", "content": base64.b64encode(
                        b"# Standalone Debug Changelog\n\n## [0.1.0-beta.3] - 2026-12-21\n"
                    ).decode()}
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                if method == "PATCH" and path.endswith("/releases/77"):
                    self.calls.append((method, path, payload, kwargs))
                    self.release.update(payload or {})
                    return dict(self.release), {}
                return super().request(method, path, payload, **kwargs)

        client = DebugReleaseClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.releases.publish", {
                "release_id": 77, "version_file": "app-debug/VERSION",
                "version_code_file": "app-debug/VERSION_CODE",
                "changelog_file": "app-debug/CHANGELOG.md",
                "tag_prefix": "app-debug-v",
            }), "app-token")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["version"], "0.1.0-beta.3")
        self.assertFalse(result["data"]["draft"])

    def test_release_publish_rejects_tampered_draft_metadata_before_patch(self):
        class TamperedReleaseClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.release = {
                    "id": 77, "tag_name": "v1.2.3", "name": "Product-v1.2.3",
                    "draft": True, "prerelease": False,
                    "body": "## [1.2.3] - 2026-12-14",
                }
            def get(self, path):
                if path.endswith("/releases/77"):
                    return dict(self.release)
                return super().get(path)

        client = TamperedReleaseClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.releases.publish", {"release_id": 77}), "app-token")
        self.assertFalse(any(method == "PATCH" and path.endswith("/releases/77") for method, path, _, _ in client.calls))

    def test_release_create_rejects_prerelease_mismatch_before_post(self):
        tag_object_sha = "b" * 40
        class ReleaseValidationClient(FakeClient):
            def get(self, path):
                if path.endswith("/git/ref/tags/v1.2.3"):
                    return {"object": {"type": "tag", "sha": tag_object_sha}}
                if path.endswith("/git/tags/" + tag_object_sha):
                    return {"object": {"type": "commit", "sha": SHA}}
                if path.endswith("/commits/" + SHA):
                    return {"sha": SHA}
                if path.endswith("/contents/VERSION?ref=" + SHA):
                    return {"encoding": "base64", "content": base64.b64encode(b"1.2.3-dev.1\n").decode()}
                return super().get(path)
            def paginate(self, path):
                if path.endswith("/releases"):
                    return []
                return super().paginate(path)

        client = ReleaseValidationClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError):
                execute(request("rest.releases.create", {
                    "tag_name": "v1.2.3", "name": "v1.2.3",
                    "body": "## [1.2.3-dev.1] - 2026-12-14", "prerelease": False,
                    "idempotency_key": "release-create-20261214-03",
                }), "app-token")
        self.assertFalse(any(method == "POST" and path.endswith("/releases") for method, path, _, _ in client.calls))

    def test_release_delete_verifies_absence(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.releases.delete", {"release_id": 7}), "app-token")
        self.assertTrue(result["data"]["deleted"])

    def test_inline_release_asset_upload_reads_back_metadata(self):
        import base64
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.releases.asset_upload", {
                "release_id": 7, "name": "small.txt", "content_type": "text/plain",
                "content_base64": base64.b64encode(b"small").decode()}), "app-token")
        self.assertEqual(result["data"]["size"], 5)
        self.assertEqual(result["data"]["asset_id"], 88)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_check_runs_include_annotations_for_exact_sha(self):
        result = execute(request("rest.check_runs.list", {"sha": SHA}), "app-token")
        self.assertEqual(result["data"]["sha"], SHA)
        self.assertEqual(result["data"]["check_runs"][0]["annotations"][0]["path"], "main.py")

    def test_environment_create_and_update_reconcile_exact_policies_and_read_back(self):
        class EnvironmentMutationClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.environment=None
                self.branch_policies=[]
                self.next_policy_id=1
                self.put_count=0

            def get(self,path):
                if path.endswith("/environments/pypi"):
                    if self.environment is None:
                        raise GitHubAPIError(404,"not found")
                    return json.loads(json.dumps(self.environment))
                if path.endswith("/environments/pypi/deployment-branch-policies"):
                    return {"branch_policies":json.loads(json.dumps(self.branch_policies))}
                return super().get(path)

            def request(self,method,path,payload=None,**kwargs):
                if path.endswith("/environments/pypi") and method=="PUT":
                    self.calls.append((method,path,payload,kwargs))
                    self.put_count+=1
                    rules=[]
                    if payload["wait_timer"]:
                        rules.append({"type":"wait_timer","wait_timer":payload["wait_timer"]})
                    if payload["reviewers"]:
                        rules.append({"type":"required_reviewers","prevent_self_review":payload["prevent_self_review"],
                            "reviewers":[{"type":item["type"],"reviewer":{"id":item["id"]}} for item in payload["reviewers"]]})
                    self.environment={"name":"pypi","updated_at":f"2026-12-13T00:00:0{self.put_count}Z",
                        "protection_rules":rules,"deployment_branch_policy":payload["deployment_branch_policy"],
                        "can_admins_bypass":payload["can_admins_bypass"]}
                    return dict(self.environment),{}
                if path.endswith("/environments/pypi/deployment-branch-policies") and method=="POST":
                    self.calls.append((method,path,payload,kwargs))
                    item={"id":self.next_policy_id,"name":payload["name"]}
                    self.next_policy_id+=1
                    self.branch_policies.append(item)
                    return dict(item),{}
                if "/environments/pypi/deployment-branch-policies/" in path and method=="DELETE":
                    self.calls.append((method,path,payload,kwargs))
                    policy_id=int(path.rsplit("/",1)[-1])
                    self.branch_policies=[item for item in self.branch_policies if item["id"]!=policy_id]
                    return None,{}
                return super().request(method,path,payload,**kwargs)

        client=EnvironmentMutationClient()
        base={"environment_name":"pypi","wait_timer":0,"prevent_self_review":False,"reviewers":[],
            "deployment_branch_policy":{"protected_branches":False,"custom_branch_policies":True},
            "branch_policies":[{"name":"main","type":"branch"},{"name":"v*","type":"tag"}],"can_admins_bypass":False}
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            created=execute(request("rest.environments.create",base),"app-token")
            existing=execute(request("rest.environments.create",base),"app-token")
            inspected=execute(request("rest.environments.get",{"environment_name":"pypi"}),"app-token")
            updated=execute(request("rest.environments.update",{
                **base,"wait_timer":15,"expected_updated_at":inspected["data"]["environment"]["updated_at"],
                "expected_config_sha256":inspected["data"]["config_sha256"],
                "expected_branch_policies":[item["name"] for item in inspected["data"]["branch_policies"]],
            }),"app-token")
        self.assertEqual(created["data"]["branch_policy_types_submitted"],[{"name":"main","type":"branch"},{"name":"v*","type":"tag"}])
        self.assertEqual(existing["status"],"already_exists_type_unverified")
        self.assertFalse(existing["data"]["verified"])
        self.assertFalse(created["data"]["verified"])
        self.assertTrue(created["data"]["environment_verified"])
        self.assertTrue(created["data"]["branch_policy_names_verified"])
        self.assertFalse(created["data"]["branch_policy_types_verified"])
        self.assertEqual({item["name"] for item in created["data"]["branch_policies"]},{"main","v*"})
        self.assertEqual(inspected["data"]["branch_policies"],client.branch_policies)
        self.assertFalse(updated["data"]["verified"])
        self.assertTrue(updated["data"]["environment_verified"])
        self.assertTrue(updated["data"]["branch_policy_names_verified"])
        self.assertFalse(updated["data"]["branch_policy_types_verified"])
        self.assertEqual(updated["data"]["environment"]["protection_rules"][0]["wait_timer"],15)
        self.assertEqual({item["name"] for item in updated["data"]["branch_policies"]},{"main","v*"})
        self.assertEqual(len([call for call in client.calls if call[0]=="POST" and call[1].endswith("deployment-branch-policies")]),2)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_deployment_create_requires_explicit_safe_defaults_and_verifies_readback(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            result=execute(request("rest.deployments.create",{"ref":"main","environment":"gateway-smoke","auto_merge":False,"required_contexts":[],"transient_environment":True}),"app-token")
        self.assertEqual(result["data"]["deployment_id"],88)
        self.assertEqual(result["data"]["sha"],SHA)
        self.assertTrue(result["data"]["verified"])
        method,path,payload,_=client.calls[0]
        self.assertEqual((method,path),("POST","/repos/example-org/example-repo/deployments"))
        self.assertIs(payload["auto_merge"],False)
        self.assertEqual(payload["required_contexts"],[])

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_deployments_and_statuses_are_visible(self):
        deployments = execute(request("rest.deployments.list", {"ref": "main"}), "app-token")
        statuses = execute(request("rest.deployment_statuses.list", {"deployment_id": 2}), "app-token")
        self.assertEqual(deployments["data"][0]["sha"], SHA)
        self.assertEqual(deployments["data"][0]["creator_login"], "test-bot")
        self.assertNotIn("performed_via_github_app", deployments["data"][0])
        self.assertEqual(statuses["data"][0]["state"], "success")

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_deployment_lifecycle_requires_inactive_status_and_verifies_delete(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            status=execute(request("rest.deployment_statuses.create",{"deployment_id":2,"state":"inactive","description":"Retired by Gateway cleanup"}),"app-token")
            deleted=execute(request("rest.deployments.delete",{"deployment_id":2,"expected_sha":SHA,"expected_environment":"production"}),"app-token")
        self.assertTrue(status["data"]["verified"])
        self.assertTrue(deleted["data"]["deleted"])
        methods=[(m,p) for m,p,_,_ in client.calls]
        self.assertLess(methods.index(("POST","/repos/example-org/example-repo/deployments/2/statuses")),methods.index(("DELETE","/repos/example-org/example-repo/deployments/2")))

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_batch_cleanup_retires_terminal_and_skips_active_deployments(self):
        client=FakeClient()
        payload={"deployments":[
            {"deployment_id":2,"expected_sha":SHA,"expected_environment":"production"},
            {"deployment_id":3,"expected_sha":SHA,"expected_environment":"production"}]}
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            result=execute(request("rest.deployments.cleanup",payload),"app-token")
        self.assertEqual(result["status"],"partial")
        self.assertEqual([x["deployment_id"] for x in result["data"]["deleted"]],[2])
        self.assertEqual(result["data"]["skipped"][0]["reason"],"active")
        self.assertTrue(any(m=="POST" and p.endswith("/deployments/2/statuses") for m,p,_,_ in client.calls))
        self.assertTrue(any(m=="DELETE" and p.endswith("/deployments/2") for m,p,_,_ in client.calls))
        self.assertFalse(any(m=="DELETE" and p.endswith("/deployments/3") for m,p,_,_ in client.calls))

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_deployment_delete_refuses_active_deployment(self):
        with self.assertRaisesRegex(TaskError,"inactive status"):
            execute(request("rest.deployments.delete",{"deployment_id":2,"expected_sha":SHA,"expected_environment":"production"}),"app-token")

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_inline_review_comment_rejects_stale_sha_and_posts_valid_anchor(self):
        valid = execute(request("rest.pull_request.review_comment.create", {
            "pull_number": 7, "commit_id": SHA, "path": "main.py", "line": 2,
            "side": "RIGHT", "body": "Please review this line."}), "app-token")
        self.assertEqual(valid["data"]["id"], 42)
        with self.assertRaises(Exception):
            execute(request("rest.pull_request.review_comment.create", {
                "pull_number": 7, "commit_id": "c" * 40, "path": "main.py", "line": 2,
                "side": "RIGHT", "body": "stale"}), "app-token")

    def test_governance_and_milestone_operations_request_minimum_permissions(self):
        ruleset={"name":"permission-test","target":"branch","enforcement":"disabled",
            "conditions":{"ref_name":{"include":["refs/heads/feat/issue-14626-*"],"exclude":[]}},
            "rules":[{"type":"required_signatures"}]}
        self.assertEqual(request("rest.rulesets.create",{"ruleset":ruleset}).spec.permissions,
                         {"administration":"write"})
        self.assertEqual(request("rest.rulesets.update",{"ruleset_id":17,"ruleset":ruleset}).spec.permissions,
                         {"administration":"write"})
        self.assertEqual(request("rest.milestones.list",{}).spec.permissions,{"issues":"read"})
        self.assertEqual(request("rest.milestones.create",{"title":"permission-test"}).spec.permissions,
                         {"issues":"write"})
        self.assertEqual(request("rest.milestones.delete",{"milestone_number":3}).spec.permissions,
                         {"issues":"write"})

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_governance_ruleset_create_update_delete_read_back(self):
        client=FakeClient()
        ruleset={"name":"Gateway acceptance updated","target":"branch","enforcement":"disabled",
            "conditions":{"ref_name":{"include":["refs/heads/feat/issue-14626-gh014-*"],"exclude":[]}},
            "rules":[{"type":"required_signatures"}]}
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            created=execute(request("rest.rulesets.create",{"ruleset":ruleset}),"app-token")
            updated=execute(request("rest.rulesets.update",{"ruleset_id":17,"ruleset":ruleset}),"app-token")
            deleted=execute(request("rest.rulesets.delete",{"ruleset_id":17}),"app-token")
        self.assertEqual(created["data"]["id"],17)
        self.assertEqual(updated["data"]["name"],"Gateway acceptance updated")
        self.assertTrue(deleted["data"]["deleted"])
        self.assertTrue(any(m=="POST" and p.endswith("/rulesets") for m,p,_,_ in client.calls))
        self.assertTrue(any(m=="PUT" and p.endswith("/rulesets/17") for m,p,_,_ in client.calls))
        self.assertTrue(any(m=="DELETE" and p.endswith("/rulesets/17") for m,p,_,_ in client.calls))
        self.assertTrue(client.ruleset_deleted)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_milestone_create_and_update_read_back_requested_fields(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            created=execute(request("rest.milestones.create",{
                "title":"Gateway acceptance","description":"temporary test milestone",
                "due_on":"2027-01-15T00:00:00Z"}),"app-token")
            updated=execute(request("rest.milestones.update",{
                "milestone_number":3,"title":"Gateway acceptance updated",
                "description":"updated description","due_on":"2027-02-01T00:00:00Z"}),"app-token")
        self.assertEqual(created["data"]["number"],3)
        self.assertEqual(updated["data"]["title"],"Gateway acceptance updated")
        self.assertEqual(updated["data"]["description"],"updated description")
        self.assertEqual(updated["data"]["due_on"],"2027-02-01T00:00:00Z")
        self.assertTrue(any(m=="PATCH" and p.endswith("/milestones/3") for m,p,_,_ in client.calls))
        self.assertGreaterEqual(sum(p.endswith("/milestones/3") for p in client.get_calls),2)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_milestone_delete_verifies_absence_and_refuses_assigned_open_issues(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            deleted=execute(request("rest.milestones.delete",{"milestone_number":3}),"app-token")
        self.assertTrue(deleted["data"]["deleted"])
        self.assertTrue(deleted["data"]["verified"])
        self.assertTrue(client.milestone_deleted)
        delete_index=next(i for i,(m,p,_,_) in enumerate(client.calls) if m=="DELETE" and p.endswith("/milestones/3"))
        self.assertTrue(any(p.endswith("/milestones/3") for p in client.get_calls))
        blocked=FakeClient()
        blocked.milestone["open_issues"]=1
        with patch("gateway.api_executor.GitHubClient",return_value=blocked):
            with self.assertRaisesRegex(TaskError,"open issues remain assigned"):
                execute(request("rest.milestones.delete",{"milestone_number":3}),"app-token")
        self.assertFalse(blocked.milestone_deleted)

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_milestone_update_rejects_empty_or_invalid_changes(self):
        with self.assertRaisesRegex(TaskError,"at least one field"):
            execute(request("rest.milestones.update",{"milestone_number":3}),"app-token")
        with self.assertRaisesRegex(TaskError,"state must be open or closed"):
            execute(request("rest.milestones.update",{"milestone_number":3,"state":"pending"}),"app-token")

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_generic_graphql_query_returns_data_and_sanitized_partial_errors(self):
        client = FakeClient()
        def request_call(method, path, payload=None, **kwargs):
            client.calls.append((method, path, payload, kwargs))
            return {"data": {"repository": {"name": "example-repo"}},
                    "errors": [{"message": "field warning\nignored", "path": ["repository", "description"],
                                "extensions": {"code": "FIELD_WARNING"}}]}, {}
        client.request = request_call
        query = "query RepoMeta($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { name } }"
        params = {"query": query, "variables": {"owner": "example-org", "name": "example-repo"},
                  "permissions": {"metadata": "read"}}
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("graphql.request", params), "app-token")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["data"]["data"]["repository"]["name"], "example-repo")
        self.assertEqual(result["data"]["errors"][0]["message"], "field warning ignored")
        self.assertEqual(client.calls[0][0:2], ("POST", "/graphql"))

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_graphql_projects_fields_and_item_mutations_are_organization_scoped(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            fields=execute(request("graphql.projects.fields",{"organization":"example-org","project_number":7}),"app-token")
            added=execute(request("graphql.projects.add_item",{"organization":"example-org","project_number":7,"content_node_id":"ISSUE_NODE"}),"app-token")
            updated=execute(request("graphql.projects.update_field",{"organization":"example-org","project_id":"PVT_1",
                "item_id":"ITEM_1","field_id":"FIELD_1","value":{"text":"In progress"}}),"app-token")
            removed=execute(request("graphql.projects.remove_item",{"organization":"example-org","project_id":"PVT_1","item_id":"ITEM_1"}),"app-token")
        self.assertEqual(fields["data"]["data"]["organization"]["projectV2"]["fields"]["nodes"][0]["id"],"FIELD_1")
        self.assertEqual(added["data"]["item_id"],"ITEM_1")
        self.assertTrue(added["data"]["verified"])
        self.assertEqual(updated["data"]["field_id"],"FIELD_1")
        self.assertEqual(updated["data"]["field_name"],"Status")
        self.assertTrue(updated["data"]["verified"])
        self.assertEqual(removed["data"]["item_id"],"ITEM_1")
        self.assertTrue(removed["data"]["deleted"])
        self.assertTrue(removed["data"]["verified"])

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_graphql_projects_reject_project_ids_outside_requested_organization(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            with self.assertRaisesRegex(TaskError,"does not belong to the requested organization"):
                execute(request("graphql.projects.update_field",{"organization":"example-org","project_id":"PVT_OTHER",
                    "item_id":"ITEM_1","field_id":"FIELD_1","value":{"text":"In progress"}}),"app-token")
        self.assertFalse(any("updateProjectV2ItemFieldValue" in (payload or {}).get("query","")
                             for method,path,payload,_ in client.calls if path=="/graphql"))

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_graphql_projects_add_item_rejects_content_from_another_repository(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            with self.assertRaisesRegex(TaskError,"requested target repository"):
                execute(request("graphql.projects.add_item",{"organization":"example-org","project_number":7,
                    "content_node_id":"CROSS_REPO_NODE"}),"app-token")
        self.assertFalse(any("addProjectV2Item" in (payload or {}).get("query","")
                             for method,path,payload,_ in client.calls if path=="/graphql"))

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_graphql_projects_reject_user_owned_project_ids(self):
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            with self.assertRaisesRegex(TaskError,"does not belong to the requested organization"):
                execute(request("graphql.projects.remove_item",{"organization":"example-org","project_id":"PVT_USER",
                    "item_id":"ITEM_1"}),"app-token")
        self.assertFalse(any("deleteProjectV2Item" in (payload or {}).get("query","")
                             for method,path,payload,_ in client.calls if path=="/graphql"))

    def test_graphql_projects_add_item_requires_issue_and_pull_request_read_permissions(self):
        spec=request("graphql.projects.add_item",{"organization":"example-org","project_number":7,"content_node_id":"ISSUE_NODE"}).spec
        self.assertEqual(spec.permissions,{"organization_projects":"write","issues":"read","pull_requests":"read"})

    def test_graphql_projects_require_target_repository_to_belong_to_organization(self):
        payload={"schema_version":1,"request_id":"projects-owner-mismatch-01",
            "operation":"graphql.projects.list",
            "target":{"repository":"mojtaba-arvin/example-repo"},
            "params":{"organization":"example-org"}}
        client=FakeClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            with self.assertRaisesRegex(TaskError,"organization must match the target repository owner"):
                execute(parse_request(MARKER+"\n"+json.dumps(payload)),"app-token")
        self.assertFalse(any(path.startswith("/orgs/") for path in client.get_calls))
        self.assertFalse(any(path=="/graphql" for _,path,_,_ in client.calls))

    def test_graphql_projects_reject_personal_account_as_organization(self):
        class PersonalOwnerClient(FakeClient):
            def get(self,path):
                if path=="/repos/mojtaba-arvin/example-repo":
                    return {"id":123,"node_id":"REPO_NODE","full_name":"mojtaba-arvin/example-repo","default_branch":"main"}
                if path=="/orgs/mojtaba-arvin":
                    raise GitHubAPIError(404,"not an organization")
                return super().get(path)
        payload={"schema_version":1,"request_id":"personal-project-rejection-01",
            "operation":"graphql.projects.list",
            "target":{"repository":"mojtaba-arvin/example-repo"},
            "params":{"organization":"mojtaba-arvin"}}
        client=PersonalOwnerClient()
        with patch("gateway.api_executor.GitHubClient",return_value=client):
            with self.assertRaises(GitHubAPIError):
                execute(parse_request(MARKER+"\n"+json.dumps(payload)),"app-token")
        self.assertFalse(any(path=="/graphql" for _,path,_,_ in client.calls))

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_graphql_projects_query_uses_registered_document(self):
        result = execute(request("graphql.projects.list", {"organization": "example-org"}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertIn("projectsV2", result["data"]["data"]["organization"])


    def test_update_branch_commit_policy_rejects_owner_only_policy_before_mutation(self):
        policy_text = (
            "# Commit identity policy\n"
            "Only maintainer-authored commits are permitted.\n"
            "Do not use bot identities as the author.\n"
            "The allow-automation-commits label is required. See scripts/check_commit_identity.py.\n"
        )
        class OwnerOnlyPolicy(FakeClient):
            def get(self, path):
                if path.endswith("/pulls/12"):
                    return {
                        "number": 12, "state": "open", "merged": False, "labels": [],
                        "head": {"repo": {"full_name": REPO}, "sha": "b" * 40},
                        "base": {"ref": "main"},
                    }
                if path.endswith("/git/ref/heads/main"):
                    return {"object": {"sha": "c" * 40}}
                if "/compare/" in path:
                    return {"behind_by": 1}
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    return {
                        "encoding": "base64",
                        "content": base64.b64encode(policy_text.encode()).decode(),
                        "sha": "d" * 40,
                    }
                if path.endswith("/contents/scripts/check_commit_identity.py?ref=main"):
                    validator = 'AUTO_LOGINS = {"github-actions[bot]", "dependabot[bot]"}\n'
                    return {
                        "encoding": "base64",
                        "content": base64.b64encode(validator.encode()).decode(),
                        "sha": "f" * 40,
                    }
                return super().get(path)
        client = OwnerOnlyPolicy()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.pull_requests.update_branch", {
                "pull_number": 12, "expected_head_sha": "b" * 40,
            }), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "COMMIT_IDENTITY_POLICY_REJECTED")
        self.assertEqual(result["data"]["observed_commit_actor"]["id"], 365439602)
        self.assertEqual(result["data"]["observed_commit_actor"]["login"], "mojtaba-repository-automation[bot]")
        self.assertEqual(result["data"]["target_commit_identity_policy"]["policy_blob_sha"], "d" * 40)
        self.assertFalse(any(method == "PUT" for method, _, _, _ in client.calls))

    def test_update_branch_bootstrap_candidate_returns_trusted_base_terminal_reason_without_mutation(self):
        target_repo = "mojtaba-arvin/video-service"
        head_sha = "b" * 40
        base_policy = (
            "# Commit identity policy\n"
            "Only maintainer-authored commits are permitted.\n"
            "Do not use bot identities as the author.\n"
        )
        head_policy = (
            "# Commit identity policy\n"
            "The only additional exception is the Gateway App's exact GH-020 PR branch-update merge commit.\n"
            "Gateway login: mojtaba-repository-automation[bot].\n"
            "Gateway account ID: 365439602.\n"
            "Gateway canonical email: 365439602+mojtaba-repository-automation[bot]@users.noreply.github.com.\n"
            "The update-branch merge must have exactly two parents.\n"
            "Its subject is Merge branch '<base-ref>' into <head-ref>.\n"
            "The PR must carry the allow-automation-commits label.\n"
            "The trusted validator is scripts/check_commit_identity.py.\n"
        )
        validator = (
            'AUTO_LOGINS = {"mojtaba-repository-automation[bot]"}\n'
            'GATEWAY_AUTOMATION_LOGIN = "mojtaba-repository-automation[bot]"\n'
            'GATEWAY_AUTOMATION_EMAIL = "365439602+mojtaba-repository-automation[bot]@users.noreply.github.com"\n'
            'GATEWAY_AUTOMATION_ACCOUNT_ID = 365439602\n'
            'def is_gateway_update_merge(pr, item, name, email, login, account_type):\n'
            '    user = pr.get("user", {})\n'
            '    label_names = {label.get("name") for label in pr.get("labels", [])}\n'
            '    author = item.get("author", {})\n'
            '    parents = item.get("parents", [])\n'
            '    commit = item\n'
            '    expected_message = "Merge branch \'feature\' into main"\n'
            '    return (\n'
            '        user.get("login") == "mojtaba-arvin"\n'
            '        and "allow-automation-commits" in label_names\n'
            '        and author.get("id") == GATEWAY_AUTOMATION_ACCOUNT_ID\n'
            '        and account_type == "Bot"\n'
            '        and name == GATEWAY_AUTOMATION_LOGIN\n'
            '        and email.casefold() == GATEWAY_AUTOMATION_EMAIL.casefold()\n'
            '        and len(parents) == 2\n'
            '        and commit.get("message", "").splitlines()[:1] == [expected_message]\n'
            '    )\n'
            'def validate(pr, item, name, email, login, account_type):\n'
            '    return is_gateway_update_merge(pr, item, name, email, login, account_type)\n'
        )
        class BootstrapContractClient(FakeClient):
            def __init__(self, author_login="mojtaba-arvin"):
                super().__init__()
                self.pull = {
                    "number": 12, "state": "open", "merged": False,
                    "author_association": "OWNER",
                    "user": {"login": author_login},
                    "labels": [{"name": "allow-automation-commits"}],
                    "head": {
                        "repo": {"full_name": target_repo},
                        "ref": "feature", "sha": head_sha,
                    },
                    "base": {"ref": "main"},
                }
            def get(self, path):
                if path in {f"/repos/{target_repo}", target_repo}:
                    return {"id": 123, "full_name": target_repo, "default_branch": "main"}
                if path.endswith("/pulls/12"):
                    return self.pull
                if path.endswith("/git/ref/heads/main"):
                    return {"object": {"sha": "c" * 40}}
                if path.endswith("/git/ref/heads/feature"):
                    return {"object": {"sha": head_sha}}
                if "/compare/" in path:
                    return {"status": "behind", "ahead_by": 1, "behind_by": 1}
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    return {
                        "encoding": "base64",
                        "content": base64.b64encode(base_policy.encode()).decode(),
                        "sha": "d" * 40,
                    }
                if path.endswith(f"/contents/COMMIT_IDENTITY.md?ref={head_sha}"):
                    return {
                        "encoding": "base64",
                        "content": base64.b64encode(head_policy.encode()).decode(),
                        "sha": "e" * 40,
                    }
                if path.endswith(f"/contents/scripts/check_commit_identity.py?ref={head_sha}"):
                    return {
                        "encoding": "base64",
                        "content": base64.b64encode(validator.encode()).decode(),
                        "sha": "f" * 40,
                    }
                return super().get(path)

        client = BootstrapContractClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.pull_requests.update_branch", {
                "pull_number": 12, "expected_head_sha": head_sha,
            }, repository=target_repo), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(
            result["data"]["errors"][0]["code"],
            "BOOTSTRAP_REQUIRES_TRUSTED_BASE_SUPPORT",
        )
        candidate = result["data"]["target_commit_identity_policy"]["bootstrap_contract_candidate"]
        self.assertTrue(candidate["candidate_detected"])
        self.assertFalse(candidate["authorization_granted"])
        self.assertEqual(candidate["head_policy_blob_sha"], "e" * 40)
        self.assertEqual(candidate["head_validator_blob_sha"], "f" * 40)
        self.assertIn("No mutation was performed", result["data"]["errors"][0]["message"])
        self.assertFalse(any(method == "PUT" for method, _, _, _ in client.calls))

    def test_update_branch_bootstrap_candidate_does_not_trust_non_maintainer_pr_author(self):
        target_repo = "mojtaba-arvin/video-service"
        head_sha = "b" * 40
        base_policy = (
            "# Commit identity policy\n"
            "Only maintainer-authored commits are permitted.\n"
            "Do not use bot identities as the author.\n"
        )
        class NonMaintainerBootstrapClient(FakeClient):
            def get(self, path):
                if path in {f"/repos/{target_repo}", target_repo}:
                    return {"id": 123, "full_name": target_repo, "default_branch": "main"}
                if path.endswith("/pulls/12"):
                    return {
                        "number": 12, "state": "open", "merged": False,
                        "author_association": "CONTRIBUTOR",
                        "user": {"login": "untrusted-contributor"},
                        "head": {
                            "repo": {"full_name": target_repo},
                            "ref": "feature", "sha": head_sha,
                        },
                        "base": {"ref": "main"},
                    }
                if path.endswith("/git/ref/heads/main"):
                    return {"object": {"sha": "c" * 40}}
                if path.endswith("/git/ref/heads/feature"):
                    return {"object": {"sha": head_sha}}
                if "/compare/" in path:
                    return {"status": "behind", "ahead_by": 1, "behind_by": 1}
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    return {
                        "encoding": "base64",
                        "content": base64.b64encode(base_policy.encode()).decode(),
                        "sha": "d" * 40,
                    }
                return super().get(path)
        client = NonMaintainerBootstrapClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.pull_requests.update_branch", {
                "pull_number": 12, "expected_head_sha": head_sha,
            }, repository=target_repo), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertNotEqual(
            result["data"]["errors"][0].get("code"),
            "BOOTSTRAP_REQUIRES_TRUSTED_BASE_SUPPORT",
        )
        self.assertFalse(any(method == "PUT" for method, _, _, _ in client.calls))

    def test_update_branch_does_not_read_commit_policy_when_branch_is_already_up_to_date(self):
        class UpToDate(FakeClient):
            policy_reads = 0
            def get(self, path):
                if path.endswith("/pulls/12"):
                    return {
                        "number": 12, "state": "open", "merged": False, "labels": [],
                        "head": {"repo": {"full_name": REPO}, "sha": "b" * 40},
                        "base": {"ref": "main"},
                    }
                if path.endswith("/git/ref/heads/main"):
                    return {"object": {"sha": "c" * 40}}
                if "/compare/" in path:
                    return {"behind_by": 0}
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    self.policy_reads += 1
                    raise AssertionError("policy must not be checked for a no-op")
                return super().get(path)
        client = UpToDate()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.pull_requests.update_branch", {
                "pull_number": 12, "expected_head_sha": "b" * 40,
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["already_up_to_date"])
        self.assertEqual(client.policy_reads, 0)
        self.assertFalse(any(method == "PUT" for method, _, _, _ in client.calls))

    def test_update_branch_commit_policy_allows_explicit_bot_allowlist_and_pr_label(self):
        policy_text = (
            "# Commit identity policy\n"
            "Genuine automation may author commits only for mojtaba-repository-automation[bot].\n"
            "The allow-automation-commits label is required. See scripts/check_commit_identity.py.\n"
        )
        pull = {
            "labels": [{"name": "allow-automation-commits"}],
        }
        class ExplicitBotPolicy(FakeClient):
            def get(self, path):
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    return {
                        "encoding": "base64",
                        "content": base64.b64encode(policy_text.encode()).decode(),
                        "sha": "e" * 40,
                    }
                if path.endswith("/contents/scripts/check_commit_identity.py?ref=main"):
                    validator = 'AUTO_LOGINS = {"mojtaba-repository-automation[bot]"}\n'
                    return {
                        "encoding": "base64",
                        "content": base64.b64encode(validator.encode()).decode(),
                        "sha": "g" * 40,
                    }
                return super().get(path)
        result = __import__("gateway.api_executor", fromlist=["_update_branch_commit_policy"])._update_branch_commit_policy(
            ExplicitBotPolicy(), "/repos/" + REPO, "main", pull,
            actor_id=365439602, actor_login="mojtaba-repository-automation[bot]",
        )
        self.assertTrue(result["allowed"])
        self.assertTrue(result["actor_allowlisted"])
        self.assertTrue(result["authorization_label_present"])

    def test_update_branch_returns_sanitized_github_422_diagnostics(self):
        """Keep structured validation metadata without echoing arbitrary upstream text."""
        class RejectedUpdate(FakeClient):
            def get(self, path):
                if path == "/repos/" + REPO:
                    return {"full_name": REPO, "id": 123}
                if path.endswith("/pulls/12"):
                    return {
                        "number": 12, "state": "open", "merged": False,
                        "head": {"repo": {"full_name": REPO}, "sha": "b" * 40},
                        "base": {"ref": "main"},
                    }
                if path.endswith("/git/ref/heads/main"):
                    return {"object": {"sha": "c" * 40}}
                if path.endswith("/contents/COMMIT_IDENTITY.md?ref=main"):
                    raise GitHubAPIError(404, "policy file not found")
                if path.endswith("/compare/" + "c" * 40 + "..." + "b" * 40):
                    return {"behind_by": 1}
                return super().get(path)

            def request(self, method, path, payload=None, **kwargs):
                raise GitHubAPIError(422, json.dumps({
                    "message": "Validation Failed",
                    "errors": [{
                        "resource": "PullRequest", "field": "head", "code": "custom",
                        "message": "sensitive upstream detail must not be copied",
                    }],
                }))

        client = RejectedUpdate()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.pull_requests.update_branch", {
                "pull_number": 12, "expected_head_sha": "b" * 40,
            }), "app-token")

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["http_status"], 422)
        self.assertEqual(result["data"]["observed_commit_actor"]["id"], 365439602)
        self.assertFalse(result["data"]["target_commit_identity_policy"]["policy_present"])
        self.assertEqual(result["data"]["github_message"], "Validation Failed")
        self.assertEqual(result["data"]["github_errors"], [{
            "resource": "PullRequest", "field": "head", "code": "custom",
        }])
        self.assertNotIn("sensitive upstream detail", json.dumps(result))


class ActionsWorkflowPermissionExecutionTests(unittest.TestCase):
    class WorkflowPermissionClient:
        def __init__(self, *, apply=True, initial=None, deny=False, denial_status=403):
            self.settings = initial or {
                "default_workflow_permissions": "read",
                "can_approve_pull_request_reviews": False,
            }
            self.apply = apply
            self.deny = deny
            self.denial_status = denial_status
            self.calls = []

        def get(self, path, **kwargs):
            self.calls.append(("GET", path, kwargs.get("api_version")))
            if path == "/repos/" + REPO:
                return {"full_name": REPO, "default_branch": "main", "node_id": "REPO_NODE"}
            if path != "/repos/" + REPO + "/actions/permissions/workflow":
                raise AssertionError("unexpected GET " + path)
            return dict(self.settings)

        def request(self, method, path, payload=None, **kwargs):
            self.calls.append((method, path, payload))
            if self.deny:
                raise GitHubAPIError(self.denial_status, "Resource not accessible by integration", {
                    "X-Accepted-GitHub-Permissions": "administration=write",
                })
            if method != "PUT" or path != "/repos/" + REPO + "/actions/permissions/workflow":
                raise AssertionError("unexpected request " + method + " " + path)
            if self.apply:
                self.settings.update(payload or {})
            return dict(self.settings), {}

    def test_read_returns_valid_workflow_permissions_with_admin_read(self):
        client = self.WorkflowPermissionClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "GET", "path": "/actions/permissions/workflow",
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["data"], {
            "default_workflow_permissions": "read",
            "can_approve_pull_request_reviews": False,
        })
        self.assertEqual(client.calls, [
            ("GET", "/repos/" + REPO, None),
            ("GET", "/repos/" + REPO + "/actions/permissions/workflow", None),
        ])

    @patch("gateway.api_executor.GitHubClient", FakeClient)
    def test_generic_rest_patch_requires_exact_field_readback(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "PATCH", "path": "/issues/7", "body": {"title": "updated title"},
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["readback"]["title"], "updated title")
        self.assertEqual(result["data"]["verified_fields"], ["title"])
        generic_mutation = next(call for call in client.calls if call[0] == "PATCH" and call[1].endswith("/issues/7"))
        self.assertIsNone(generic_mutation[3].get("api_version"))

    def test_generic_rest_patch_does_not_claim_success_when_readback_differs(self):
        client = FakeClient()
        client.apply_generic_updates = False
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "read-back did not match requested field title"):
                execute(request("rest.request", {
                    "method": "PATCH", "path": "/issues/7", "body": {"title": "updated title"},
                }), "app-token")

    def test_write_preserves_default_workflow_permissions_and_verifies_readback(self):
        client = self.WorkflowPermissionClient(initial={
            "default_workflow_permissions": "write",
            "can_approve_pull_request_reviews": False,
        })
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "PUT", "path": "/actions/permissions/workflow",
                "body": {"can_approve_pull_request_reviews": True},
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["readback"]["default_workflow_permissions"], "write")
        self.assertTrue(result["data"]["readback"]["can_approve_pull_request_reviews"])
        self.assertEqual(client.calls[2][2], {
            "default_workflow_permissions": "write",
            "can_approve_pull_request_reviews": True,
        })
        self.assertEqual([call[0] for call in client.calls], ["GET", "GET", "PUT", "GET"])

    def test_write_can_disable_approval_without_changing_token_permission(self):
        client = self.WorkflowPermissionClient(initial={
            "default_workflow_permissions": "read",
            "can_approve_pull_request_reviews": True,
        })
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "PUT", "path": "/actions/permissions/workflow",
                "body": {"can_approve_pull_request_reviews": False},
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["readback"], {
            "default_workflow_permissions": "read",
            "can_approve_pull_request_reviews": False,
        })
        self.assertEqual(client.calls[2][2], {
            "default_workflow_permissions": "read",
            "can_approve_pull_request_reviews": False,
        })

    def test_write_fails_closed_when_preflight_settings_are_incomplete(self):
        client = self.WorkflowPermissionClient(initial={
            "default_workflow_permissions": "read",
        })
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "preflight is incomplete"):
                execute(request("rest.request", {
                    "method": "PUT", "path": "/actions/permissions/workflow",
                    "body": {"can_approve_pull_request_reviews": True},
                }), "app-token")
        self.assertEqual([call[0] for call in client.calls], ["GET", "GET"])

    def test_write_fails_when_readback_does_not_match_and_does_not_claim_success(self):
        client = self.WorkflowPermissionClient(apply=False)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "read-back did not match"):
                execute(request("rest.request", {
                    "method": "PUT", "path": "/actions/permissions/workflow",
                    "body": {"can_approve_pull_request_reviews": True},
                }), "app-token")

    def test_organization_policy_conflict_is_a_terminal_structured_rejection(self):
        client = self.WorkflowPermissionClient(deny=True, denial_status=422)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "PUT", "path": "/actions/permissions/workflow",
                "body": {"can_approve_pull_request_reviews": True},
            }), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "POLICY_CONFLICT")
        self.assertEqual([call[0] for call in client.calls], ["GET", "GET", "PUT"])

    def test_administration_denial_is_reported_without_retry_or_broader_permission(self):
        client = self.WorkflowPermissionClient(deny=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "PUT", "path": "/actions/permissions/workflow",
                "body": {"can_approve_pull_request_reviews": True},
            }), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "FORBIDDEN")
        self.assertEqual([call[0] for call in client.calls], ["GET", "GET", "PUT"])


class RepositoryAutoMergeExecutionTests(unittest.TestCase):
    class Client:
        def __init__(self, *, apply=True, readbacks=None):
            self.metadata = {"full_name": REPO, "allow_auto_merge": False}
            self.apply = apply
            self.readbacks = list(readbacks or [])
            self.get_calls = []
            self.writes = []

        def get(self, path):
            self.get_calls.append(path)
            if path != "/repos/" + REPO:
                raise AssertionError("unexpected GET " + path)
            if self.readbacks:
                return dict(self.readbacks.pop(0))
            return dict(self.metadata)

        def request(self, method, path, payload=None, **kwargs):
            self.writes.append((method, path, payload))
            if method == "PATCH" and path == "/repos/" + REPO:
                if self.apply:
                    self.metadata.update(payload or {})
                return dict(self.metadata), {}
            raise AssertionError("unexpected request " + method + " " + path)

    def test_auto_merge_update_changes_only_requested_setting_and_reads_it_back(self):
        client = self.Client()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.auto_merge.update", {"allow_auto_merge": True}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"], {
            "allow_auto_merge": True,
            "previous_allow_auto_merge": False,
            "changed": True,
            "verified": True,
        })
        self.assertEqual(client.writes, [("PATCH", "/repos/" + REPO, {"allow_auto_merge": True})])
        self.assertEqual(client.get_calls, ["/repos/" + REPO, "/repos/" + REPO, "/repos/" + REPO])

    def test_auto_merge_update_can_set_delete_branch_on_merge_and_verify_both(self):
        client = self.Client()
        client.metadata["delete_branch_on_merge"] = False
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.auto_merge.update", {
                "allow_auto_merge": True,
                "delete_branch_on_merge": True,
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"], {
            "allow_auto_merge": True,
            "previous_allow_auto_merge": False,
            "changed": True,
            "verified": True,
            "delete_branch_on_merge": True,
            "previous_delete_branch_on_merge": False,
            "changed_fields": ["allow_auto_merge", "delete_branch_on_merge"],
        })
        self.assertEqual(client.writes, [(
            "PATCH", "/repos/" + REPO,
            {"allow_auto_merge": True, "delete_branch_on_merge": True},
        )])

    def test_auto_merge_update_with_delete_branch_on_merge_is_idempotent(self):
        client = self.Client()
        client.metadata["allow_auto_merge"] = True
        client.metadata["delete_branch_on_merge"] = True
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.auto_merge.update", {
                "allow_auto_merge": True,
                "delete_branch_on_merge": True,
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data"]["changed"])
        self.assertEqual(result["data"]["changed_fields"], [])
        self.assertEqual(client.writes, [])

    def test_auto_merge_update_fails_when_delete_branch_readback_does_not_match(self):
        client = self.Client()
        client.metadata["delete_branch_on_merge"] = False
        client.apply = False
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "repository merge settings did not match"):
                execute(request("rest.repository.auto_merge.update", {
                    "allow_auto_merge": True,
                    "delete_branch_on_merge": True,
                }), "app-token")

    def test_auto_merge_update_rejects_non_boolean_delete_branch_on_merge(self):
        client = self.Client()
        client.metadata["delete_branch_on_merge"] = False
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "delete_branch_on_merge must be a boolean"):
                execute(request("rest.repository.auto_merge.update", {
                    "allow_auto_merge": True,
                    "delete_branch_on_merge": "true",
                }), "app-token")

    def test_auto_merge_update_is_idempotent_when_already_enabled(self):
        client = self.Client()
        client.metadata["allow_auto_merge"] = True
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.auto_merge.update", {"allow_auto_merge": True}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data"]["changed"])
        self.assertEqual(client.writes, [])
        self.assertEqual(client.get_calls, ["/repos/" + REPO, "/repos/" + REPO, "/repos/" + REPO])

    def test_auto_merge_update_fails_when_readback_does_not_match(self):
        client = self.Client(apply=False)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "did not match"):
                execute(request("rest.repository.auto_merge.update", {"allow_auto_merge": True}), "app-token")

    def test_auto_merge_update_tolerates_stale_first_read_then_matching_read(self):
        client = self.Client(readbacks=[
            {"full_name": REPO, "allow_auto_merge": False},
            {"full_name": REPO, "allow_auto_merge": False},
            {"full_name": REPO, "allow_auto_merge": False},
            {"full_name": REPO, "allow_auto_merge": True},
        ])
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep") as sleep:
            result = execute(request("rest.repository.auto_merge.update", {"allow_auto_merge": True}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(len(client.writes), 1)
        self.assertEqual(client.writes[0][0], "PATCH")
        self.assertEqual(len(client.get_calls), 4)
        sleep.assert_called_once_with(0.25)

    def test_auto_merge_update_fails_fast_on_readback_identity_mismatch(self):
        client = self.Client(readbacks=[
            {"full_name": REPO, "allow_auto_merge": False},
            {"full_name": REPO, "allow_auto_merge": False},
            {"full_name": "another-owner/repo", "allow_auto_merge": True},
        ])
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep") as sleep:
            with self.assertRaisesRegex(TaskError, "exact target repository"):
                execute(request("rest.repository.auto_merge.update", {"allow_auto_merge": True}), "app-token")
        self.assertEqual(len(client.writes), 1)
        self.assertEqual(len(client.get_calls), 3)
        sleep.assert_not_called()

    def test_auto_merge_update_persistent_mismatch_never_replays_patch(self):
        client = self.Client(apply=False)
        with patch("gateway.api_executor.GitHubClient", return_value=client), patch("gateway.api_executor.time.sleep") as sleep:
            with self.assertRaisesRegex(TaskError, "bounded read-back"):
                execute(request("rest.repository.auto_merge.update", {"allow_auto_merge": True}), "app-token")
        self.assertEqual(len(client.writes), 1)
        self.assertEqual(client.writes[0][0], "PATCH")
        self.assertEqual(len(client.get_calls), 6)
        self.assertEqual(sleep.call_count, 3)


class RepositoryDefaultBranchExecutionTests(unittest.TestCase):
    class Client:
        def __init__(self, *, current_default="research/reboot-core", branch_shas=None, apply=True):
            self.metadata = {"id": 123, "full_name": REPO, "default_branch": current_default}
            self.branch_shas = list(branch_shas or [SHA, SHA, SHA])
            self.branch_read_count = 0
            self.apply = apply
            self.get_calls = []
            self.writes = []

        def get(self, path):
            self.get_calls.append(path)
            if path == "/repos/" + REPO:
                return dict(self.metadata)
            if path == "/repos/" + REPO + "/git/ref/heads/main":
                index = min(self.branch_read_count, len(self.branch_shas) - 1)
                self.branch_read_count += 1
                return {
                    "ref": "refs/heads/main",
                    "object": {"sha": self.branch_shas[index]},
                }
            raise AssertionError("unexpected GET " + path)

        def request(self, method, path, payload=None, **kwargs):
            self.writes.append((method, path, payload, kwargs))
            if method == "PATCH" and path == "/repos/" + REPO:
                if self.apply:
                    self.metadata.update(payload or {})
                return dict(self.metadata), {}
            raise AssertionError("unexpected request " + method + " " + path)

    @staticmethod
    def params(**overrides):
        result = {
            "expected_current_default_branch": "research/reboot-core",
            "default_branch": "main",
            "expected_target_sha": SHA,
        }
        result.update(overrides)
        return result

    @patch("gateway.api_executor.GitHubClient")
    def test_default_branch_update_changes_only_requested_field_and_reads_back(self, client_type):
        client = self.Client()
        client_type.return_value = client
        result = execute(request("rest.repository.default_branch.update", self.params()), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"], {
            "request_id": "gateway-20261207-acceptance",
            "repository_id": 123,
            "previous_default_branch": "research/reboot-core",
            "default_branch": "main",
            "verified_target_sha": SHA,
            "readback_default_branch": "main",
            "readback_target_sha": SHA,
            "changed": True,
            "verified": True,
        })
        self.assertEqual(
            [(method, path, payload) for method, path, payload, _ in client.writes],
            [("PATCH", "/repos/" + REPO, {"default_branch": "main"})],
        )
        self.assertEqual(client.get_calls, [
            "/repos/" + REPO,
            "/repos/" + REPO + "/git/ref/heads/main",
            "/repos/" + REPO,
            "/repos/" + REPO + "/git/ref/heads/main",
            "/repos/" + REPO,
            "/repos/" + REPO + "/git/ref/heads/main",
        ])

    @patch("gateway.api_executor.GitHubClient")
    def test_default_branch_update_is_idempotent_when_already_current(self, client_type):
        client = self.Client(current_default="main")
        client_type.return_value = client
        result = execute(request("rest.repository.default_branch.update", self.params(
            expected_current_default_branch="main")), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data"]["changed"])
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(client.writes, [])

    @patch("gateway.api_executor.GitHubClient")
    def test_default_branch_update_rejects_stale_current_default_before_mutation(self, client_type):
        client = self.Client(current_default="main")
        client_type.return_value = client
        result = execute(request("rest.repository.default_branch.update", self.params()), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "STALE_DEFAULT_BRANCH")
        self.assertEqual(client.writes, [])
        self.assertEqual(client.get_calls, ["/repos/" + REPO])

    @patch("gateway.api_executor.GitHubClient")
    def test_default_branch_update_rejects_wrong_target_sha_before_mutation(self, client_type):
        client = self.Client()
        client_type.return_value = client
        result = execute(request("rest.repository.default_branch.update", self.params(
            expected_target_sha="b" * 40)), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "STALE_TARGET_SHA")
        self.assertEqual(client.writes, [])

    @patch("gateway.api_executor.GitHubClient")
    def test_default_branch_update_rechecks_target_sha_before_mutation(self, client_type):
        client = self.Client(branch_shas=[SHA, "b" * 40])
        client_type.return_value = client
        result = execute(request("rest.repository.default_branch.update", self.params()), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "STALE_TARGET_SHA")
        self.assertEqual(client.writes, [])

    @patch("gateway.api_executor.GitHubClient")
    def test_default_branch_update_requires_exact_repository_readback(self, client_type):
        client = self.Client(apply=False)
        client_type.return_value = client
        with self.assertRaisesRegex(TaskError, "did not match the requested repository"):
            execute(request("rest.repository.default_branch.update", self.params()), "app-token")
        self.assertEqual(len(client.writes), 1)

    @patch("gateway.api_executor.GitHubClient")
    def test_default_branch_update_rejects_target_sha_readback_mismatch(self, client_type):
        client = self.Client(branch_shas=[SHA, SHA, "b" * 40])
        client_type.return_value = client
        with self.assertRaisesRegex(TaskError, "did not match the requested repository"):
            execute(request("rest.repository.default_branch.update", self.params()), "app-token")
        self.assertEqual(len(client.writes), 1)


class RepositoryMetadataExecutionTests(unittest.TestCase):
    class MetadataClient:
        def __init__(self, *, apply_template=True):
            self.calls = []
            self.get_calls = []
            self.metadata = {"full_name": REPO, "default_branch": "main",
                "description": "Original description", "is_template": False}
            self.topics = ["original-topic"]
            self.readback_topics = None
            self.apply_template = apply_template

        def get(self, path):
            self.get_calls.append(path)
            if path == "/repos/" + REPO:
                return dict(self.metadata)
            if path == "/repos/" + REPO + "/topics":
                topics = self.topics if self.readback_topics is None else self.readback_topics
                return {"names": list(topics)}
            raise AssertionError("unexpected GET " + path)

        def request(self, method, path, payload=None, **kwargs):
            self.calls.append((method, path, payload, kwargs))
            if method == "PATCH" and path == "/repos/" + REPO:
                for key, value in (payload or {}).items():
                    if key != "is_template" or self.apply_template:
                        self.metadata[key] = value
                return dict(self.metadata), {}
            if method == "PUT" and path == "/repos/" + REPO + "/topics":
                self.topics = list(payload["names"])
                return {"names": self.topics}, {}
            raise AssertionError("unexpected request " + method + " " + path)

    def test_metadata_get_reuses_the_verified_target_identity_snapshot(self):
        client = self.MetadataClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.metadata.get", {}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"], client.metadata)
        self.assertEqual(client.get_calls, ["/repos/" + REPO])

    def test_template_flag_update_preserves_description_and_topics(self):
        client = self.MetadataClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.metadata.update", {"is_template": True}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["repository"]["is_template"])
        self.assertEqual(result["data"]["repository"]["description"], "Original description")
        self.assertEqual(result["data"]["topics"], ["original-topic"])
        self.assertEqual(result["data"]["verified_fields"], ["is_template"])
        self.assertEqual([(m, p, body) for m, p, body, _ in client.calls],
            [("PATCH", "/repos/" + REPO, {"is_template": True})])

    def test_combined_metadata_update_changes_only_requested_fields(self):
        client = self.MetadataClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.metadata.update", {
                "description": "Updated", "topics": ["new-topic"], "is_template": True}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["repository"]["description"], "Updated")
        self.assertTrue(result["data"]["repository"]["is_template"])
        self.assertEqual(result["data"]["topics"], ["new-topic"])
        self.assertEqual([call[:3] for call in client.calls], [
            ("PATCH", "/repos/" + REPO, {"description": "Updated", "is_template": True}),
            ("PUT", "/repos/" + REPO + "/topics", {"names": ["new-topic"]}),
        ])

    def test_topics_readback_accepts_same_topics_in_different_order(self):
        client = self.MetadataClient()
        client.readback_topics = ["second-topic", "first-topic"]
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.metadata.update", {
                "topics": ["first-topic", "second-topic"]}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(sorted(result["data"]["topics"]), ["first-topic", "second-topic"])
        self.assertIn("topics", result["data"]["verified_fields"])

    def test_topics_readback_rejects_missing_or_extra_topics(self):
        for readback in (["first-topic"], ["first-topic", "second-topic", "extra-topic"]):
            client = self.MetadataClient()
            client.readback_topics = readback
            with self.subTest(readback=readback):
                with patch("gateway.api_executor.GitHubClient", return_value=client):
                    with self.assertRaisesRegex(TaskError, "Topics did not match"):
                        execute(request("rest.repository.metadata.update", {
                            "topics": ["first-topic", "second-topic"]}), "app-token")

    def test_template_flag_update_fails_when_readback_does_not_match(self):
        client = self.MetadataClient(apply_template=False)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "template flag did not match"):
                execute(request("rest.repository.metadata.update", {"is_template": True}), "app-token")


class GatewayInstanceQualificationExecutorTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "schema_version": 1,
            "gateway_repository": "mojtaba-arvin/github-agent-gateway",
            "gateway_repository_id": 1485549376,
            "gateway_app_id": 6081322,
            "gateway_ref": SHA,
            "gateway_visibility": "public",
            "gateway_skill_version": "0.1.0-dev.9",
        }
        self.params = {
            "instance_config": self.config,
            "required_permissions": {"contents": "read"},
        }

    @patch("gateway.instance.discover_gateway_instance")
    @patch("gateway.api_executor.GitHubClient")
    def test_gh022_uses_gateway_read_token_and_exact_target_app_token(self, client_type, discover):
        client = client_type.return_value
        client.get.return_value = {"full_name": REPO, "id": 98765}
        discover.return_value = {
            "qualified": True,
            "status": "GATEWAY_INSTANCE_QUALIFIED",
            "gateway": {"repository_id": 1485549376, "ref": SHA},
            "target": {"repository_id": 98765, "repository": REPO},
        }
        result = execute(
            request("gateway.instance.qualify", self.params),
            "target-installation-token",
            gateway_token="gateway-read-token",
            target_app_id=6081322,
            target_installation_id=444,
        )
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["qualification"]["qualified"])
        discover.assert_called_once_with(
            self.config, REPO,
            gateway_token="gateway-read-token",
            target_app_token="target-installation-token",
            required_permissions={"contents": "read"},
            target_app_id=6081322,
            target_installation_id=444,
        )
        self.assertEqual(client.get.call_args.args[0], "/repos/" + REPO)
        client.request.assert_not_called()

    @patch("gateway.instance.discover_gateway_instance")
    @patch("gateway.api_executor.GitHubClient")
    def test_gh022_preserves_structured_fail_closed_qualification(self, client_type, discover):
        client = client_type.return_value
        client.get.return_value = {"full_name": REPO, "id": 98765}
        discover.return_value = {
            "qualified": False,
            "status": "GATEWAY_INSTALLATION_NOT_VERIFIED",
            "stage": "app_installation",
            "message": "The target App installation is not verified.",
        }
        result = execute(
            request("gateway.instance.qualify", self.params),
            "target-installation-token",
            gateway_token="gateway-read-token",
            target_app_id=6081322,
            target_installation_id=444,
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["qualification"]["status"], "GATEWAY_INSTALLATION_NOT_VERIFIED")
        client.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class InstallationInventoryExecutionTests(unittest.TestCase):
    def setUp(self):
        self._app_jwt_patch = patch.dict(os.environ, {"GATEWAY_APP_JWT": "test-app-jwt"})
        self._app_jwt_patch.start()
        self.addCleanup(self._app_jwt_patch.stop)

    def _inventory(self):
        return [
            {"id": 1484734686, "full_name": "mojtaba-arvin/openstrategist",
             "owner": {"id": 6056661, "login": "mojtaba-arvin"},
             "visibility": "public", "private": False, "default_branch": "main",
             "archived": False, "disabled": False},
            {"id": 101, "full_name": "mojtaba-arvin/public-service",
             "owner": {"id": 6056661, "login": "mojtaba-arvin"},
             "visibility": "public", "private": False, "default_branch": "main",
             "archived": False, "disabled": False},
            {"id": 102, "full_name": "mojtaba-arvin/private-sentinel",
             "owner": {"id": 6056661, "login": "mojtaba-arvin"},
             "visibility": "private", "private": True, "default_branch": "main",
             "archived": False, "disabled": False},
            {"id": 103, "full_name": "mojtaba-arvin/internal-sentinel",
             "owner": {"id": 6056661, "login": "mojtaba-arvin"},
             "visibility": "internal", "private": True, "default_branch": "main",
             "archived": False, "disabled": False},
            {"id": 104, "full_name": "another-owner/collaborator-repo",
             "owner": {"id": 9999, "login": "another-owner"},
             "visibility": "public", "private": False, "default_branch": "main",
             "archived": False, "disabled": False},
        ]

    def _installation_info(self):
        return {
            "id": 189590100,
            "permissions": {
                "metadata": "read",
                "contents": "write",
                "pull_requests": "write",
                "issues": "write",
                "actions": "write",
                "administration": "read",
            },
        }

    def _request(self):
        return request("rest.installation.repositories.list", {
            "owner_id": 6056661,
            "owner_login": "mojtaba-arvin",
            "observation_id": "gateway-20261210-run-01",
        }, request_id="gateway-20261210-gh023-01", repository="mojtaba-arvin/openstrategist")

    def test_gh023_returns_only_public_owner_repositories_and_sanitized_provenance(self):
        class Client:
            def __init__(self, token):
                self.expected_repository_id = None
            def get(self, path):
                self.asserted_path = path
                if path == "/app/installations/189590100":
                    return self_test._installation_info()
                return {
                    "id": 1484734686,
                    "full_name": "mojtaba-arvin/openstrategist",
                    "visibility": "public",
                    "private": False,
                    "owner": {"id": 6056661, "login": "mojtaba-arvin"},
                }
            def paginate_installation_repositories(self):
                return self_test._inventory(), 1
        self_test = self
        with patch("gateway.api_executor.GitHubClient", Client):
            result = execute(self._request(), "installation-token", actor_id=6056661,
                actor_login="mojtaba-arvin", target_installation_id=189590100)
        self.assertEqual(result["status"], "ok")
        data = result["data"]
        self.assertEqual(data["owner"], {"github_user_id": 6056661, "login": "mojtaba-arvin"})
        self.assertEqual(data["source"]["installation_id"], "189590100")
        self.assertEqual(data["pagination_exhausted"], True)
        self.assertEqual(data["installation_permissions"], {
            "metadata": "read",
            "contents": "write",
            "pull_requests": "write",
            "issues": "write",
            "actions": "write",
            "administration": "read",
        })
        self.assertEqual([item["id"] for item in data["repositories"]], [101, 1484734686])
        serialized = json.dumps(data)
        self.assertNotIn("private-sentinel", serialized)
        self.assertNotIn("internal-sentinel", serialized)
        self.assertNotIn("collaborator-repo", serialized)
        self.assertNotIn('"102"', serialized)
        self.assertNotIn('"103"', serialized)
        self.assertNotIn('"104"', serialized)

    def test_gh023_rejects_actor_mismatch_before_inventory_read(self):
        class Client:
            def __init__(self, token):
                pass
            def get(self, path):
                if path == "/app/installations/189590100":
                    return self_test._installation_info()
                return {
                    "id": 1484734686, "full_name": "mojtaba-arvin/openstrategist",
                    "visibility": "public", "private": False,
                    "owner": {"id": 6056661, "login": "mojtaba-arvin"},
                }
            def paginate_installation_repositories(self):
                raise AssertionError("inventory must not be read for a mismatched actor")
        with patch("gateway.api_executor.GitHubClient", Client):
            with self.assertRaisesRegex(TaskError, "authenticated Gateway Issue actor"):
                execute(self._request(), "installation-token", actor_id=9999,
                    actor_login="another-owner", target_installation_id=189590100)

    def test_gh023_requires_exact_target_to_be_public_and_present_in_installation(self):
        class Client:
            def __init__(self, token):
                pass
            def get(self, path):
                if path == "/app/installations/189590100":
                    return self_test._installation_info()
                return {
                    "id": 1484734686, "full_name": "mojtaba-arvin/openstrategist",
                    "visibility": "private", "private": True,
                    "owner": {"id": 6056661, "login": "mojtaba-arvin"},
                }
            def paginate_installation_repositories(self):
                raise AssertionError("private target must be rejected before enumeration")
        with patch("gateway.api_executor.GitHubClient", Client):
            with self.assertRaisesRegex(TaskError, "verified public repository"):
                execute(self._request(), "installation-token", actor_id=6056661,
                    actor_login="mojtaba-arvin", target_installation_id=189590100)

    def test_gh023_requires_app_jwt_for_installation_permissions(self):
        with patch.dict(os.environ, {"GATEWAY_APP_JWT": ""}):
            with patch("gateway.api_executor.GitHubClient") as client_type:
                client_type.return_value.get.return_value = {
                    "id": 1484734686, "full_name": "mojtaba-arvin/openstrategist",
                    "visibility": "public", "private": False,
                    "owner": {"id": 6056661, "login": "mojtaba-arvin"},
                }
                with self.assertRaisesRegex(TaskError, "short-lived Gateway App JWT is required"):
                    execute(self._request(), "installation-token", actor_id=6056661,
                        actor_login="mojtaba-arvin", target_installation_id=189590100)

    def test_gh023_rejects_mismatched_authenticated_installation_identity(self):
        class Client:
            def __init__(self, token):
                pass
            def get(self, path):
                if path == "/app/installations/189590100":
                    info = self_test._installation_info()
                    info["id"] = 999
                    return info
                return {
                    "id": 1484734686, "full_name": "mojtaba-arvin/openstrategist",
                    "visibility": "public", "private": False,
                    "owner": {"id": 6056661, "login": "mojtaba-arvin"},
                }
            def paginate_installation_repositories(self):
                raise AssertionError("inventory must not be read for a mismatched installation")
        self_test = self
        with patch("gateway.api_executor.GitHubClient", Client):
            with self.assertRaisesRegex(TaskError, "does not match the protected target installation"):
                execute(self._request(), "installation-token", actor_id=6056661,
                    actor_login="mojtaba-arvin", target_installation_id=189590100)

    def test_gh023_rejects_missing_installation_permission_map(self):
        class Client:
            def __init__(self, token):
                pass
            def get(self, path):
                if path == "/app/installations/189590100":
                    return {"id": 189590100}
                return {
                    "id": 1484734686, "full_name": "mojtaba-arvin/openstrategist",
                    "visibility": "public", "private": False,
                    "owner": {"id": 6056661, "login": "mojtaba-arvin"},
                }
            def paginate_installation_repositories(self):
                raise AssertionError("inventory must not be read without permission evidence")
        with patch("gateway.api_executor.GitHubClient", Client):
            with self.assertRaisesRegex(TaskError, "installation permission evidence is missing or malformed"):
                execute(self._request(), "installation-token", actor_id=6056661,
                    actor_login="mojtaba-arvin", target_installation_id=189590100)

    def test_gh023_rejects_malformed_installation_permission_value(self):
        class Client:
            def __init__(self, token):
                pass
            def get(self, path):
                if path == "/app/installations/189590100":
                    info = self_test._installation_info()
                    info["permissions"]["contents"] = "admin"
                    return info
                return {
                    "id": 1484734686, "full_name": "mojtaba-arvin/openstrategist",
                    "visibility": "public", "private": False,
                    "owner": {"id": 6056661, "login": "mojtaba-arvin"},
                }
            def paginate_installation_repositories(self):
                raise AssertionError("inventory must not be read with malformed permission evidence")
        self_test = self
        with patch("gateway.api_executor.GitHubClient", Client):
            with self.assertRaisesRegex(TaskError, "installation permission evidence is missing or malformed"):
                execute(self._request(), "installation-token", actor_id=6056661,
                    actor_login="mojtaba-arvin", target_installation_id=189590100)

    def test_gh023_reports_ungranted_installation_scopes_as_none(self):
        class Client:
            def __init__(self, token):
                pass
            def get(self, path):
                if path == "/app/installations/189590100":
                    return {
                        "id": 189590100,
                        "permissions": {"metadata": "read", "contents": "read", "issues": "write"},
                    }
                return {
                    "id": 1484734686, "full_name": "mojtaba-arvin/openstrategist",
                    "visibility": "public", "private": False,
                    "owner": {"id": 6056661, "login": "mojtaba-arvin"},
                }
            def paginate_installation_repositories(self):
                return self_test._inventory(), 1
        self_test = self
        with patch("gateway.api_executor.GitHubClient", Client):
            result = execute(self._request(), "installation-token", actor_id=6056661,
                actor_login="mojtaba-arvin", target_installation_id=189590100)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["installation_permissions"], {
            "metadata": "read", "contents": "read", "pull_requests": "none",
            "issues": "write", "actions": "none", "administration": "none",
        })



    def test_gh023_rejects_missing_target_from_installation_inventory(self):
        class Client:
            def __init__(self, token):
                pass
            def get(self, path):
                if path == "/app/installations/189590100":
                    return self_test._installation_info()
                return {
                    "id": 1484734686, "full_name": "mojtaba-arvin/openstrategist",
                    "visibility": "public", "private": False,
                    "owner": {"id": 6056661, "login": "mojtaba-arvin"},
                }
            def paginate_installation_repositories(self):
                return [self_test._inventory()[1]], 1
        self_test = self
        with patch("gateway.api_executor.GitHubClient", Client):
            with self.assertRaisesRegex(TaskError, "same App installation inventory"):
                execute(self._request(), "installation-token", actor_id=6056661,
                    actor_login="mojtaba-arvin", target_installation_id=189590100)


class InstallationPaginationTests(unittest.TestCase):
    def test_installation_pagination_requires_exact_pages_and_total_count(self):
        client = GitHubClient("test-token")
        responses = [
            ({"total_count": 2, "repositories": [{"id": 1}, {"id": 2}]},
             {"link": ""}),
        ]
        with patch.object(client, "request", side_effect=responses):
            records, pages = client.paginate_installation_repositories()
        self.assertEqual([item["id"] for item in records], [1, 2])
        self.assertEqual(pages, 1)

    def test_installation_pagination_follows_only_the_next_page_for_the_same_endpoint(self):
        client = GitHubClient("test-token")
        responses = [
            ({"total_count": 2, "repositories": [{"id": 1}]},
             {"link": '<https://api.github.com/installation/repositories?per_page=100&page=2>; rel="next"'}),
            ({"total_count": 2, "repositories": [{"id": 2}]}, {"link": ""}),
        ]
        with patch.object(client, "request", side_effect=responses) as request_call:
            records, pages = client.paginate_installation_repositories()
        self.assertEqual([item["id"] for item in records], [1, 2])
        self.assertEqual(pages, 2)
        self.assertEqual(request_call.call_args_list[1].args, ("GET", "/installation/repositories?per_page=100&page=2"))

    def test_installation_pagination_rejects_truncated_inventory(self):
        client = GitHubClient("test-token")
        with patch.object(client, "request", return_value=(
            {"total_count": 2, "repositories": [{"id": 1}]}, {"link": ""}
        )):
            with self.assertRaisesRegex(TaskError, "before total_count"):
                client.paginate_installation_repositories()

    def test_installation_pagination_rejects_duplicate_ids_and_foreign_next_links(self):
        client = GitHubClient("test-token")
        duplicate = {"total_count": 2, "repositories": [{"id": 1}, {"id": 1}]}
        with patch.object(client, "request", return_value=(duplicate, {"link": ""})):
            with self.assertRaisesRegex(TaskError, "duplicate repository identity"):
                client.paginate_installation_repositories()
        first_page = {"total_count": 2, "repositories": [{"id": 1}]}
        with patch.object(client, "request", return_value=(first_page, {
            "link": '<https://evil.invalid/installation/repositories?per_page=100&page=2>; rel="next"'
        })):
            with self.assertRaisesRegex(TaskError, "unexpected host or endpoint"):
                client.paginate_installation_repositories()


class GitHubClientResponseBudgetTests(unittest.TestCase):
    class Response:
        status = 200
        headers = {}

        def __init__(self, body: bytes):
            self.body = body

        def read(self, size: int = -1) -> bytes:
            return self.body if size < 0 else self.body[:size]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class Opener:
        def __init__(self, body: bytes):
            self.body = body

        def open(self, _request, timeout=None):
            return GitHubClientResponseBudgetTests.Response(self.body)

    def _client_with_body(self, body: bytes):
        client = GitHubClient("test-token")
        return client, patch("gateway.api_executor.urllib.request.build_opener",
                             return_value=self.Opener(body))

    def test_nonrecursive_git_tree_metadata_has_an_eight_megabyte_budget(self):
        body = b'{"truncated": false, "tree": []}' + (b" " * 1_100_000)
        client, opener = self._client_with_body(body)
        with opener, patch("gateway.api_executor.record_api_request"):
            result = client.get("/repos/example-org/example-repo/git/trees/" + SHA)
        self.assertEqual(result, {"truncated": False, "tree": []})

    def test_recursive_tree_reads_keep_the_one_megabyte_budget(self):
        body = b'{"truncated": false, "tree": []}' + (b" " * 1_100_000)
        client, opener = self._client_with_body(body)
        with opener, patch("gateway.api_executor.record_api_request"):
            with self.assertRaisesRegex(TaskError, "1 MB limit"):
                client.get("/repos/example-org/example-repo/git/trees/" + SHA + "?recursive=1")

    def test_non_tree_routes_keep_the_one_megabyte_budget(self):
        body = b'{"items": []}' + (b" " * 1_100_000)
        client, opener = self._client_with_body(body)
        with opener, patch("gateway.api_executor.record_api_request"):
            with self.assertRaisesRegex(TaskError, "1 MB limit"):
                client.get("/repos/example-org/example-repo/issues?per_page=100")

    def test_nonrecursive_tree_responses_above_eight_megabytes_fail_with_route_diagnostics(self):
        body = b'{"truncated": false, "tree": []}' + (b" " * 8_100_000)
        client, opener = self._client_with_body(body)
        with opener, patch("gateway.api_executor.record_api_request"):
            with self.assertRaisesRegex(TaskError, "git/trees/" + SHA + " exceeds the 8 MB limit"):
                client.get("/repos/example-org/example-repo/git/trees/" + SHA)


class BootstrapAdoptionExecutorTests(unittest.TestCase):
    @patch("gateway.bootstrap_adoption.execute")
    @patch("gateway.api_executor.GitHubClient")
    def test_gh021_forwards_separate_child_token(self, client_type, bootstrap_execute):
        client = client_type.return_value
        client.get.return_value = {"full_name": REPO, "id": 98765}
        bootstrap_execute.return_value = {"status": "ok"}
        req = request("bootstrap.adoption", {
            "contract_version": 1,
            "operation": "preview",
            "source_commit": BOOTSTRAP_SOURCE_COMMIT,
            "profile": "standard-agent",
        })
        with patch.dict("os.environ", {"GATEWAY_CHILD_APP_TOKEN": "child-read-only-token"}):
            result = execute(
                req,
                "parent-target-app-token",
                gateway_token="gateway-read-token",
                target_app_id=6081322,
                target_installation_id=444,
            )
        self.assertEqual(result, {"status": "ok"})
        bootstrap_execute.assert_called_once_with(
            req,
            target_app_token="parent-target-app-token",
            child_app_token="child-read-only-token",
            gateway_token="gateway-read-token",
            target_app_id=6081322,
            target_installation_id=444,
            target_repository_id=98765,
        )


class BootstrapTemplateUpdateRoutingTests(unittest.TestCase):
    def test_template_update_modes_use_the_gateway_owned_adapter(self):
        class TargetClient:
            expected_repository_id = None

            def get(self, path):
                return {"full_name": REPO, "id": 4242}

        for mode, extra in (
            ("template_update_preview", {}),
            ("template_update_apply", {
                "destination_base_sha": "b" * 40,
                "plan_digest": "c" * 64,
                "idempotency_key": template_update_key("b" * 40, "c" * 64),
            }),
        ):
            with self.subTest(mode=mode):
                request_params = {
                    "contract_version": 1,
                    "operation": mode,
                    "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
                    **extra,
                }
                req = request("bootstrap.adoption", request_params)
                expected = {"operation": "bootstrap.adoption", "status": "ok", "data": {"mode": mode}}
                with patch.dict(os.environ, {"GATEWAY_CHILD_APP_TOKEN": "separate-read-only-child-token"}):
                    with patch("gateway.api_executor.GitHubClient", return_value=TargetClient()):
                        with patch("gateway.bootstrap_template_update.execute", return_value=expected) as adapter:
                            result = execute(
                                req,
                                "target-installation-token",
                                gateway_token="gateway-source-read-token",
                                target_app_id=6081322,
                                target_installation_id=189590100,
                            )
                self.assertEqual(result, expected)
                self.assertEqual(adapter.call_args.kwargs["target_app_token"], "target-installation-token")
                self.assertEqual(adapter.call_args.kwargs["target_repository_id"], 4242)
                self.assertNotEqual(
                    adapter.call_args.kwargs["target_app_token"],
                    adapter.call_args.kwargs["child_app_token"],
                )
                self.assertEqual(adapter.call_args.kwargs["child_app_token"], "separate-read-only-child-token")

class WorkflowDispatchPriorRunOutcomeTests(unittest.TestCase):
    def prior_run(self, *, status, conclusion=None, run_id=123):
        return {
            "id": run_id,
            "workflow_id": 77,
            "path": ".github/workflows/ci.yml@refs/heads/main",
            "repository": {"full_name": REPO},
            "head_branch": "main",
            "head_sha": SHA,
            "display_title": "ci / gateway-20261207-acceptance",
            "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
            "status": status,
            "conclusion": conclusion,
        }

    def execute_with_prior_runs(self, runs):
        class ExistingRuns(FakeClient):
            def get(self, path):
                if "/runs?event=workflow_dispatch&per_page=20" in path:
                    self.get_calls.append(path)
                    return {"workflow_runs": list(runs)}
                return super().get(path)

        client = ExistingRuns()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id",
            }), "app-token")
        dispatch_posts = [
            call for call in client.calls
            if call[0] == "POST" and call[1].endswith("/dispatches")
        ]
        return result, dispatch_posts

    def test_active_prior_run_is_returned_with_exact_identity(self):
        result, dispatch_posts = self.execute_with_prior_runs([
            self.prior_run(status="in_progress")
        ])
        self.assertEqual(result["status"], "already_dispatched")
        self.assertEqual(result["data"]["run_id"], 123)
        self.assertEqual(result["data"]["status"], "in_progress")
        self.assertFalse(dispatch_posts)

    def test_successful_prior_run_is_returned_with_success_conclusion(self):
        result, dispatch_posts = self.execute_with_prior_runs([
            self.prior_run(status="completed", conclusion="success")
        ])
        self.assertEqual(result["status"], "already_dispatched")
        self.assertEqual(result["data"]["conclusion"], "success")
        self.assertFalse(dispatch_posts)

    def test_cancelled_prior_run_is_not_reported_as_success(self):
        result, dispatch_posts = self.execute_with_prior_runs([
            self.prior_run(status="completed", conclusion="cancelled")
        ])
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["run_id"], 123)
        self.assertEqual(result["data"]["conclusion"], "cancelled")
        self.assertIn("non-success terminal conclusion", result["warning"])
        self.assertFalse(dispatch_posts)

    def test_failed_prior_run_is_not_reported_as_success(self):
        result, dispatch_posts = self.execute_with_prior_runs([
            self.prior_run(status="completed", conclusion="failure")
        ])
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["conclusion"], "failure")
        self.assertFalse(dispatch_posts)

    def test_multiple_prior_runs_are_ambiguous_and_never_redispatched(self):
        result, dispatch_posts = self.execute_with_prior_runs([
            self.prior_run(status="completed", conclusion="success", run_id=123),
            self.prior_run(status="completed", conclusion="cancelled", run_id=124),
        ])
        self.assertEqual(result["status"], "result_unconfirmed")
        self.assertFalse(result["data"]["retry_authorized"])
        self.assertEqual(result["data"]["matching_run_count"], 2)
        self.assertFalse(dispatch_posts)

class WorkflowDispatchCurrentRunExclusionTests(unittest.TestCase):
    def test_current_queue_run_with_same_request_id_does_not_block_target_dispatch(self):
        current = {
            "id": 123, "workflow_id": 77,
            "path": ".github/workflows/ci.yml@refs/heads/main",
            "repository": {"full_name": REPO}, "head_branch": "main", "head_sha": SHA,
            "display_title": "queue / gateway-20261207-acceptance",
            "html_url": f"https://github.com/{REPO}/actions/runs/123",
            "status": "in_progress", "conclusion": None,
        }
        target = {
            "id": 124, "workflow_id": 77,
            "path": ".github/workflows/ci.yml@refs/heads/main",
            "repository": {"full_name": REPO}, "event": "workflow_dispatch", "head_branch": "main", "head_sha": SHA,
            "display_title": "ci / gateway-20261207-acceptance",
            "html_url": f"https://github.com/{REPO}/actions/runs/124",
            "status": "queued", "conclusion": None,
        }

        class CurrentAndTargetRuns(FakeClient):
            def request(self, method, path, payload=None, **kwargs):
                if path.endswith("/actions/workflows/ci.yml/dispatches"):
                    self.calls.append((method, path, payload, kwargs))
                    self.dispatch_payload = dict(payload or {})
                    return {
                        "workflow_run_id": 124,
                        "run_url": f"https://api.github.com/repos/{REPO}/actions/runs/124",
                        "html_url": f"https://github.com/{REPO}/actions/runs/124",
                    }, {}
                return super().request(method, path, payload, **kwargs)

            def get(self, path):
                if path.endswith("/actions/runs/124"):
                    self.get_calls.append(path)
                    return target
                if "/runs?event=workflow_dispatch&per_page=20" in path:
                    self.get_calls.append(path)
                    self.workflow_runs_calls += 1
                    return {"workflow_runs": [current] if self.workflow_runs_calls == 1 else [current, target]}
                return super().get(path)

        client = CurrentAndTargetRuns()
        with patch("gateway.api_executor.GitHubClient", return_value=client), \
             patch("gateway.api_executor.time.sleep"), \
             patch.dict(os.environ, {"GATEWAY_CURRENT_RUN_ID": "123"}):
            result = execute(request("workflow.dispatch", {
                "workflow": "ci.yml", "ref": "main", "inputs": {},
                "request_id_input": "gateway_request_id",
            }), "app-token")

        self.assertEqual(result["status"], "dispatched")
        self.assertEqual(result["data"]["run_id"], 124)
        self.assertTrue(any(method == "POST" and path.endswith("/dispatches")
                            for method, path, _, _ in client.calls))



class UnrelatedHistoryRefDeleteTests(unittest.TestCase):
    BRANCH_SHA = "b" * 40
    DEFAULT_TREE_SHA = "c" * 40
    BRANCH_TREE_SHA = "d" * 40
    NESTED_TREE_SHA = "e" * 40
    SHARED_BLOB_SHA = "f" * 40
    UNIQUE_BLOB_SHA = "9" * 40

    class UnrelatedHistoryClient(FakeClient):
        def __init__(self, *, truncated=False, same_tree=False, compare_status=404):
            super().__init__()
            self.truncated = truncated
            self.same_tree = same_tree
            self.compare_status = compare_status

        def get(self, path):
            if path.endswith("/git/ref/heads/old-branch"):
                if self.deleted_ref:
                    raise GitHubAPIError(404, "not found")
                return {"object": {"sha": UnrelatedHistoryRefDeleteTests.BRANCH_SHA}}
            if path.endswith("/compare/main...old-branch"):
                raise GitHubAPIError(self.compare_status, "comparison unavailable")
            if path.endswith("/git/commits/" + UnrelatedHistoryRefDeleteTests.BRANCH_SHA):
                return {"sha": UnrelatedHistoryRefDeleteTests.BRANCH_SHA,
                        "tree": {"sha": UnrelatedHistoryRefDeleteTests.BRANCH_TREE_SHA}, "parents": []}
            if path.endswith("/git/commits/" + SHA):
                return {"sha": SHA, "tree": {"sha": UnrelatedHistoryRefDeleteTests.DEFAULT_TREE_SHA}, "parents": []}
            if path.endswith("/git/trees/" + UnrelatedHistoryRefDeleteTests.BRANCH_TREE_SHA + "?recursive=1"):
                entries = [
                    {"path": "README.md", "type": "blob", "mode": "100644",
                     "sha": UnrelatedHistoryRefDeleteTests.SHARED_BLOB_SHA},
                ]
                if not self.same_tree:
                    entries.extend([
                        {"path": "T16", "type": "tree", "mode": "040000",
                         "sha": UnrelatedHistoryRefDeleteTests.NESTED_TREE_SHA},
                        {"path": "T16/report.md", "type": "blob", "mode": "100644",
                         "sha": UnrelatedHistoryRefDeleteTests.UNIQUE_BLOB_SHA},
                    ])
                return {"truncated": self.truncated, "tree": entries}
            if path.endswith("/git/trees/" + UnrelatedHistoryRefDeleteTests.DEFAULT_TREE_SHA):
                return {"truncated": False, "tree": [
                    {"path": "README.md", "type": "blob", "mode": "100644",
                     "sha": UnrelatedHistoryRefDeleteTests.SHARED_BLOB_SHA},
                ]}
            if path.endswith("/git/trees/" + UnrelatedHistoryRefDeleteTests.BRANCH_TREE_SHA):
                entries = [
                    {"path": "README.md", "type": "blob", "mode": "100644",
                     "sha": UnrelatedHistoryRefDeleteTests.SHARED_BLOB_SHA},
                ]
                if not self.same_tree:
                    entries.append({"path": "T16", "type": "tree", "mode": "040000",
                                    "sha": UnrelatedHistoryRefDeleteTests.NESTED_TREE_SHA})
                return {"truncated": False, "tree": entries}
            if path.endswith("/git/trees/" + UnrelatedHistoryRefDeleteTests.NESTED_TREE_SHA):
                return {"truncated": False, "tree": [
                    {"path": "report.md", "type": "blob", "mode": "100644",
                     "sha": UnrelatedHistoryRefDeleteTests.UNIQUE_BLOB_SHA},
                ]}
            return super().get(path)

        def paginate(self, path):
            if path.endswith("/branches?per_page=100"):
                return [{"name": "old-branch",
                         "commit": {"sha": UnrelatedHistoryRefDeleteTests.BRANCH_SHA}}]
            return super().paginate(path)

    def _params(self, **overrides):
        values = delete_params(
            expected_sha=self.BRANCH_SHA,
            expected_default_branch_sha=SHA,
            lifecycle_disposition="DISCARD",
            confirm_unique_content_discard=True,
            lifecycle_evidence="Owner reviewed heads/old-branch at " + self.BRANCH_SHA
            + "; only explicitly discarded paths differ from the default tree.",
        )
        values.update(overrides)
        return values

    def test_ref_delete_uses_bounded_tree_comparison_for_unrelated_history(self):
        client = self.UnrelatedHistoryClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", self._params()), "app-token")
        data = result["data"]
        self.assertEqual(data["comparison_mode"], "tree_only")
        self.assertIsNone(data["ahead_by"])
        self.assertIsNone(data["behind_by"])
        self.assertIsNone(data["history_only"])
        self.assertEqual(data["discarded_unique_paths"], ["T16/report.md"])
        self.assertEqual(data["changed_path_count"], 2)
        self.assertEqual(data["tree_inspection"], "bounded_tree_only_and_path_scoped_nonrecursive")
        self.assertTrue(data["unique_content_discarded"])
        self.assertTrue(client.deleted_ref)

    def test_ref_delete_uses_bounded_tree_only_fallback_for_oversized_compare_response(self):
        class OversizedCompare(self.UnrelatedHistoryClient):
            def get(self, path):
                if path.endswith("/compare/main...old-branch"):
                    raise GitHubResponseTooLarge("GET", path, 1_000_000, 1_000_001)
                return super().get(path)

        client = OversizedCompare(same_tree=True)
        params = delete_params(
            expected_sha=self.BRANCH_SHA,
            expected_default_branch_sha=SHA,
            lifecycle_disposition="DELETE",
            lifecycle_evidence=(
                f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}; "
                "bounded tree inspection confirms no unique branch content."
            ),
            confirm_no_linked_issue_work=True,
        )
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", params), "app-token")

        data = result["data"]
        self.assertEqual(data["comparison_mode"], "tree_only")
        self.assertIsNone(data["ahead_by"])
        self.assertIsNone(data["behind_by"])
        self.assertIsNone(data["history_only"])
        self.assertEqual(data["changed_path_count"], 1)
        self.assertTrue(data["changed_paths_preserved"])
        self.assertFalse(data["unique_content_discarded"])
        self.assertTrue(client.deleted_ref)

    def test_ref_delete_returns_typed_incomplete_evidence_when_oversized_compare_fallback_is_truncated(self):
        class OversizedCompare(self.UnrelatedHistoryClient):
            def get(self, path):
                if path.endswith("/compare/main...old-branch"):
                    raise GitHubResponseTooLarge("GET", path, 1_000_000, 1_000_001)
                return super().get(path)

        client = OversizedCompare(truncated=True, same_tree=True)
        params = delete_params(
            expected_sha=self.BRANCH_SHA,
            expected_default_branch_sha=SHA,
            lifecycle_disposition="DELETE",
            lifecycle_evidence=(
                f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}; "
                "tree-only proof must be complete before deletion."
            ),
            confirm_no_linked_issue_work=True,
        )
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError) as raised:
                execute(request("rest.refs.delete", params), "app-token")

        self.assertEqual(raised.exception.code, "LIFECYCLE_EVIDENCE_INCOMPLETE")
        self.assertEqual(raised.exception.stage, "branch_unique_commit_comparison")
        self.assertIn("incomplete, truncated, or oversized", str(raised.exception))
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_returns_typed_incomplete_evidence_when_oversized_compare_path_tree_is_truncated(self):
        class TruncatedDefaultPathTree(self.UnrelatedHistoryClient):
            def get(self, path):
                if path.endswith("/compare/main...old-branch"):
                    raise GitHubResponseTooLarge("GET", path, 1_000_000, 1_000_001)
                if path.endswith("/git/trees/" + UnrelatedHistoryRefDeleteTests.DEFAULT_TREE_SHA):
                    return {"truncated": True, "tree": []}
                return super().get(path)

        client = TruncatedDefaultPathTree(same_tree=True)
        params = delete_params(
            expected_sha=self.BRANCH_SHA,
            expected_default_branch_sha=SHA,
            lifecycle_disposition="DELETE",
            lifecycle_evidence=(
                f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}; "
                "all path-scoped tree reads must be complete."
            ),
            confirm_no_linked_issue_work=True,
        )
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(TaskError) as raised:
                execute(request("rest.refs.delete", params), "app-token")

        self.assertEqual(raised.exception.code, "LIFECYCLE_EVIDENCE_INCOMPLETE")
        self.assertEqual(raised.exception.stage, "branch_unique_commit_comparison")
        self.assertIn("nonrecursive path tree inventory is incomplete or truncated", str(raised.exception))
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_fails_closed_for_truncated_unrelated_history_tree(self):
        client = self.UnrelatedHistoryClient(truncated=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "incomplete, truncated, or oversized"):
                execute(request("rest.refs.delete", self._params()), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_does_not_fallback_for_non_404_compare_errors(self):
        client = self.UnrelatedHistoryClient(compare_status=403)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaises(GitHubAPIError) as raised:
                execute(request("rest.refs.delete", self._params()), "app-token")
        self.assertEqual(raised.exception.status, 403)
        self.assertEqual(raised.exception.stage, "branch_unique_commit_comparison")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_rejects_discard_when_unrelated_history_has_no_unique_paths(self):
        client = self.UnrelatedHistoryClient(same_tree=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "DISCARD disposition was supplied but no unique tree content"):
                execute(request("rest.refs.delete", self._params()), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_rejects_delete_disposition_for_unrelated_unique_paths(self):
        client = self.UnrelatedHistoryClient()
        params = self._params(lifecycle_disposition="DELETE")
        params.pop("confirm_unique_content_discard")
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "branch has unique tree content not preserved"):
                execute(request("rest.refs.delete", params), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_fails_closed_for_malformed_unrelated_history_tree_path(self):
        class MalformedTree(self.UnrelatedHistoryClient):
            def get(self, path):
                if path.endswith("/git/trees/" + UnrelatedHistoryRefDeleteTests.BRANCH_TREE_SHA + "?recursive=1"):
                    return {"truncated": False, "tree": [
                        {"path": "../escape", "type": "blob", "mode": "100644", "sha": UnrelatedHistoryRefDeleteTests.UNIQUE_BLOB_SHA},
                    ]}
                return super().get(path)

        client = MalformedTree()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "invalid or duplicate entry"):
                execute(request("rest.refs.delete", self._params()), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

    def test_ref_delete_fails_closed_for_oversized_unrelated_history_tree(self):
        class OversizedTree(self.UnrelatedHistoryClient):
            def get(self, path):
                if path.endswith("/git/trees/" + UnrelatedHistoryRefDeleteTests.BRANCH_TREE_SHA + "?recursive=1"):
                    return {"truncated": False, "tree": [
                        {"path": f"file-{index}.json", "type": "blob", "mode": "100644",
                         "sha": UnrelatedHistoryRefDeleteTests.UNIQUE_BLOB_SHA}
                        for index in range(601)
                    ]}
                return super().get(path)

        client = OversizedTree()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "incomplete, truncated, or oversized"):
                execute(request("rest.refs.delete", self._params()), "app-token")
        self.assertFalse(any(call[0] == "DELETE" for call in client.calls))

class ReplacementPrRefDeleteTests(unittest.TestCase):
    BRANCH_SHA = "b" * 40
    DEFAULT_SHA = "a" * 40
    MERGE_SHA = "c" * 40
    BRANCH_TREE = "d" * 40
    DEFAULT_TREE = "e" * 40
    MERGE_TREE = "f" * 40

    class ReplacementPrClient(FakeClient):
        def __init__(self, *, mismatch=False, merged=True, wrong_base=False):
            super().__init__()
            self.BRANCH_SHA = ReplacementPrRefDeleteTests.BRANCH_SHA
            self.DEFAULT_SHA = ReplacementPrRefDeleteTests.DEFAULT_SHA
            self.MERGE_SHA = ReplacementPrRefDeleteTests.MERGE_SHA
            self.BRANCH_TREE = ReplacementPrRefDeleteTests.BRANCH_TREE
            self.DEFAULT_TREE = ReplacementPrRefDeleteTests.DEFAULT_TREE
            self.MERGE_TREE = ReplacementPrRefDeleteTests.MERGE_TREE
            self.mismatch = mismatch
            self.merged = merged
            self.wrong_base = wrong_base

        def get(self, path):
            if path.endswith("/git/ref/heads/old-branch"):
                if self.deleted_ref:
                    raise GitHubAPIError(404, "not found")
                return {"object": {"sha": ReplacementPrRefDeleteTests.BRANCH_SHA}}
            if path.endswith("/git/ref/heads/main"):
                self.default_branch_reads += 1
                return {"object": {"sha": ReplacementPrRefDeleteTests.DEFAULT_SHA}}
            if path.endswith("/branches/old-branch"):
                return {"name": "old-branch", "protected": False}
            if path.endswith("/compare/main...old-branch"):
                return {
                    "ahead_by": 2, "behind_by": 3,
                    "commits": [{}, {}],
                    "files": [{"filename": "SKILL.md"}, {"filename": "bootstrap-manifest.json"}],
                }
            if path.endswith("/pulls/630"):
                return {
                    "number": 630,
                    "state": "closed",
                    "merged_at": "2026-12-15T00:00:00Z" if self.merged else None,
                    "base": {
                        "ref": "main",
                        "repo": {"full_name": "example-org/example-repo" if not self.wrong_base else "other-org/other-repo"},
                    },
                    "head": {
                        "ref": "replacement-branch",
                        "sha": "9" * 40,
                        "repo": {"full_name": "example-org/replacement-branch"},
                    },
                    "merge_commit_sha": ReplacementPrRefDeleteTests.MERGE_SHA,
                }
            if path.endswith("/compare/" + self.MERGE_SHA + "..." + self.DEFAULT_SHA + "?per_page=1"):
                return {
                    "ahead_by": 4,
                    "behind_by": 0,
                    "merge_base_commit": {"sha": self.MERGE_SHA},
                }
            commit_trees = {
                self.BRANCH_SHA: self.BRANCH_TREE,
                self.DEFAULT_SHA: self.DEFAULT_TREE,
                self.MERGE_SHA: self.MERGE_TREE,
            }
            for commit_sha, tree_sha in commit_trees.items():
                if path.endswith("/git/commits/" + commit_sha):
                    return {"sha": commit_sha, "tree": {"sha": tree_sha}}
            if path.endswith("/git/trees/" + self.BRANCH_TREE):
                return {"truncated": False, "tree": [
                    {"path": "SKILL.md", "type": "blob", "mode": "100644", "sha": "1" * 40},
                    {"path": "bootstrap-manifest.json", "type": "blob", "mode": "100644", "sha": "2" * 40},
                ]}
            if path.endswith("/git/trees/" + self.DEFAULT_TREE):
                return {"truncated": False, "tree": [
                    {"path": "SKILL.md", "type": "blob", "mode": "100644", "sha": "3" * 40},
                    {"path": "bootstrap-manifest.json", "type": "blob", "mode": "100644", "sha": "4" * 40},
                ]}
            if path.endswith("/git/trees/" + self.MERGE_TREE):
                return {"truncated": False, "tree": [
                    {"path": "SKILL.md", "type": "blob", "mode": "100644", "sha": "1" * 40},
                    {"path": "bootstrap-manifest.json", "type": "blob", "mode": "100644",
                     "sha": "8" * 40 if self.mismatch else "2" * 40},
                ]}
            return super().get(path)

        def paginate(self, path):
            if path.endswith("/branches?per_page=100"):
                return [{"name": "old-branch", "commit": {"sha": self.BRANCH_SHA}}]
            if path.endswith("/commits/" + self.BRANCH_SHA + "/pulls?per_page=100"):
                return []
            if path.endswith("/rulesets?includes_parents=true"):
                return []
            if path.endswith("/pulls?state=open&per_page=100"):
                return []
            if path.endswith("/issues?state=open&per_page=100"):
                return []
            if "/actions/runs?branch=" in path:
                return []
            return super().paginate(path)

    def _params(self, **overrides):
        params = delete_params(
            expected_sha=self.BRANCH_SHA,
            expected_default_branch_sha=self.DEFAULT_SHA,
            lifecycle_evidence=(
                f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}. "
                f"Protected default branch main is {self.DEFAULT_SHA}. "
                "Replacement PR #630 merged the exact changed-path content to main; "
                "all linked work is closed and no active workflows remain."
            ),
            replacement_pr_number=630,
        )
        params.update(overrides)
        return params

    def test_ref_delete_bounds_replacement_pr_reachability_after_oversized_unbounded_compare(self):
        class OversizedUnboundedCompareClient(self.ReplacementPrClient):
            def get(self, path):
                unbounded = "/repos/example-org/example-repo/compare/" + self.MERGE_SHA + "..." + self.DEFAULT_SHA
                if path == unbounded:
                    self.get_calls.append(path)
                    raise GitHubResponseTooLarge("GET", path, 1_000_000, 1_000_001)
                if path.endswith("?per_page=1"):
                    self.get_calls.append(path)
                return super().get(path)

        client = OversizedUnboundedCompareClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", self._params()), "app-token")
        self.assertTrue(result["data"]["replacement_pr_content_preserved"])
        bounded_path = "/repos/example-org/example-repo/compare/" + self.MERGE_SHA + "..." + self.DEFAULT_SHA + "?per_page=1"
        self.assertIn(bounded_path, client.get_calls)
        self.assertNotIn(
            "/repos/example-org/example-repo/compare/" + self.MERGE_SHA + "..." + self.DEFAULT_SHA,
            client.get_calls,
        )

    def test_ref_delete_accepts_squash_replayed_content_from_replacement_pr(self):
        client = self.ReplacementPrClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", self._params()), "app-token")
        data = result["data"]
        self.assertEqual(data["deleted_ref"], "heads/old-branch")
        self.assertTrue(data["merged_pr_content_preserved"])
        self.assertTrue(data["replacement_pr_content_preserved"])
        self.assertEqual(data["replacement_pr_number"], 630)
        self.assertEqual(data["replacement_pr_merge_commit_sha"], self.MERGE_SHA)
        self.assertTrue(client.deleted_ref)

    def test_ref_delete_requires_replacement_pr_to_be_named_and_delete_disposition(self):
        client = self.ReplacementPrClient()
        invalid = (
            self._params(lifecycle_evidence=f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}; no replacement PR is named."),
            self._params(lifecycle_disposition="DISCARD", confirm_unique_content_discard=True),
        )
        for params in invalid:
            with self.subTest(params=params):
                with patch("gateway.api_executor.GitHubClient", return_value=client):
                    with self.assertRaisesRegex(TaskError, "replacement_pr_number must be positive"):
                        execute(request("rest.refs.delete", params), "app-token")
        self.assertFalse(client.deleted_ref)

    def test_ref_delete_rejects_replacement_pr_when_any_changed_path_differs(self):
        client = self.ReplacementPrClient(mismatch=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "branch has unique tree content not preserved"):
                execute(request("rest.refs.delete", self._params()), "app-token")
        self.assertFalse(client.deleted_ref)

    def test_ref_delete_rejects_unmerged_or_wrong_base_replacement_pr(self):
        for client in (self.ReplacementPrClient(merged=False), self.ReplacementPrClient(wrong_base=True)):
            with self.subTest(client=client):
                with patch("gateway.api_executor.GitHubClient", return_value=client):
                    with self.assertRaisesRegex(TaskError, "branch has unique tree content not preserved"):
                        execute(request("rest.refs.delete", self._params()), "app-token")
                self.assertFalse(client.deleted_ref)


    def test_ref_delete_transfers_exact_content_to_open_replacement_pr(self):
        class OpenReplacementPrClient(self.ReplacementPrClient):
            HEAD_SHA = "9" * 40
            HEAD_TREE = "7" * 40

            def __init__(self, *, mismatch=False, stale_head=False, wrong_base=False):
                super().__init__(merged=False, mismatch=mismatch, wrong_base=wrong_base)
                self.stale_head = stale_head
                self.pr_reads = 0

            def get(self, path):
                if path.endswith("/pulls/630"):
                    self.pr_reads += 1
                    head_sha = "8" * 40 if self.stale_head else self.HEAD_SHA
                    return {
                        "number": 630,
                        "state": "open",
                        "merged_at": None,
                        "base": {
                            "ref": "main",
                            "repo": {"full_name": "other-org/other-repo" if self.wrong_base else "example-org/example-repo"},
                        },
                        "head": {
                            "ref": "replacement-branch",
                            "sha": head_sha,
                            "repo": {"full_name": "example-org/example-repo"},
                        },
                        "merge_commit_sha": None,
                    }
                if path.endswith("/git/commits/" + self.HEAD_SHA):
                    return {"sha": self.HEAD_SHA, "tree": {"sha": self.HEAD_TREE}}
                if path.endswith("/git/trees/" + self.HEAD_TREE):
                    return {"truncated": False, "tree": [
                        {"path": "SKILL.md", "type": "blob", "mode": "100644", "sha": "1" * 40},
                        {"path": "bootstrap-manifest.json", "type": "blob", "mode": "100644",
                         "sha": "8" * 40 if self.mismatch else "2" * 40},
                    ]}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/pulls?state=open&per_page=100"):
                    return [{"head": {"ref": "replacement-branch"}, "base": {"ref": "main"}}]
                return super().paginate(path)

        client = OpenReplacementPrClient()
        params = self._params(
            lifecycle_evidence=(
                f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}. "
                f"Protected default branch main is {self.DEFAULT_SHA}. "
                f"Replacement PR #630 branch replacement-branch head {client.HEAD_SHA}; "
                "every changed path is byte-identical on the open replacement PR."
            ),
            replacement_pr_branch="replacement-branch",
            replacement_pr_head_sha=client.HEAD_SHA,
        )
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.refs.delete", params), "app-token")
        data = result["data"]
        self.assertTrue(data["replacement_pr_content_preserved"])
        self.assertTrue(data["transferred_to_open_pr"])
        self.assertFalse(data["merged_pr_content_preserved"])
        self.assertFalse(data["preserved_on_default_branch"])
        self.assertFalse(data["unique_content_discarded"])
        self.assertEqual(data["replacement_pr_number"], 630)
        self.assertEqual(data["replacement_pr_branch"], "replacement-branch")
        self.assertEqual(data["replacement_pr_head_sha"], client.HEAD_SHA)
        self.assertEqual(len(data["replacement_pr_path_evidence"]), 2)
        self.assertTrue(client.deleted_ref)

    def test_ref_delete_rejects_mismatched_stale_or_wrong_target_open_replacement_pr(self):
        for client in (
            self.ReplacementPrClient(merged=False),
        ):
            with self.subTest(client=client):
                params = self._params(
                    lifecycle_evidence=(
                        f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}; "
                        f"replacement PR #630 branch replacement-branch head {'9' * 40}."
                    ),
                    replacement_pr_branch="replacement-branch",
                    replacement_pr_head_sha="9" * 40,
                )
                with patch("gateway.api_executor.GitHubClient", return_value=client):
                    with self.assertRaisesRegex(TaskError, "branch has unique tree content not preserved"):
                        execute(request("rest.refs.delete", params), "app-token")
                self.assertFalse(client.deleted_ref)

        class OpenReplacementPrClient(self.ReplacementPrClient):
            HEAD_SHA = "9" * 40
            HEAD_TREE = "7" * 40

            def __init__(self, *, mismatch=False, stale_head=False, wrong_base=False, wrong_branch=False):
                super().__init__(merged=False, mismatch=mismatch, wrong_base=wrong_base)
                self.stale_head = stale_head
                self.wrong_branch = wrong_branch

            def get(self, path):
                if path.endswith("/pulls/630"):
                    head_sha = "8" * 40 if self.stale_head else self.HEAD_SHA
                    return {
                        "number": 630,
                        "state": "open",
                        "merged_at": None,
                        "base": {"ref": "main", "repo": {"full_name": "other-org/other-repo" if self.wrong_base else "example-org/example-repo"}},
                        "head": {
                            "ref": "wrong-branch" if self.wrong_branch else "replacement-branch",
                            "sha": head_sha,
                            "repo": {"full_name": "example-org/example-repo"},
                        },
                        "merge_commit_sha": None,
                    }
                if path.endswith("/git/commits/" + self.HEAD_SHA):
                    return {"sha": self.HEAD_SHA, "tree": {"sha": self.HEAD_TREE}}
                if path.endswith("/git/trees/" + self.HEAD_TREE):
                    return {"truncated": False, "tree": [
                        {"path": "SKILL.md", "type": "blob", "mode": "100644", "sha": "1" * 40},
                        {"path": "bootstrap-manifest.json", "type": "blob", "mode": "100644",
                         "sha": "8" * 40 if self.mismatch else "2" * 40},
                    ]}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/pulls?state=open&per_page=100"):
                    return [{"head": {"ref": "replacement-branch"}, "base": {"ref": "main"}}]
                return super().paginate(path)

        for client in (
            OpenReplacementPrClient(mismatch=True),
            OpenReplacementPrClient(stale_head=True),
            OpenReplacementPrClient(wrong_base=True),
            OpenReplacementPrClient(wrong_branch=True),
        ):
            with self.subTest(client=client):
                params = self._params(
                    lifecycle_evidence=(
                        f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}; "
                        f"replacement PR #630 branch replacement-branch head {client.HEAD_SHA}."
                    ),
                    replacement_pr_branch="replacement-branch",
                    replacement_pr_head_sha=client.HEAD_SHA,
                )
                with patch("gateway.api_executor.GitHubClient", return_value=client):
                    with self.assertRaisesRegex(TaskError, "branch has unique tree content not preserved"):
                        execute(request("rest.refs.delete", params), "app-token")
                self.assertFalse(client.deleted_ref)

    def test_ref_delete_rechecks_open_replacement_pr_head_before_delete(self):
        class HeadChangesAfterProof(self.ReplacementPrClient):
            HEAD_SHA = "9" * 40
            HEAD_TREE = "7" * 40

            def __init__(self):
                super().__init__(merged=False)
                self.pr_reads = 0

            def get(self, path):
                if path.endswith("/pulls/630"):
                    self.pr_reads += 1
                    head_sha = self.HEAD_SHA if self.pr_reads == 1 else "8" * 40
                    return {
                        "number": 630,
                        "state": "open",
                        "merged_at": None,
                        "base": {"ref": "main", "repo": {"full_name": "example-org/example-repo"}},
                        "head": {"ref": "replacement-branch", "sha": head_sha, "repo": {"full_name": "example-org/example-repo"}},
                        "merge_commit_sha": None,
                    }
                if path.endswith("/git/commits/" + self.HEAD_SHA):
                    return {"sha": self.HEAD_SHA, "tree": {"sha": self.HEAD_TREE}}
                if path.endswith("/git/trees/" + self.HEAD_TREE):
                    return {"truncated": False, "tree": [
                        {"path": "SKILL.md", "type": "blob", "mode": "100644", "sha": "1" * 40},
                        {"path": "bootstrap-manifest.json", "type": "blob", "mode": "100644", "sha": "2" * 40},
                    ]}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/pulls?state=open&per_page=100"):
                    return [{"head": {"ref": "replacement-branch"}, "base": {"ref": "main"}}]
                return super().paginate(path)

        client = HeadChangesAfterProof()
        params = self._params(
            lifecycle_evidence=(
                f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}; "
                f"replacement PR #630 branch replacement-branch head {client.HEAD_SHA}."
            ),
            replacement_pr_branch="replacement-branch",
            replacement_pr_head_sha=client.HEAD_SHA,
        )
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "replacement PR head or transferred path content changed"):
                execute(request("rest.refs.delete", params), "app-token")
        self.assertFalse(client.deleted_ref)


    def test_ref_delete_rejects_open_replacement_pr_closed_before_delete(self):
        class ClosedBeforeDelete(self.ReplacementPrClient):
            HEAD_SHA = "9" * 40
            HEAD_TREE = "7" * 40

            def __init__(self):
                super().__init__(merged=False)
                self.pr_reads = 0

            def get(self, path):
                if path.endswith("/pulls/630"):
                    self.pr_reads += 1
                    return {
                        "number": 630,
                        "state": "closed" if self.pr_reads > 1 else "open",
                        "merged_at": None,
                        "base": {"ref": "main", "repo": {"full_name": "example-org/example-repo"}},
                        "head": {
                            "ref": "replacement-branch",
                            "sha": self.HEAD_SHA,
                            "repo": {"full_name": "example-org/example-repo"},
                        },
                        "merge_commit_sha": None,
                    }
                if path.endswith("/git/commits/" + self.HEAD_SHA):
                    return {"sha": self.HEAD_SHA, "tree": {"sha": self.HEAD_TREE}}
                if path.endswith("/git/trees/" + self.HEAD_TREE):
                    return {"truncated": False, "tree": [
                        {"path": "SKILL.md", "type": "blob", "mode": "100644", "sha": "1" * 40},
                        {"path": "bootstrap-manifest.json", "type": "blob", "mode": "100644", "sha": "2" * 40},
                    ]}
                return super().get(path)

            def paginate(self, path):
                if path.endswith("/pulls?state=open&per_page=100"):
                    return [{"head": {"ref": "replacement-branch"}, "base": {"ref": "main"}}]
                return super().paginate(path)

        client = ClosedBeforeDelete()
        params = self._params(
            lifecycle_evidence=(
                f"Exact target ref heads/old-branch at expected SHA {self.BRANCH_SHA}; "
                f"replacement PR #630 branch replacement-branch head {client.HEAD_SHA}."
            ),
            replacement_pr_branch="replacement-branch",
            replacement_pr_head_sha=client.HEAD_SHA,
        )
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "replacement PR head or transferred path content changed"):
                execute(request("rest.refs.delete", params), "app-token")
        self.assertFalse(client.deleted_ref)


class BootstrapRepositoryAdministrationAuditTests(unittest.TestCase):
    class Client:
        def __init__(self, *, auto_merge=True, delete_branch=True, include_contract=True,
                     pr_merge_sha=SHA, rulesets_forbidden=False, branch_protection_404=False,
                     installation_permissions=None, installation_id=444, app_id=67890):
            self.get_calls = []
            self.paginate_calls = []
            self.rulesets_forbidden = rulesets_forbidden
            self.branch_protection_404 = branch_protection_404
            self.installation = {
                "id": installation_id,
                "app_id": app_id,
                "permissions": installation_permissions or {
                    "metadata": "read", "contents": "write", "pull_requests": "read", "administration": "read"
                },
            }
            self.manifest = {
                "schema_version": 2,
                "repository": REPO,
                "template_provenance": {
                    "source_repository": "mojtaba-arvin/github-repository-bootstrap",
                    "source_commit": "92b040156a49e87f9dce5b8cb03bfb64d4ae9659",
                },
            }
            if include_contract:
                self.manifest["repository_administration"] = {
                    "contract_version": 1,
                    "desired": {
                        "allow_auto_merge": True,
                        "delete_branch_on_merge": True,
                        "merge_methods": "PRESERVE_EXISTING",
                        "rulesets": "PRESERVE_EXISTING",
                    },
                }
            self.pull = {
                "state": "closed",
                "merged": True,
                "merge_commit_sha": pr_merge_sha,
                "base": {"ref": "main", "repo": {"full_name": REPO}},
            }
            self.metadata = {
                "full_name": REPO,
                "id": 4242,
                "owner": {"login": "mojtaba-arvin", "type": "User"},
                "default_branch": "main",
                "allow_auto_merge": auto_merge,
                "delete_branch_on_merge": delete_branch,
                "allow_merge_commit": True,
                "allow_rebase_merge": False,
                "allow_squash_merge": True,
            }

        def request(self, method, path):
            if method == "GET" and path == "/installation":
                return self.installation, {}
            raise AssertionError(f"unexpected request: {method} {path}")

        def get(self, path):
            self.get_calls.append(path)
            if path == f"/repos/{REPO}/pulls/42":
                return self.pull
            if path == f"/repos/{REPO}/commits/{SHA}":
                return {"sha": SHA}
            if path == f"/repos/{REPO}/git/trees/{SHA}?recursive=1":
                return {"truncated": False, "tree": [
                    {"path": ".github/workflows/branch-name-enforcement.yml", "type": "blob", "mode": "100644"},
                    {"path": "scripts/enforce_branch_name.py", "type": "blob", "mode": "100644"},
                ]}
            if path == f"/repos/{REPO}/contents/bootstrap-manifest.json?ref={SHA}":
                raw = json.dumps(self.manifest).encode("utf-8")
                return {
                    "encoding": "base64",
                    "content": base64.b64encode(raw).decode("ascii"),
                    "sha": "manifest-blob-sha",
                }
            if path == f"/repos/{REPO}/contents/.github/workflows/branch-name-enforcement.yml?ref={SHA}":
                raw = ("name: Branch name enforcement\non:\n  create:\npermissions:\n  contents: write\n      persist-credentials: false\n      python3 scripts/enforce_branch_name.py\n").encode("utf-8")
                return {"encoding": "base64", "content": base64.b64encode(raw).decode("ascii"), "sha": "9c815d0f3c0095ce833e3f70ac67fcf4feaa782b"}
            if path == f"/repos/{REPO}/contents/scripts/enforce_branch_name.py?ref={SHA}":
                raw = ("import re\nBRANCH_NAME_RE = re.compile(r\"(?:feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-[1-9][0-9]*(?:-recovery-[1-9][0-9]*)?\")\ndef valid_branch_name(name):\n    return name == \"main\" or BRANCH_NAME_RE.fullmatch(name) is not None\n").encode("utf-8")
                return {"encoding": "base64", "content": base64.b64encode(raw).decode("ascii"), "sha": "4f9001029885575760609c3309330a7c1e75cafa"}
            if path == f"/repos/{REPO}/branches/main/protection":
                if self.branch_protection_404:
                    raise GitHubAPIError(404, "Not Found")
                return {"required_status_checks": {"strict": True}, "required_pull_request_reviews": {"required_approving_review_count": 1}}
            raise AssertionError(f"unexpected GET path: {path}")

        def paginate(self, path):
            self.paginate_calls.append(path)
            if self.rulesets_forbidden:
                raise GitHubAPIError(403, "Resource not accessible by integration")
            return [{"id": 10, "name": "protect-main", "target": "branch", "enforcement": "active"}]

    def make_request(self):
        return request("bootstrap.adoption", {
            "contract_version": 1,
            "operation": "repository_admin_audit",
            "merged_pr_number": 42,
            "merge_sha": SHA,
        })

    def target_info(self, **overrides):
        value = {
            "full_name": REPO,
            "id": 4242,
            "owner": {"login": "mojtaba-arvin", "type": "User"},
            "default_branch": "main",
            "allow_auto_merge": True,
            "delete_branch_on_merge": True,
            "allow_merge_commit": True,
            "allow_rebase_merge": False,
            "allow_squash_merge": True,
        }
        value.update(overrides)
        return value

    def test_exact_merged_target_returns_match_without_mutation(self):
        from gateway.bootstrap_repository_admin import execute as audit
        client = self.Client()
        result = audit(self.make_request(), client=client, target_info=self.target_info(), repository_id=4242, target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40)
        data = result["data"]
        self.assertEqual(data["status"], "MATCH")
        self.assertEqual(data["audit_status"], "OBSERVED")
        self.assertEqual(data["administration_status"], "MATCH")
        self.assertEqual(data["request_id"], "gateway-20261207-acceptance")
        self.assertTrue(data["idempotency_key"])
        self.assertTrue(data["observed_at"])
        self.assertEqual(data["file_sync_status"], "MERGED_VERIFIED")
        self.assertEqual(data["merge_sha"], SHA)
        self.assertEqual(data["manifest_blob_sha"], "manifest-blob-sha")
        self.assertEqual(data["observed"]["active_rulesets"][0]["id"], 10)
        self.assertEqual(data["observed"]["branch_protection_state"], "CONFIGURED")
        self.assertEqual(data["observed"]["settings"]["allow_merge_commit"], True)
        self.assertEqual(data["observed"]["settings"]["allow_rebase_merge"], False)
        self.assertEqual(data["observed"]["settings"]["allow_squash_merge"], True)
        self.assertFalse(data["mutation_performed"])
        self.assertFalse(data["gh024_requested"])
        self.assertEqual(client.paginate_calls, [f"/repos/{REPO}/rulesets?per_page=100"])

    def test_false_auto_merge_returns_needs_update_without_mutation(self):
        from gateway.bootstrap_repository_admin import execute as audit
        client = self.Client(auto_merge=False)
        result = audit(self.make_request(), client=client, target_info=self.target_info(allow_auto_merge=False), repository_id=4242, target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40)
        self.assertEqual(result["data"]["status"], "NEEDS_UPDATE")
        self.assertEqual(result["data"]["audit_status"], "OBSERVED")
        self.assertEqual(result["data"]["comparison"]["allow_auto_merge"], False)
        self.assertFalse(result["data"]["mutation_performed"])
        self.assertFalse(result["data"]["gh024_requested"])

    def test_missing_legacy_contract_is_not_configured_not_success(self):
        from gateway.bootstrap_repository_admin import execute as audit
        client = self.Client(include_contract=False)
        result = audit(self.make_request(), client=client, target_info=self.target_info(), repository_id=4242, target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40)
        self.assertEqual(result["data"]["status"], "NOT_CONFIGURED")
        self.assertEqual(result["data"]["audit_status"], "NOT_CONFIGURED")
        self.assertEqual(result["data"]["administration_status"], "NOT_CONFIGURED")

    def test_legacy_manifest_with_incomplete_settings_is_unknown_not_not_configured(self):
        from gateway.bootstrap_repository_admin import execute as audit
        client = self.Client(include_contract=False)
        incomplete = self.target_info(
            allow_auto_merge=None,
            delete_branch_on_merge=None,
            allow_merge_commit=None,
            allow_rebase_merge=None,
            allow_squash_merge=None,
        )
        result = audit(
            self.make_request(), client=client, target_info=incomplete, repository_id=4242,
            target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40,
        )
        self.assertEqual(result["data"]["status"], "UNKNOWN")
        self.assertEqual(result["data"]["reason"], "INCOMPLETE_REPOSITORY_SETTINGS_READ")

    def test_stale_merge_sha_and_target_identity_return_unknown(self):
        from gateway.bootstrap_repository_admin import execute as audit
        client = self.Client(pr_merge_sha="b" * 40)
        result = audit(self.make_request(), client=client, target_info=self.target_info(), repository_id=4242, target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40)
        self.assertEqual(result["data"]["status"], "UNKNOWN")
        self.assertEqual(result["data"]["audit_status"], "UNKNOWN")
        self.assertEqual(result["data"]["reason"], "MERGED_PR_BINDING_MISMATCH")
        wrong_target = self.target_info(full_name="another-owner/repo")
        result = audit(self.make_request(), client=client, target_info=wrong_target, repository_id=4242, target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40)
        self.assertEqual(result["data"]["status"], "UNKNOWN")
        self.assertEqual(result["data"]["reason"], "TARGET_IDENTITY_MISMATCH")

    def test_forbidden_ruleset_read_is_not_reported_as_match(self):
        from gateway.bootstrap_repository_admin import execute as audit
        client = self.Client(rulesets_forbidden=True)
        result = audit(self.make_request(), client=client, target_info=self.target_info(), repository_id=4242, target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40)
        self.assertEqual(result["data"]["status"], "FORBIDDEN")
        self.assertEqual(result["data"]["audit_status"], "FORBIDDEN")
        self.assertEqual(result["data"]["reason"], "ADMINISTRATION_READ_FAILED")

    def test_same_request_and_target_produce_stable_retry_key(self):
        from gateway.bootstrap_repository_admin import execute as audit
        request = self.make_request()
        first = audit(request, client=self.Client(), target_info=self.target_info(), repository_id=4242, target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40)["data"]
        second = audit(request, client=self.Client(), target_info=self.target_info(), repository_id=4242, target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40)["data"]
        self.assertEqual(first["idempotency_key"], second["idempotency_key"])
        self.assertEqual(first["request_id"], second["request_id"])
        self.assertEqual(first["merge_sha"], second["merge_sha"])

    def test_absent_branch_protection_is_observed_without_mutation(self):
        from gateway.bootstrap_repository_admin import execute as audit
        client = self.Client(branch_protection_404=True)
        result = audit(self.make_request(), client=client, target_info=self.target_info(), repository_id=4242, target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40)
        self.assertEqual(result["data"]["status"], "MATCH")
        self.assertEqual(result["data"]["audit_status"], "OBSERVED")
        self.assertEqual(result["data"]["observed"]["branch_protection_state"], "NOT_CONFIGURED")



    def test_target_installation_token_is_not_used_for_app_installation_endpoint(self):
        from gateway.bootstrap_repository_admin import execute as audit
        client = self.Client(
            installation_permissions={"metadata": "read", "contents": "write", "pull_requests": "read"},
            installation_id=445,
            app_id=99999,
        )
        result = audit(
            self.make_request(), client=client, target_info=self.target_info(), repository_id=4242,
            target_app_id=67890, target_installation_id=444, gateway_sha="f" * 40,
        )
        self.assertEqual(result["data"]["status"], "MATCH")
        self.assertNotIn("/installation", client.get_calls)
        self.assertEqual(len(client.paginate_calls), 1)


class BootstrapRepositoryAdministrationAuditRoutingTests(unittest.TestCase):
    def test_audit_mode_uses_gateway_owned_read_only_adapter(self):
        class TargetClient:
            expected_repository_id = None

            def get(self, path):
                self.path = path
                return {
                    "full_name": REPO,
                    "id": 4242,
                    "default_branch": "main",
                    "allow_auto_merge": True,
                    "delete_branch_on_merge": True,
                    "allow_merge_commit": True,
                    "allow_rebase_merge": False,
                    "allow_squash_merge": True,
                }

        req = request("bootstrap.adoption", {
            "contract_version": 1,
            "operation": "repository_admin_audit",
            "merged_pr_number": 42,
            "merge_sha": SHA,
        })
        expected = {"operation": "bootstrap.adoption", "status": "ok", "data": {"mode": "repository_admin_audit"}}
        with patch("gateway.api_executor.GitHubClient", return_value=TargetClient()) as client_factory:
            with patch("gateway.bootstrap_repository_admin.execute", return_value=expected) as adapter:
                result = execute(req, "target-installation-token", target_app_id=67890, target_installation_id=444)
        self.assertEqual(result, expected)
        self.assertEqual(adapter.call_args.kwargs["repository_id"], 4242)
        self.assertEqual(adapter.call_args.kwargs["target_app_id"], 67890)
        self.assertEqual(adapter.call_args.kwargs["target_installation_id"], 444)
        self.assertEqual(adapter.call_args.kwargs["target_info"]["full_name"], REPO)
        self.assertIs(adapter.call_args.kwargs["client"], client_factory.return_value)


class ImmutableReleasePolicyExecutionTests(unittest.TestCase):
    def test_bodyless_enable_put_succeeds_only_after_enabled_readback(self):
        client = FakeClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "PUT", "path": "/immutable-releases",
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["verified_fields"], ["enabled"])
        self.assertEqual(result["data"]["readback"], {
            "enabled": True, "enforced_by_owner": False,
        })
        self.assertEqual(
            [(method, path) for method, path, _, _ in client.calls],
            [("PUT", "/repos/example-org/example-repo/immutable-releases")],
        )
        self.assertEqual(
            client.get_calls[-1],
            "/repos/example-org/example-repo/immutable-releases",
        )

    def test_bodyless_enable_put_rejects_readback_that_does_not_confirm_enabled(self):
        from gateway.api_executor import _verify_generic_rest_readback
        with self.assertRaisesRegex(TaskError, "enabled=true"):
            _verify_generic_rest_readback(
                "PUT", "/immutable-releases", None,
                {"enabled": False, "enforced_by_owner": False},
            )

    def test_bodyless_enable_put_rejects_unexpected_request_body(self):
        from gateway.api_executor import _verify_generic_rest_readback
        with self.assertRaisesRegex(TaskError, "bodyless PUT"):
            _verify_generic_rest_readback(
                "PUT", "/immutable-releases", {"enabled": True},
                {"enabled": True, "enforced_by_owner": False},
            )


class MutationLifecycleEvidenceTests(unittest.TestCase):
    class Response:
        def __init__(self, status, body):
            self.status = status
            self.headers = {"Content-Type": "application/json"}
            self.body = body
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, limit=-1):
            return self.body if limit < 0 else self.body[:limit]

    class Opener:
        def __init__(self, outcomes):
            self.outcomes = list(outcomes)
        def open(self, request, timeout=0):
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    def test_successful_mutation_records_safe_digest_and_readback(self):
        opener = self.Opener([
            self.Response(200, b'{"allow_auto_merge":true}'),
            self.Response(200, b'{"allow_auto_merge":true}'),
        ])
        client = GitHubClient("test-token")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=opener):
            client.request("PATCH", "/repos/example-org/example-repo", {"allow_auto_merge": True})
            client.request("GET", "/repos/example-org/example-repo")
        evidence = client.mutation_evidence[0]
        self.assertEqual(evidence["outcome"], "accepted")
        self.assertTrue(evidence["accepted"])
        self.assertEqual(evidence["http_status"], 200)
        self.assertEqual(len(evidence["request_sha256"]), 64)
        self.assertNotIn("allow_auto_merge", json.dumps(evidence))
        self.assertEqual(evidence["readbacks"][0]["observation"], "read")
        self.assertEqual(evidence["readbacks"][0]["http_status"], 200)

    def test_accepted_mutation_with_malformed_response_is_recorded_as_unreadable(self):
        opener = self.Opener([self.Response(200, b"not-json")])
        client = GitHubClient("test-token")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=opener):
            with self.assertRaises(json.JSONDecodeError):
                client.request("POST", "/repos/example-org/example-repo/issues", {"title": "test"})
        evidence = client.mutation_evidence[0]
        self.assertEqual(evidence["outcome"], "accepted_unreadable")
        self.assertTrue(evidence["accepted"])
        self.assertEqual(evidence["http_status"], 200)

    def test_validation_rejection_is_typed_and_not_accepted(self):
        import io
        import urllib.error
        error = urllib.error.HTTPError(
            "https://api.github.com/repos/example-org/example-repo",
            422, "Validation Failed", {"Content-Type": "application/json"}, io.BytesIO(b'{"message":"invalid"}')
        )
        client = GitHubClient("test-token")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=self.Opener([error])):
            with self.assertRaises(GitHubAPIError):
                client.request("POST", "/repos/example-org/example-repo/issues", {"title": "test"})
        evidence = client.mutation_evidence[0]
        self.assertEqual(evidence["outcome"], "rejected")
        self.assertFalse(evidence["accepted"])
        self.assertEqual(evidence["http_status"], 422)

    def test_transport_timeout_after_send_is_unconfirmed_and_not_retry_safe(self):
        import urllib.error
        client = GitHubClient("test-token")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=self.Opener([urllib.error.URLError("timed out")])):
            with self.assertRaises(RuntimeError):
                client.request("POST", "/repos/example-org/example-repo/issues", {"title": "test"})
        evidence = client.mutation_evidence[0]
        self.assertEqual(evidence["outcome"], "unconfirmed_transport_error")
        self.assertIsNone(evidence["accepted"])
        self.assertFalse(evidence["retry_safe"])

    def test_delete_readback_404_is_preserved_as_a_terminal_observation(self):
        import io
        import urllib.error
        deleted = self.Response(204, b"")
        missing = urllib.error.HTTPError(
            "https://api.github.com/repos/example-org/example-repo/git/ref/heads/old",
            404, "Not Found", {"Content-Type": "application/json"}, io.BytesIO(b'{"message":"Not Found"}')
        )
        client = GitHubClient("test-token")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=self.Opener([deleted, missing])):
            client.request("DELETE", "/repos/example-org/example-repo/git/refs/heads/old")
            with self.assertRaises(GitHubAPIError):
                client.request("GET", "/repos/example-org/example-repo/git/ref/heads/old")
        evidence = client.mutation_evidence[0]
        self.assertEqual(evidence["outcome"], "accepted")
        self.assertEqual(evidence["readbacks"][0]["observation"], "not_found")
        self.assertEqual(evidence["readbacks"][0]["http_status"], 404)


    def test_graphql_query_is_not_recorded_as_a_mutation(self):
        opener = self.Opener([self.Response(200, b'{"data":{"viewer":{"login":"example"}}}')])
        client = GitHubClient("test-token")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=opener):
            client.request("POST", "/graphql", {"query": "query { viewer { login } }", "variables": {}})
        self.assertEqual(client.mutation_evidence, [])
        self.assertFalse(client.mutation_succeeded)

    def test_graphql_mutation_errors_are_marked_unconfirmed(self):
        from gateway.api_executor import _graphql
        opener = self.Opener([self.Response(200, b'{"errors":[{"message":"mutation rejected"}]}')])
        client = GitHubClient("test-token")
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=opener):
            with self.assertRaises(GitHubAPIError):
                _graphql(client, "mutation { updateSomething }", {})
        evidence = client.mutation_evidence[0]
        self.assertEqual(evidence["outcome"], "unconfirmed_graphql_errors")
        self.assertIsNone(evidence["accepted"])
        self.assertEqual(evidence["error_code"], "GRAPHQL_ERRORS")
        self.assertEqual(evidence["error_count"], 1)

    def test_project_add_item_requires_exact_item_and_content_readback(self):
        from gateway.api_executor import execute
        responses = [
            {"data": {"node": {"repository": {"nameWithOwner": "example-org/example-repo"}}}},
            {"data": {"organization": {"projectV2": {"id": "P1"}}}},
            {"data": {"addProjectV2Item": {"item": {"id": "I1"}}}},
            {"data": {"node": {"id": "I1", "content": {"id": "C1"}}}},
        ]
        with patch("gateway.api_executor.GitHubClient", return_value=FakeClient()), patch(
            "gateway.api_executor._graphql", side_effect=responses
        ):
            result = execute(request("graphql.projects.add_item", {
                "organization": "example-org", "project_number": 3, "content_node_id": "C1",
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["item_id"], "I1")

    def test_project_update_field_requires_exact_value_readback(self):
        from gateway.api_executor import execute
        responses = [
            {"data": {"node": {"owner": {"login": "example-org"}}}},
            {"data": {"node": {"fields": {"nodes": [{"id": "F1", "name": "Status"}]}}}},
            {"data": {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": "I1"}}}},
            {"data": {"node": {"id": "I1", "fieldValueByName": {
                "__typename": "ProjectV2ItemFieldSingleSelectValue", "optionId": "O1",
            }}}},
        ]
        with patch("gateway.api_executor.GitHubClient", return_value=FakeClient()), patch(
            "gateway.api_executor._graphql", side_effect=responses
        ):
            result = execute(request("graphql.projects.update_field", {
                "organization": "example-org", "project_id": "P1", "item_id": "I1",
                "field_id": "F1", "value": {"singleSelectOptionId": "O1"},
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["field_name"], "Status")

    def test_project_remove_item_requires_absent_node_readback(self):
        from gateway.api_executor import execute
        responses = [
            {"data": {"node": {"owner": {"login": "example-org"}}}},
            {"data": {"deleteProjectV2Item": {"deletedItemId": "I1"}}},
            {"data": {"node": None}},
        ]
        with patch("gateway.api_executor.GitHubClient", return_value=FakeClient()), patch(
            "gateway.api_executor._graphql", side_effect=responses
        ):
            result = execute(request("graphql.projects.remove_item", {
                "organization": "example-org", "project_id": "P1", "item_id": "I1",
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["deleted"])
        self.assertTrue(result["data"]["verified"])



class ActionsExecutionPolicyExecutorTests(unittest.TestCase):
    class PolicyClient:
        def __init__(self, *, apply=True):
            self.policy = {
                "id": 44,
                "source_type": "Repository",
                "name": "Allow repository policy checks",
                "enforcement": "active",
                "conditions": {"workflow_path": {"include": [".github/workflows/policy.yml"], "exclude": []}},
                "rules": [
                    {"type": "restrict_action_events", "parameters": {"allowed_events": ["pull_request"]}},
                    {"type": "restrict_actions_actors", "parameters": {"allowed_actors": [{"id": 41898282, "type": "Bot"}]}},
                ],
            }
            self.apply = apply
            self.policies = [dict(self.policy)]
            self.calls = []
            self.verifications = []

        def get(self, path, **kwargs):
            self.calls.append(("GET", path, kwargs.get("api_version")))
            if path == "/repos/" + REPO:
                return {"id": 1, "full_name": REPO, "private": False}
            if path == "/repos/" + REPO + "/actions/policies/44":
                return dict(self.policy)
            raise AssertionError("unexpected GET " + path)

        def paginate(self, path, **kwargs):
            self.calls.append(("PAGINATE", path, kwargs.get("api_version")))
            return [dict(policy) for policy in self.policies]

        def request(self, method, path, payload=None, **kwargs):
            self.calls.append((method, path, payload))
            if self.apply:
                self.policy.update(payload or {})
            return dict(self.policy), {}

        def record_semantic_verification(self, *args):
            self.verifications.append(args)

    def policy_body(self):
        return {
            "name": "Allow repository policy checks",
            "enforcement": "active",
            "conditions": {"workflow_path": {"include": [".github/workflows/policy.yml"], "exclude": []}},
            "rules": [
                    {"type": "restrict_action_events", "parameters": {"allowed_events": ["pull_request"]}},
                    {"type": "restrict_actions_actors", "parameters": {"allowed_actors": [{"id": 41898282, "type": "Bot"}]}},
                ],
        }

    def test_policy_update_checks_exact_current_digest_and_reads_back(self):
        client = self.PolicyClient()
        current_digest = hashlib.sha256(json.dumps(client.policy, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "PUT", "path": "/actions/policies/44",
                "body": self.policy_body(), "expected_policy_sha256": current_digest,
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(len(result["data"]["policy_sha256"]), 64)
        self.assertEqual([call[0] for call in client.calls], ["GET", "GET", "PAGINATE", "PUT", "GET"])
        self.assertEqual(len(client.verifications), 1)

    def test_policy_update_preserves_legacy_all_scope_when_conditions_are_empty(self):
        class LegacyAllPolicyClient(self.PolicyClient):
            def __init__(self):
                super().__init__()
                self.policy["conditions"] = {"workflow_path": {"include": ["~ALL"], "exclude": []}}
                self.policies = [dict(self.policy)]

            def request(self, method, path, payload=None, **kwargs):
                self.calls.append((method, path, payload))
                if self.apply:
                    updates = dict(payload or {})
                    if updates.get("conditions") == {}:
                        updates.pop("conditions")
                    self.policy.update(updates)
                return dict(self.policy), {}

        client = LegacyAllPolicyClient()
        expected_scope = {"workflow_path": {"include": ["~ALL"], "exclude": []}}
        current_digest = hashlib.sha256(json.dumps(
            client.policy, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")).hexdigest()
        desired = self.policy_body()
        desired["conditions"] = {}
        desired["rules"][0]["parameters"]["allowed_events"].append("schedule")

        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "PUT", "path": "/actions/policies/44",
                "body": desired, "expected_policy_sha256": current_digest,
            }), "app-token")

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(result["data"]["readback"]["conditions"], expected_scope)
        put_call = next(call for call in client.calls if call[0] == "PUT")
        self.assertEqual(put_call[2]["conditions"], {})
        self.assertEqual([call[0] for call in client.calls], ["GET", "GET", "PAGINATE", "PUT", "GET"])

    def test_policy_update_fails_closed_when_empty_conditions_do_not_preserve_scope(self):
        client = self.PolicyClient()
        client.policy["conditions"] = {"workflow_path": {"include": ["~ALL"], "exclude": []}}
        client.policies = [dict(client.policy)]
        current_digest = hashlib.sha256(json.dumps(
            client.policy, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")).hexdigest()
        desired = self.policy_body()
        desired["conditions"] = {}

        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "did not preserve the requested repository-owned policy"):
                execute(request("rest.request", {
                    "method": "PUT", "path": "/actions/policies/44",
                    "body": desired, "expected_policy_sha256": current_digest,
                }), "app-token")

    def test_policy_update_rejects_explicit_scope_change(self):
        current = self.PolicyClient().policy
        desired = self.policy_body()
        desired["conditions"] = {"workflow_path": {
            "include": [".github/workflows/other.yml"], "exclude": [],
        }}
        with self.assertRaisesRegex(TaskError, "preserve the existing conditions"):
            _actions_policy_preserves_existing(current, desired)

    def test_policy_update_rejects_stale_digest_before_write(self):
        client = self.PolicyClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "changed since inspection"):
                execute(request("rest.request", {
                    "method": "PUT", "path": "/actions/policies/44",
                    "body": self.policy_body(), "expected_policy_sha256": "b" * 64,
                }), "app-token")
        self.assertEqual([call[0] for call in client.calls], ["GET", "GET"])

    def test_policy_create_reads_back_created_policy(self):
        client = self.PolicyClient()
        client.policies = []
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "POST", "path": "/actions/policies", "body": self.policy_body(),
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(len(result["data"]["policy_sha256"]), 64)
        self.assertEqual([call[0] for call in client.calls], ["GET", "PAGINATE", "POST", "GET"])


    def test_policy_update_allows_adding_events_without_removing_existing(self):
        current = self.PolicyClient().policy
        desired = self.policy_body()
        desired["rules"][0]["parameters"]["allowed_events"].append("push")
        _actions_policy_preserves_existing(current, desired)

    def test_policy_update_rejects_removing_existing_events(self):
        current = self.PolicyClient().policy
        desired = self.policy_body()
        desired["rules"][0]["parameters"]["allowed_events"].remove("pull_request")
        with self.assertRaisesRegex(TaskError, "cannot remove existing events"):
            _actions_policy_preserves_existing(current, desired)

    def test_policy_create_rejects_inherited_overlapping_policy(self):
        inherited = {
            "id": 99, "source_type": "Organization", "name": "Org-wide restriction",
            "conditions": {}, "rules": [],
        }
        with self.assertRaisesRegex(TaskError, "higher-level Actions policy"):
            _actions_policy_preflight([inherited], self.policy_body())

    def test_policy_create_rejects_overlapping_repository_policy(self):
        existing = {
            "id": 99, "source_type": "Repository", "name": "Existing repository policy",
            "conditions": {"workflow_path": {"include": [".github/workflows/*.yml"], "exclude": []}},
            "rules": [],
        }
        with self.assertRaisesRegex(TaskError, "existing repository Actions policy overlaps"):
            _actions_policy_preflight([existing], self.policy_body())

    def test_policy_create_rejects_duplicate_policy_name(self):
        existing = {
            "id": 99, "source_type": "Repository", "name": self.policy_body()["name"],
            "conditions": {"workflow_path": {"include": [".github/workflows/other.yml"], "exclude": []}},
            "rules": [],
        }
        with self.assertRaisesRegex(TaskError, "already exists"):
            _actions_policy_preflight([existing], self.policy_body())


    def test_policy_list_includes_inherited_policies_and_returns_all_pages(self):
        client = self.PolicyClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.request", {
                "method": "GET", "path": "/actions/policies",
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual([call[0] for call in client.calls], ["GET", "PAGINATE"])
        self.assertEqual(client.calls[1][1], "/repos/" + REPO + "/actions/policies?has_parents=true")
        self.assertEqual(client.calls[1][2], "2026-03-10")

    def test_policy_list_rejects_caller_query_overrides(self):
        client = self.PolicyClient()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "caller-controlled query"):
                execute(request("rest.request", {
                    "method": "GET", "path": "/actions/policies", "query": {"has_parents": False},
                }), "app-token")
        self.assertEqual([call[0] for call in client.calls], ["GET"])

    def test_policy_update_rejects_caller_query_parameters(self):
        client = self.PolicyClient()
        current_digest = hashlib.sha256(json.dumps(client.policy, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "caller-controlled query"):
                execute(request("rest.request", {
                    "method": "PUT", "path": "/actions/policies/44",
                    "body": self.policy_body(), "expected_policy_sha256": current_digest,
                    "query": {"per_page": 100},
                }), "app-token")
        self.assertEqual([call[0] for call in client.calls], ["GET"])

    def test_policy_update_allows_adding_actor_without_removing_existing(self):
        current = self.PolicyClient().policy
        current["rules"] = [{"type": "restrict_actions_actors", "parameters": {
            "allowed_actors": [{"id": 6056661, "type": "User"}],
        }}]
        desired = self.policy_body()
        desired["rules"] = [{"type": "restrict_actions_actors", "parameters": {
            "allowed_actors": [{"id": 6056661, "type": "User"}, {"id": 41898282, "type": "Bot"}],
        }}]
        _actions_policy_preserves_existing(current, desired)

    def test_policy_update_rejects_removing_existing_actor(self):
        current = self.PolicyClient().policy
        current["rules"] = [{"type": "restrict_actions_actors", "parameters": {
            "allowed_actors": [{"id": 6056661, "type": "User"}, {"id": 41898282, "type": "Bot"}],
        }}]
        desired = self.policy_body()
        desired["rules"] = [{"type": "restrict_actions_actors", "parameters": {
            "allowed_actors": [{"id": 6056661, "type": "User"}],
        }}]
        with self.assertRaisesRegex(TaskError, "cannot remove existing actors"):
            _actions_policy_preserves_existing(current, desired)


    def test_policy_update_rejects_malformed_existing_rules(self):
        current = self.PolicyClient().policy
        current["rules"] = [{"type": {"unexpected": "object"}, "parameters": {}}]
        with self.assertRaisesRegex(TaskError, "well-formed unique rule types"):
            _actions_policy_preserves_existing(current, self.policy_body())

    def test_policy_overlap_preflight_fails_closed_on_malformed_existing_scope(self):
        malformed = {
            "id": 101, "source_type": "Repository", "name": "Malformed policy",
            "conditions": {"workflow_path": {"include": [None], "exclude": []}},
            "rules": [],
        }
        with self.assertRaisesRegex(TaskError, "overlaps"):
            _actions_policy_preflight([malformed], self.policy_body())


class RepositoryMergeSettingsExecutionTests(unittest.TestCase):
    class Client:
        def __init__(self, *, apply=True):
            self.metadata = {
                "full_name": REPO,
                "allow_merge_commit": True,
                "allow_rebase_merge": True,
                "allow_squash_merge": True,
                "delete_branch_on_merge": False,
            }
            self.apply = apply
            self.writes = []
            self.get_calls = []

        def get(self, path):
            self.get_calls.append(path)
            if path != "/repos/" + REPO:
                raise AssertionError("unexpected GET " + path)
            return dict(self.metadata)

        def request(self, method, path, payload=None, **kwargs):
            self.writes.append((method, path, payload))
            if method == "PATCH" and path == "/repos/" + REPO:
                if self.apply:
                    self.metadata.update(payload or {})
                return dict(self.metadata), {}
            raise AssertionError("unexpected request " + method + " " + path)

    def test_merge_settings_update_patches_only_requested_fields_and_verifies(self):
        client = self.Client()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.merge_settings.update", {
                "allow_merge_commit": False,
                "delete_branch_on_merge": True,
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"], {
            "previous_values": {"allow_merge_commit": True, "delete_branch_on_merge": False},
            "requested_values": {"allow_merge_commit": False, "delete_branch_on_merge": True},
            "changed_fields": ["allow_merge_commit", "delete_branch_on_merge"],
            "verified": True,
        })
        self.assertEqual(client.writes, [("PATCH", "/repos/" + REPO, {
            "allow_merge_commit": False, "delete_branch_on_merge": True,
        })])

    def test_merge_settings_update_preserves_omitted_values_and_is_idempotent(self):
        client = self.Client()
        client.metadata["allow_merge_commit"] = False
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.repository.merge_settings.update", {
                "allow_merge_commit": False,
            }), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["changed_fields"], [])
        self.assertEqual(client.writes, [])
        self.assertTrue(client.metadata["allow_rebase_merge"])
        self.assertTrue(client.metadata["allow_squash_merge"])

    def test_merge_settings_update_fails_closed_when_readback_does_not_match(self):
        client = self.Client(apply=False)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "did not match the requested values"):
                execute(request("rest.repository.merge_settings.update", {
                    "allow_merge_commit": False,
                }), "app-token")
        self.assertEqual(len(client.writes), 1)
        self.assertEqual(client.writes[0][0], "PATCH")



class RateLimitSnapshotExecutorTests(unittest.TestCase):
    class Client:
        def __init__(self, *, include_search=True, malformed_search=False):
            self.get_calls = []
            self.request_calls = []
            self.snapshot = {
                "resources": {
                    "core": {"limit": 5000, "remaining": 4990, "reset": 1900000000, "used": 10},
                    "search": {"limit": 30, "remaining": 29, "reset": 1900000000, "used": 1},
                    "graphql": {"limit": 5000, "remaining": 4980, "reset": 1900000000, "used": 20},
                    "code_scanning_upload": {"limit": 5000, "remaining": 4999, "reset": 1900000000, "used": 1},
                    "unregistered_resource": {"limit": 1, "remaining": 1, "reset": 1900000000, "secret": "never return"},
                },
                "rate": {"limit": 5000, "remaining": 4990, "reset": 1900000000, "used": 10},
                "token": "never return",
            }
            if not include_search:
                self.snapshot["resources"].pop("search")
            if malformed_search:
                self.snapshot["resources"]["search"]["remaining"] = "29"

        def get(self, path):
            self.get_calls.append(path)
            if path == "/repos/" + REPO:
                return {
                    "id": 123456,
                    "full_name": REPO,
                    "default_branch": "main",
                    "private": False,
                    "archived": False,
                    "disabled": False,
                }
            if path == "/rate_limit":
                return self.snapshot
            raise AssertionError("unexpected GET " + path)

        def request(self, method, path, payload=None, **kwargs):
            self.request_calls.append((method, path, payload, kwargs))
            raise AssertionError("rate-limit snapshot must be read-only")

    def test_rate_limit_snapshot_returns_only_sanitized_resource_buckets(self):
        client = self.Client()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(request("rest.rate_limit.get", {}), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["snapshot_source"], "GET /rate_limit")
        self.assertEqual(result["data"]["required_resources_present"], ["core", "search", "graphql"])
        self.assertEqual(result["data"]["resources"]["search"], {
            "limit": 30, "remaining": 29, "reset": 1900000000, "used": 1,
        })
        self.assertIn("code_scanning_upload", result["data"]["resources"])
        self.assertNotIn("unregistered_resource", result["data"]["resources"])
        self.assertNotIn("token", result["data"])
        self.assertEqual(client.get_calls, ["/repos/" + REPO, "/rate_limit"])
        self.assertEqual(client.request_calls, [])

    def test_rate_limit_snapshot_fails_closed_when_required_bucket_is_missing(self):
        client = self.Client(include_search=False)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "missing required resource buckets: search"):
                execute(request("rest.rate_limit.get", {}), "app-token")
        self.assertEqual(client.request_calls, [])

    def test_rate_limit_snapshot_fails_closed_on_malformed_bucket(self):
        client = self.Client(malformed_search=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            with self.assertRaisesRegex(TaskError, "invalid remaining value"):
                execute(request("rest.rate_limit.get", {}), "app-token")
        self.assertEqual(client.request_calls, [])


class PullRequestAutoMergeEnableExecutionTests(unittest.TestCase):
    def _request(self, **overrides):
        params = {
            "pull_number": 7,
            "expected_head_sha": SHA,
            "merge_method": "squash",
        }
        params.update(overrides)
        return request("rest.pull_requests.auto_merge.enable", params, request_id="gateway-20261227-gh029")

    class Client:
        def __init__(self, *, pr_overrides=None, before_auto_merge=None, after_auto_merge=None, settings_error=False, mutation_error=False):
            self.metadata = {
                "id": 123,
                "node_id": "REPO_node_123",
                "full_name": REPO,
                "allow_auto_merge": True,
                "allow_squash_merge": True,
                "allow_merge_commit": True,
                "allow_rebase_merge": True,
            }
            self.pull = {
                "number": 7,
                "node_id": "PR_node_7",
                "state": "open",
                "merged": False,
                "draft": False,
                "mergeable": True,
                "mergeable_state": "blocked",
                "auto_merge": None,
                "head": {"sha": SHA, "repo": {"full_name": REPO}},
                "base": {"repo": {"full_name": REPO}},
            }
            self.pull.update(pr_overrides or {})
            self.before_auto_merge = before_auto_merge
            self.after_auto_merge = after_auto_merge
            self.settings_error = settings_error
            self.mutation_error = mutation_error
            self.graphql_calls = []
            self.pr_read_count = 0
            self.get_calls = []

        def get(self, path):
            self.get_calls.append(path)
            if path == "/repos/" + REPO:
                return dict(self.metadata)
            if path == "/repos/" + REPO + "/pulls/7":
                return dict(self.pull)
            raise AssertionError("unexpected GET " + path)

        def request(self, method, path, payload=None, **kwargs):
            if method != "POST" or path != "/graphql":
                raise AssertionError("unexpected request " + method + " " + path)
            self.graphql_calls.append(payload)
            query = payload["query"]
            if "query GatewayRepositoryAutoMergeSettings" in query:
                if self.settings_error:
                    return ({"data": {"node": None}, "errors": [{"message": "forbidden"}]}, {})
                return ({
                    "data": {
                        "node": {
                            "id": "REPO_node_123",
                            "nameWithOwner": REPO,
                            "autoMergeAllowed": self.metadata.get("allow_auto_merge", True),
                            "mergeCommitAllowed": self.metadata.get("allow_merge_commit", True),
                            "squashMergeAllowed": self.metadata.get("allow_squash_merge", True),
                            "rebaseMergeAllowed": self.metadata.get("allow_rebase_merge", True),
                        },
                    },
                }, {})
            if "mutation GatewayEnablePullRequestAutoMerge" in query:
                if self.mutation_error:
                    return ({"data": None, "errors": [{"message": "forbidden", "path": ["enablePullRequestAutoMerge"]}]}, {})
                return ({
                    "data": {
                        "enablePullRequestAutoMerge": {
                            "pullRequest": {"id": "PR_node_7"},
                        },
                    },
                }, {})
            if "query GatewayPullRequestAutoMergeState" in query:
                self.pr_read_count += 1
                observed_auto_merge = self.before_auto_merge if self.pr_read_count == 1 else (
                    self.after_auto_merge or {"mergeMethod": "SQUASH"}
                )
                return ({
                    "data": {
                        "node": {
                            "id": "PR_node_7",
                            "state": "OPEN",
                            "isDraft": False,
                            "headRefOid": SHA,
                            "autoMergeRequest": observed_auto_merge,
                        },
                    },
                }, {})
            raise AssertionError("unexpected GraphQL operation")

    def test_enable_auto_merge_uses_expected_head_and_independent_readback(self):
        client = self.Client()
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertFalse(result["data"]["already_enabled"])
        self.assertEqual(len(client.graphql_calls), 4)
        mutation = client.graphql_calls[2]
        self.assertIn("enablePullRequestAutoMerge", mutation["query"])
        self.assertEqual(mutation["variables"], {
            "pullRequestId": "PR_node_7",
            "mergeMethod": "SQUASH",
            "expectedHeadOid": SHA,
            "clientMutationId": "gateway-20261227-gh029",
        })
        self.assertEqual(client.get_calls, [
            "/repos/" + REPO,
            "/repos/" + REPO + "/pulls/7",
        ])

    def test_enable_auto_merge_accepts_blocked_state_waiting_on_requirements(self):
        client = self.Client(pr_overrides={"mergeable_state": "blocked"})
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(len(client.graphql_calls), 4)

    def test_enable_auto_merge_rejects_clean_state_as_not_applicable(self):
        client = self.Client(pr_overrides={"mergeable_state": "clean"})
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "AUTO_MERGE_NOT_APPLICABLE")
        self.assertEqual(client.graphql_calls, [])

    def test_enable_auto_merge_is_idempotent_for_same_existing_method(self):
        client = self.Client(before_auto_merge={"mergeMethod": "SQUASH"})
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["data"]["already_enabled"])
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(len(client.graphql_calls), 2)

    def test_enable_auto_merge_rejects_conflicting_existing_method(self):
        client = self.Client(before_auto_merge={"mergeMethod": "REBASE"})
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "AUTO_MERGE_METHOD_CONFLICT")
        self.assertEqual(len(client.graphql_calls), 2)

    def test_enable_auto_merge_fails_closed_for_stale_head_and_non_clean_state(self):
        cases = [
            ({"head": {"sha": "b" * 40, "repo": {"full_name": REPO}}}, "STALE_HEAD"),
            ({"mergeable_state": "unstable"}, "PULL_REQUEST_NOT_MERGEABLE"),
            ({"mergeable_state": "behind"}, "PULL_REQUEST_NOT_MERGEABLE"),
            ({"mergeable_state": "dirty"}, "PULL_REQUEST_NOT_MERGEABLE"),
            ({"mergeable": None, "mergeable_state": "unknown"}, "PULL_REQUEST_NOT_MERGEABLE"),
            ({"draft": True}, "PULL_REQUEST_IS_DRAFT"),
            ({"head": {"sha": SHA, "repo": {"full_name": "other/repo"}}}, "WRONG_REPOSITORY"),
        ]
        for overrides, expected_code in cases:
            client = self.Client(pr_overrides=overrides)
            with self.subTest(expected_code=expected_code), patch("gateway.api_executor.GitHubClient", return_value=client):
                result = execute(self._request(), "app-token")
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["data"]["errors"][0]["code"], expected_code)
            self.assertEqual(client.graphql_calls, [])

    def test_enable_auto_merge_requires_repository_and_merge_method_settings(self):
        client = self.Client()
        client.metadata["allow_auto_merge"] = False
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["data"]["errors"][0]["code"], "REPOSITORY_AUTO_MERGE_DISABLED")
        self.assertEqual(client.get_calls, ["/repos/" + REPO, "/repos/" + REPO + "/pulls/7"])
        self.assertEqual(len(client.graphql_calls), 1)

        client = self.Client()
        client.metadata["allow_squash_merge"] = False
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["data"]["errors"][0]["code"], "MERGE_METHOD_DISABLED")
        self.assertEqual(len(client.graphql_calls), 1)

    def test_enable_auto_merge_fails_closed_on_graphql_settings_and_mutation_errors(self):
        client = self.Client(settings_error=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "REPOSITORY_SETTINGS_READ_INVALID")
        self.assertEqual(len(client.graphql_calls), 1)

        client = self.Client(mutation_error=True)
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "GRAPHQL_MUTATION_REJECTED")
        self.assertEqual(result["data"]["errors"][0]["details"]["graphql_errors"][0]["message"], "forbidden")
        self.assertTrue(result["data"]["verified_no_change"])
        self.assertEqual(result["data"]["readback"], {
            "repository": REPO,
            "pull_number": 7,
            "state": "open",
            "merged": False,
            "draft": False,
            "head_sha": SHA,
            "auto_merge": None,
        })
        self.assertEqual(client.get_calls, [
            "/repos/" + REPO,
            "/repos/" + REPO + "/pulls/7",
            "/repos/" + REPO + "/pulls/7",
        ])
        self.assertEqual(len(client.graphql_calls), 3)

    def test_enable_auto_merge_readback_mismatch_is_not_success(self):
        client = self.Client(after_auto_merge={"mergeMethod": "REBASE"})
        with patch("gateway.api_executor.GitHubClient", return_value=client):
            result = execute(self._request(), "app-token")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["errors"][0]["code"], "READBACK_MISMATCH")
