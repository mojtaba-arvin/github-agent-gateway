---
name: Gateway batch request
about: Submit a bounded batch of public read-only metadata requests
title: "[Gateway Batch] "
---

Use the repository's batch builder to generate the canonical title and body:

```bash
python3 scripts/build_gateway_batch.py \
  --batch-id gateway-batch-YYYYMMDD-abcdefgh \
  --input subrequests.json
```

Paste the complete generated title and body below. Do not hand-edit the manifest digest.

**Important constraints**
- V1 supports only `rest.repository.metadata.get` read-only subrequests.
- Every target must be a public repository and present in the verified Gateway App installation inventory.
- A batch contains 1–100 subrequests. Repeated targets are grouped into one worker and executed sequentially.
- Do not include private repository names, credentials, response bodies, or secrets.
- The `gateway-batch` label is reserved and is added only after Gateway admission checks pass.

**Generated Issue body**

```text
gateway-batch:v1
{
  "schema_version": 1,
  "batch_id": "gateway-batch-YYYYMMDD-abcdefgh",
  "created_at": "2026-12-27T00:00:00Z",
  "manifest_digest": "sha256:<64 lowercase hex characters>",
  "subrequests": []
}
```
