from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from gateway.api_contract import BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT, BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, BOOTSTRAP_SOURCE_REPOSITORY, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT
from gateway.bootstrap_self_adoption import execute, _safe_exception_detail
from gateway.task import TaskError

CANDIDATE = "f" * 40
TOKEN = "ghs_self_adoption_test_token"


class BootstrapSelfAdoptionExecutorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "bootstrap-source"
        (self.root / "scripts" / "github-repository-bootstrap").mkdir(parents=True)
        for name in ("template_update.py", "github_api_client.py", "self_adoption.py"):
            (self.root / "scripts" / "github-repository-bootstrap" / name).write_text("# test stub\n", encoding="utf-8")
        self.clients = []
        self.git_calls = []
        self.update_calls = []
        self.template_update = types.ModuleType("template_update")
        self.create_status = "PR_CREATED"

        def create_update_pr(*args, **kwargs):
            self.update_calls.append((args, kwargs))
            return {"status": "READY" if kwargs.get("self_adoption_preview") else self.create_status, "plan_digest": "a" * 64}

        self.template_update.create_update_pr = create_update_pr
        self.client_module = types.ModuleType("github_api_client")

        @contextmanager
        def use_github_api_client(client):
            self.clients.append(client)
            yield client

        self.client_module.use_github_api_client = use_github_api_client
        self.modules = patch.dict(sys.modules, {"template_update": self.template_update, "github_api_client": self.client_module})
        self.modules.start()
        self.env = patch.dict(os.environ, {
            "GH_APP_TOKEN": TOKEN,
            "GH_TOKEN": TOKEN,
            "BOOTSTRAP_SOURCE_ROOT": str(self.root),
        })
        self.env.start()
        self.addCleanup(self.modules.stop)
        self.addCleanup(self.env.stop)
        self.addCleanup(self.temp.cleanup)

    def request(self, operation="preview"):
        params = {
            "contract_version": 1,
            "operation": operation,
            "source_commit": BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT,
            "candidate_commit": CANDIDATE,
        }
        if operation == "apply":
            params.update({
                "destination_base_sha": CANDIDATE,
                "plan_digest": "a" * 64,
                "idempotency_key": "self-adoption-test-0001",
            })
        return SimpleNamespace(
            repository=BOOTSTRAP_SOURCE_REPOSITORY,
            params=params,
            operation="bootstrap.self_adoption",
        )

    def fake_git(self, root, *args, check=True):
        self.git_calls.append(args)
        if args[:2] == ("rev-parse", "HEAD"):
            output = BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT
        elif args[:2] == ("remote", "get-url"):
            output = f"https://github.com/{BOOTSTRAP_SOURCE_REPOSITORY}.git"
        elif args[:2] == ("merge-base", "--is-ancestor"):
            output = ""
        elif args[:2] == ("worktree", "add"):
            Path(args[-2]).mkdir(parents=True, exist_ok=True)
            output = ""
        else:
            output = ""
        return subprocess.CompletedProcess(["git"], 0, stdout=output, stderr="")

    def test_engine_checkout_pin_is_separate_from_prior_release_source(self):
        self.assertEqual(BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT, "222f4cfe13f1a578d95fa112c4ba5ab5efca501a")
        self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, "9e297a267ea102606bc31cdea201d23c57e8c0a8")
        self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)
        self.assertNotEqual(BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT, BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT)

    def test_preview_injects_app_client_and_never_requests_apply(self):
        with patch("gateway.bootstrap_self_adoption._git", side_effect=self.fake_git):
            result = execute(
                self.request("preview"),
                target_app_token=TOKEN,
                target_app_id=123,
                target_installation_id=456,
                target_repository_id=789,
            )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(self.clients[0].target_repository, BOOTSTRAP_SOURCE_REPOSITORY)
        self.assertNotIn(TOKEN, repr(self.clients[0]))
        args, kwargs = self.update_calls[0]
        self.assertEqual(args[0], BOOTSTRAP_SOURCE_REPOSITORY)
        self.assertTrue(kwargs["self_adoption_preview"])
        self.assertIsNone(kwargs["expected_plan_digest"])
        self.assertIsNone(kwargs["commit_identity"])

    def test_apply_passes_exact_preview_digest_base_and_trusted_identity(self):
        identity = {"name": "Mojtaba Arvin", "email": "m.arvin@example.com", "login": "mojtaba-arvin"}
        with patch("gateway.bootstrap_self_adoption._actor_commit_identity", return_value=identity), patch("gateway.bootstrap_self_adoption._git", side_effect=self.fake_git):
            result = execute(self.request("apply"), target_app_token=TOKEN)
        self.assertEqual(result["status"], "ok")
        args, kwargs = self.update_calls[0]
        self.assertFalse(kwargs["self_adoption_preview"])
        self.assertEqual(kwargs["expected_plan_digest"], "a" * 64)
        self.assertEqual(kwargs["expected_destination_base_sha"], CANDIDATE)
        self.assertEqual(kwargs["commit_identity"], identity)

    def test_apply_accepts_published_pull_request_created_status(self):
        self.create_status = "PULL_REQUEST_CREATED"
        identity = {"name": "Mojtaba Arvin", "email": "m.arvin@example.com", "login": "mojtaba-arvin"}
        with patch("gateway.bootstrap_self_adoption._actor_commit_identity", return_value=identity), patch("gateway.bootstrap_self_adoption._git", side_effect=self.fake_git):
            result = execute(self.request("apply"), target_app_token=TOKEN)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["result"]["status"], "PULL_REQUEST_CREATED")

    def test_apply_accepts_existing_pull_request_status(self):
        self.create_status = "EXISTING_PR"
        identity = {"name": "Mojtaba Arvin", "email": "m.arvin@example.com", "login": "mojtaba-arvin"}
        with patch("gateway.bootstrap_self_adoption._actor_commit_identity", return_value=identity), patch("gateway.bootstrap_self_adoption._git", side_effect=self.fake_git):
            result = execute(self.request("apply"), target_app_token=TOKEN)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["result"]["status"], "EXISTING_PR")

    def test_apply_preserves_error_for_non_success_status(self):
        self.create_status = "BLOCKED"
        identity = {"name": "Mojtaba Arvin", "email": "m.arvin@example.com", "login": "mojtaba-arvin"}
        with patch("gateway.bootstrap_self_adoption._actor_commit_identity", return_value=identity), patch("gateway.bootstrap_self_adoption._git", side_effect=self.fake_git):
            result = execute(self.request("apply"), target_app_token=TOKEN)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["data"]["result"]["status"], "BLOCKED")

    def test_apply_fails_closed_without_trusted_actor_identity(self):
        with patch("gateway.bootstrap_self_adoption._actor_commit_identity", return_value=None), patch("gateway.bootstrap_self_adoption._git", side_effect=self.fake_git):
            with self.assertRaisesRegex(TaskError, "trusted actor commit identity"):
                execute(self.request("apply"), target_app_token=TOKEN)
        self.assertEqual(self.clients, [])
        self.assertEqual(self.update_calls, [])

    def test_candidate_not_descended_from_release_fails_before_client_injection(self):
        def not_ancestor(root, *args, check=True):
            if args[:2] == ("rev-parse", "HEAD"):
                return subprocess.CompletedProcess(["git"], 0, stdout=BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT, stderr="")
            if args[:2] == ("remote", "get-url"):
                return subprocess.CompletedProcess(["git"], 0, stdout=f"https://github.com/{BOOTSTRAP_SOURCE_REPOSITORY}.git", stderr="")
            if args[:2] == ("merge-base", "--is-ancestor"):
                return subprocess.CompletedProcess(["git"], 1, stdout="", stderr="")
            return subprocess.CompletedProcess(["git"], 0, stdout="", stderr="")

        with patch("gateway.bootstrap_self_adoption._git", side_effect=not_ancestor):
            with self.assertRaisesRegex(TaskError, "not a descendant"):
                execute(self.request("preview"), target_app_token=TOKEN)
        self.assertEqual(self.clients, [])

    def test_self_adoption_failure_reports_bounded_redacted_exception_detail(self):
        def fail(*_args, **_kwargs):
            raise ValueError(f"GitHub API returned HTTP 404; Bearer {TOKEN}; https://api.github.com/private/path")
        self.template_update.create_update_pr = fail
        with patch("gateway.bootstrap_self_adoption._git", side_effect=self.fake_git):
            with self.assertRaises(TaskError) as raised:
                execute(self.request("preview"), target_app_token=TOKEN)
        self.assertIn("ValueError: GitHub API returned HTTP 404; Bearer [redacted] [url]", str(raised.exception))
        self.assertNotIn(TOKEN, str(raised.exception))
        self.assertNotIn("api.github.com", str(raised.exception))

    def test_safe_exception_detail_redacts_credential_shapes(self):
        detail = _safe_exception_detail(RuntimeError(f"Bearer {TOKEN} github_pat_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345 https://example.invalid/path"))
        self.assertIn("RuntimeError:", detail)
        self.assertNotIn(TOKEN, detail)
        self.assertNotIn("github_pat_", detail)
        self.assertNotIn("example.invalid", detail)
        self.assertLessEqual(len(detail), 180)

    def test_wrong_repository_is_rejected(self):
        request = self.request("preview")
        request.repository = "example/private-repository"
        with self.assertRaisesRegex(TaskError, "canonical Bootstrap repository"):
            execute(request, target_app_token=TOKEN)


if __name__ == "__main__":
    unittest.main()
