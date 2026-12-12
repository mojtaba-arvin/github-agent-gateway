import unittest

from scripts.normalize_gateway_request_title import normalize_gateway_request_title


def request_body():
    return """gateway-request:v1
{
  "schema_version": 1,
  "request_id": "gateway-title-normalize-20261212-01",
  "operation": "rest.branch_protection.get",
  "target": {"repository": "mojtaba-arvin/github-agent-gateway"},
  "params": {"branch": "main"}
}"""


class GatewayRequestTitleNormalizationTests(unittest.TestCase):
    def test_prefixes_valid_request_title(self):
        self.assertEqual(
            normalize_gateway_request_title("chore(branch): inspect main", request_body()),
            "[Gateway Request] chore(branch): inspect main",
        )

    def test_preserves_already_canonical_title(self):
        self.assertIsNone(
            normalize_gateway_request_title("[Gateway Request] rest.branch_protection.get", request_body())
        )

    def test_blank_title_uses_validated_operation_and_request_identity(self):
        self.assertEqual(
            normalize_gateway_request_title("", request_body()),
            "[Gateway Request] rest.branch_protection.get gateway-title-normalize-20261212-01",
        )

    def test_invalid_or_non_gateway_body_is_never_rewritten(self):
        self.assertIsNone(normalize_gateway_request_title("feat(api): ordinary issue", "ordinary issue"))
        self.assertIsNone(normalize_gateway_request_title("chore(branch): invalid", "gateway-request:v1 not-json"))


if __name__ == "__main__":
    unittest.main()
