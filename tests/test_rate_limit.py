from __future__ import annotations
import unittest
import io
import urllib.error
from unittest.mock import patch
from gateway.api_executor import GitHubAPIError, GitHubClient
from gateway.rate_limit import is_rate_limit_response, is_secondary_rate_limit_response, retry_at_epoch, retry_at_iso, safe_rate_limit_headers, safe_github_diagnostic_headers

class RateLimitMetadataTests(unittest.TestCase):
    def test_primary_limit_uses_reset_header(self):
        headers = {"X-RateLimit-Limit":"5000","X-RateLimit-Remaining":"0","X-RateLimit-Used":"5000","X-RateLimit-Reset":"2000","X-RateLimit-Resource":"core"}
        self.assertTrue(is_rate_limit_response(403, headers, "API rate limit exceeded"))
        self.assertEqual(retry_at_epoch(headers, now_epoch=1000), 2000)
    def test_secondary_classifier_separates_primary_and_abuse_limits(self):
        self.assertTrue(is_secondary_rate_limit_response(403, {}, "secondary rate limit"))
        self.assertTrue(is_secondary_rate_limit_response(403, {}, "abuse detection"))
        self.assertTrue(is_secondary_rate_limit_response(429, {}, "Too Many Requests"))
        self.assertFalse(is_secondary_rate_limit_response(403, {"X-RateLimit-Remaining": "0"}, "API rate limit exceeded"))
        self.assertFalse(is_secondary_rate_limit_response(403, {}, "Resource not accessible"))

    def test_secondary_limit_uses_retry_after(self):
        headers = {"Retry-After":"75","X-RateLimit-Remaining":"10"}
        self.assertTrue(is_rate_limit_response(403, headers, "secondary rate limit"))
        self.assertEqual(retry_at_epoch(headers, now_epoch=1000), 1075)
    def test_ordinary_permission_403_is_not_rate_limited(self):
        self.assertFalse(is_rate_limit_response(403, {"X-RateLimit-Remaining":"4999"}, "Resource not accessible"))
    def test_429_is_rate_limited_without_headers(self):
        self.assertTrue(is_rate_limit_response(429, {}, "Too Many Requests"))
    def test_missing_secondary_headers_uses_bounded_exponential_backoff(self):
        self.assertEqual(retry_at_epoch({}, now_epoch=1000, attempt=1), 1060)
        self.assertEqual(retry_at_epoch({}, now_epoch=1000, attempt=3), 1240)
        self.assertEqual(retry_at_epoch({}, now_epoch=1000, attempt=99), 4600)
    def test_header_output_is_allowlisted_and_sanitized(self):
        values = safe_rate_limit_headers({"X-RateLimit-Limit":"5000","X-RateLimit-Remaining":"0","X-RateLimit-Reset":"2000","X-RateLimit-Resource":"core","Retry-After":"60","Authorization":"Bearer do-not-leak","X-GitHub-Request-Id":"not-allowed","X-RateLimit-Used":"NaN"})
        self.assertEqual(values, {"x-ratelimit-limit":"5000","x-ratelimit-remaining":"0","x-ratelimit-reset":"2000","x-ratelimit-resource":"core","retry-after":"60"})
    def test_permission_diagnostics_allow_only_bounded_provider_hints(self):
        values = safe_github_diagnostic_headers({
            "X-Accepted-GitHub-Permissions": "contents=read, issues=write",
            "X-GitHub-Request-Id": "A1B2C3D4-E5F6",
            "Authorization": "Bearer never-emit",
            "X-Private-Header": "private",
        })
        self.assertEqual(values["x-accepted-github-permissions"], "contents=read, issues=write")
        self.assertEqual(values["x-github-request-id"], "A1B2C3D4-E5F6")
        self.assertNotIn("authorization", values)
        self.assertNotIn("x-private-header", values)

    def test_permission_diagnostics_reject_malformed_or_oversized_hints(self):
        values = safe_github_diagnostic_headers({
            "X-Accepted-GitHub-Permissions": "contents=read\\nAuthorization=write",
            "X-GitHub-Request-Id": "x" * 65,
        })
        self.assertNotIn("x-accepted-github-permissions", values)
        self.assertNotIn("x-github-request-id", values)

    def test_retry_time_is_rendered_as_utc(self):
        self.assertEqual(retry_at_iso({"Retry-After":"60"}, now_epoch=1000), "1970-01-01T00:17:40Z")

    def test_rate_limit_is_retry_safe_only_before_a_successful_write(self):
        class Response:
            headers={}
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,limit): return b"{}"
        class Opener:
            def __init__(self): self.calls=0
            def open(self,request,timeout):
                self.calls+=1
                if self.calls==1: return Response()
                raise urllib.error.HTTPError(request.full_url,403,"Forbidden",
                    {"X-RateLimit-Remaining":"0"},io.BytesIO(b"API rate limit exceeded"))
        client=GitHubClient("test-token")
        opener=Opener()
        with patch("urllib.request.build_opener",return_value=opener):
            client.request("POST","/repos/example/repo/issues",payload={"title":"test"})
            with self.assertRaises(GitHubAPIError) as caught:
                client.request("GET","/repos/example/repo/issues")
        self.assertTrue(caught.exception.rate_limited)
        self.assertFalse(caught.exception.retry_safe)

        safe_client=GitHubClient("test-token")
        safe_opener=Opener()
        safe_opener.calls=1
        with patch("urllib.request.build_opener",return_value=safe_opener):
            with self.assertRaises(GitHubAPIError) as safe_caught:
                safe_client.request("GET","/repos/example/repo/issues")
        self.assertTrue(safe_caught.exception.retry_safe)

if __name__ == "__main__":
    unittest.main()
