from __future__ import annotations

import io
import json
import urllib.error
import unittest
from unittest.mock import patch

from gateway.api_executor import GitHubAPIError, GitHubClient


class FakeResponse:
    headers = {"Content-Type": "application/json"}

    def __init__(self, body=b'{"ok":true}'):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return self.body[:size]


class SequenceOpener:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def open(self, request, timeout):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def transient_http_error():
    return urllib.error.HTTPError(
        "https://api.github.com/repos/example/repo",
        503,
        "Service Unavailable",
        {"Retry-After": "0"},
        io.BytesIO(b'{"message":"temporary"}'),
    )


class RequestRetryPolicyTests(unittest.TestCase):
    def test_post_is_not_replayed_after_transient_http_error(self):
        opener = SequenceOpener([transient_http_error(), FakeResponse()])
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=opener), \
             patch("gateway.api_executor.time.sleep") as sleep:
            with self.assertRaises(GitHubAPIError):
                GitHubClient("token").request("POST", "/repos/example/repo/issues", {"title": "once"})
        self.assertEqual(opener.calls, 1)
        sleep.assert_not_called()

    def test_patch_is_not_replayed_after_transport_error(self):
        opener = SequenceOpener([urllib.error.URLError("connection reset"), FakeResponse()])
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=opener), \
             patch("gateway.api_executor.time.sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "transport failed"):
                GitHubClient("token").request("PATCH", "/repos/example/repo/issues/1", {"title": "once"})
        self.assertEqual(opener.calls, 1)
        sleep.assert_not_called()

    def test_get_retries_transient_http_error_then_succeeds(self):
        opener = SequenceOpener([transient_http_error(), FakeResponse()])
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=opener), \
             patch("gateway.api_executor.time.sleep") as sleep:
            payload, _ = GitHubClient("token").request("GET", "/repos/example/repo")
        self.assertEqual(payload, {"ok": True})
        self.assertEqual(opener.calls, 2)
        sleep.assert_called_once()

    def test_delete_retries_transient_transport_error(self):
        opener = SequenceOpener([urllib.error.URLError("temporary"), FakeResponse(b"")])
        with patch("gateway.api_executor.urllib.request.build_opener", return_value=opener), \
             patch("gateway.api_executor.time.sleep") as sleep:
            payload, _ = GitHubClient("token").request("DELETE", "/repos/example/repo/git/refs/heads/old")
        self.assertIsNone(payload)
        self.assertEqual(opener.calls, 2)
        sleep.assert_called_once()


if __name__ == "__main__":
    unittest.main()
