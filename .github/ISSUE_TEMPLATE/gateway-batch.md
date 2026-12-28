---
name: Gateway batch request
about: Submit up to 100 public read-only repository metadata requests; generate the canonical manifest with scripts/build_gateway_batch.py.
title: "[Gateway Batch] "
---

This template is an intake guide. **Before submitting, replace this entire body with the output of the canonical batch builder.**

1. Prepare a JSON array containing 1–100 public repository full names, for example `["owner/repo-one", "owner/repo-two"]`.
2. From a checkout of `github-agent-gateway`, choose a new unique batch ID (the value below is only an example) and run:

   ```sh
   python scripts/build_gateway_batch.py \
     --batch-id gateway-batch-20261227-abcd1234 \
     --input public-repositories.json
   ```

3. Copy the generated `gateway-batch:v1` body into this Issue and submit.

For a controlled read-only capacity experiment only, add `--worker-count 5 --concurrency-profile parallel-experiment` to the builder command. This profile permits at most four concurrent batch Issues, disjoint target sets, and twenty aggregate workers. The default remains `serial`.
4. For a controlled read-only capacity experiment only, add `--worker-count 5 --concurrency-profile parallel-experiment`. This profile allows at most four concurrent batch Issues, disjoint target sets, and twenty aggregate workers. The default remains `serial`.

Admission verifies the exact manifest digest, trusted actor, unique batch identity, complete GitHub App installation inventory, and public visibility of every target. Only `rest.repository.metadata.get` is permitted. Private repositories and all target mutations are rejected. Repeated repositories are processed sequentially within their target group.
