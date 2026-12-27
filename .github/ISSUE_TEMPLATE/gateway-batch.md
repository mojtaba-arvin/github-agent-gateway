---
name: Gateway batch request
about: Submit a bounded batch of public read-only metadata requests; generate the body with scripts/build_gateway_batch.py
title: "[Gateway Batch] "
---

gateway-batch:v1
{
  "schema_version": 1,
  "batch_id": "gateway-batch-20261227-abcd1234",
  "created_at": "2026-12-27T00:00:00Z",
  "manifest_digest": "sha256:0000000000000000000000000000000000000000000000000000000000000000",
  "subrequests": [
    {
      "request": {
        "schema_version": 1,
        "request_id": "gateway-batch-20261227-abcd1234-001",
        "operation": "rest.repository.metadata.get",
        "target": {
          "repository": "owner/public-repository"
        },
        "params": {}
      },
      "idempotency_key": "gateway-batch-20261227-abcd1234:001"
    }
  ]
}
