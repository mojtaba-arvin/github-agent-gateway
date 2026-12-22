from __future__ import annotations

from datetime import datetime, timezone
from email.message import Message
import json
import unittest
from urllib.error import HTTPError

from scripts.fetch_gateway_source_issue import (
    SourceIssueReadError,
    bounded_retry_at,
    fetch_source_issue,
)


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.payload


def http_error(status: int, retry_after: str | None = None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return HTTPError("https://api.github.com/test", status, "upstream", headers, None)


class SourceIssueRetryTests(unittest.TestCase):
    def test_503_recovers_after_one_bounded_retry(self):
        calls = []
        sleeps = []

        def opener(_request, timeout):
            calls.append(timeout)
            if len(calls) == 1:
                raise http_error(503)
            return FakeResponse({"number": 7, "state": "open"})

        issue = fetch_source_issue(
            "https://api.github.com/repos/example/repo/issues/7", "token",
            opener=opener, sleep=sleeps.append,
        )
        self.assertEqual(issue["number"], 7)
        self.assertEqual(calls, [15, 15])
        self.assertEqual(sleeps, [1])

    def test_502_503_and_504_are_retried_only_with_bounded_attempts(self):
        for status in (502, 503, 504):
            calls = []
            sleeps = []

            def opener(_request, timeout, *, status=status):
                calls.append(timeout)
                raise http_error(status, "120")

            with self.subTest(status=status):
                with self.assertRaises(SourceIssueReadError) as caught:
                    fetch_source_issue("https://api.github.com/test", "token",
                                       opener=opener, sleep=sleeps.append)
                error = caught.exception
                self.assertEqual(error.category, "UPSTREAM_ERROR")
                self.assertEqual(error.code, "UPSTREAM_ERROR")
                self.assertEqual(error.status, status)
                self.assertTrue(error.retryable)
                self.assertEqual(len(calls), 3)
                self.assertEqual(sleeps, [1, 2])

    def test_4xx_is_permanent_and_never_retried(self):
        for status in (401, 403, 404):
            calls = []
            def opener(_request, timeout, *, status=status):
                calls.append(timeout)
                raise http_error(status)
            with self.subTest(status=status):
                with self.assertRaises(SourceIssueReadError) as caught:
                    fetch_source_issue("https://api.github.com/test", "token",
                                       opener=opener, sleep=lambda _delay: self.fail("must not retry"))
                self.assertEqual(caught.exception.status, status)
                self.assertFalse(caught.exception.retryable)
                self.assertEqual(len(calls), 1)

    def test_500_is_not_in_the_explicit_transient_retry_allowlist(self):
        with self.assertRaises(SourceIssueReadError) as caught:
            fetch_source_issue("https://api.github.com/test", "token",
                               opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(http_error(500)))
        self.assertEqual(caught.exception.status, 500)
        self.assertFalse(caught.exception.retryable)

    def test_retry_after_is_bounded_to_one_through_fifteen_minutes(self):
        now = datetime(2026, 12, 22, 20, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(bounded_retry_at({"Retry-After": "1"}, now), "2026-12-22T20:01:00Z")
        self.assertEqual(bounded_retry_at({"Retry-After": "99999"}, now), "2026-12-22T20:15:00Z")
        self.assertEqual(bounded_retry_at({}, now), "2026-12-22T20:05:00Z")


if __name__ == "__main__":
    unittest.main()
