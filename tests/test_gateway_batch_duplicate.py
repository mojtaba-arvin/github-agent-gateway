from __future__ import annotations

import json
import unittest

from gateway.batch_duplicate import BatchDuplicateCheckError, assert_unique_batch_id
from gateway.batch_request import build_batch_body


BATCH_ID = "gateway-batch-20261227-abcd1234"


def batch_body(batch_id=BATCH_ID):
    return build_batch_body({
        "schema_version": 1,
        "batch_id": batch_id,
        "created_at": "2026-12-27T06:00:00Z",
        "subrequests": [{
            "request": {
                "schema_version": 1,
                "request_id": batch_id + "-001",
                "operation": "rest.repository.metadata.get",
                "target": {"repository": "owner/public-repo"},
                "params": {},
            },
            "idempotency_key": batch_id + ":001",
        }],
    })


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.payload[:limit]


def response(nodes):
    return Response({
        "data": {
            "search": {"issueCount": len(nodes), "nodes": nodes},
            "rateLimit": {"cost": 1, "remaining": 4999},
        }
    })


class BatchDuplicateTests(unittest.TestCase):
    def call(self, nodes, current=17708, opener=None):
        return assert_unique_batch_id(
            "token", "owner/gateway", BATCH_ID, current,
            opener=opener or (lambda request, timeout: response(nodes)),
        )

    def test_no_existing_match_is_unique(self):
        self.call([{"number": 17707, "body": "ordinary issue"}])

    def test_current_issue_is_excluded(self):
        self.call([{"number": 17708, "body": batch_body()}])

    def test_same_batch_id_on_another_issue_is_rejected(self):
        with self.assertRaisesRegex(BatchDuplicateCheckError, "already bound"):
            self.call([{"number": 17709, "body": batch_body()}])

    def test_malformed_existing_batch_candidate_fails_closed(self):
        with self.assertRaisesRegex(BatchDuplicateCheckError, "cannot be reconciled"):
            self.call([{"number": 17709, "body": "gateway-batch:v1\nnot-json"}])

    def test_incomplete_search_window_fails_closed(self):
        payload = {
            "data": {
                "search": {"issueCount": 2, "nodes": [{"number": 17707, "body": "ordinary"}]},
            }
        }
        with self.assertRaisesRegex(BatchDuplicateCheckError, "incomplete"):
            self.call([], opener=lambda request, timeout: Response(payload))

    def test_graphql_errors_fail_closed(self):
        payload = {"errors": [{"message": "rate limited"}], "data": None}
        with self.assertRaisesRegex(BatchDuplicateCheckError, "unavailable"):
            self.call([], opener=lambda request, timeout: Response(payload))


if __name__ == "__main__":
    unittest.main()
