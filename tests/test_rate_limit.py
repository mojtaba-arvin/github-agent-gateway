from __future__ import annotations
import unittest
from gateway.rate_limit import is_rate_limit_response, retry_at_epoch, retry_at_iso, safe_rate_limit_headers

class RateLimitMetadataTests(unittest.TestCase):
    def test_primary_limit_uses_reset_header(self):
        headers = {"X-RateLimit-Limit":"5000","X-RateLimit-Remaining":"0","X-RateLimit-Used":"5000","X-RateLimit-Reset":"2000","X-RateLimit-Resource":"core"}
        self.assertTrue(is_rate_limit_response(403, headers, "API rate limit exceeded"))
        self.assertEqual(retry_at_epoch(headers, now_epoch=1000), 2000)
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
    def test_retry_time_is_rendered_as_utc(self):
        self.assertEqual(retry_at_iso({"Retry-After":"60"}, now_epoch=1000), "1970-01-01T00:17:40Z")

if __name__ == "__main__":
    unittest.main()
