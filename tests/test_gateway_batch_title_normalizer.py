import unittest

from gateway.batch_request import build_batch_body
from scripts.normalize_gateway_batch_title import normalize_gateway_batch_title


def batch_body():
    return build_batch_body({
        "schema_version": 1,
        "batch_id": "gateway-batch-20261227-abcd1234",
        "created_at": "2026-12-27T06:00:00Z",
        "subrequests": [{
            "request": {
                "schema_version": 1,
                "request_id": "gateway-batch-20261227-abcd1234-001",
                "operation": "rest.repository.metadata.get",
                "target": {"repository": "mojtaba-arvin/public-repo"},
                "params": {},
            },
            "idempotency_key": "gateway-batch-20261227-abcd1234:001",
        }],
    })


class GatewayBatchTitleNormalizationTests(unittest.TestCase):
    def test_builds_canonical_batch_title(self):
        self.assertEqual(
            normalize_gateway_batch_title("human title", batch_body()),
            "[Gateway Batch] gateway-batch-20261227-abcd1234 — 1 read-only requests",
        )

    def test_preserves_exact_canonical_title(self):
        title = "[Gateway Batch] gateway-batch-20261227-abcd1234 — 1 read-only requests"
        self.assertIsNone(normalize_gateway_batch_title(title, batch_body()))

    def test_corrects_noncanonical_existing_batch_prefix(self):
        self.assertEqual(
            normalize_gateway_batch_title("[Gateway Batch] wrong", batch_body()),
            "[Gateway Batch] gateway-batch-20261227-abcd1234 — 1 read-only requests",
        )

    def test_invalid_or_non_batch_body_is_never_rewritten(self):
        self.assertIsNone(normalize_gateway_batch_title("human title", "ordinary issue"))
        with self.assertRaises(ValueError):
            normalize_gateway_batch_title("human title", "gateway-batch:v1\nnot-json")


if __name__ == "__main__":
    unittest.main()
