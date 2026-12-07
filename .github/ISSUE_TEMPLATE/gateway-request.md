---
name: Gateway API request
about: Submit a registered GitHub API operation to the Gateway GitHub App
title: "[Gateway Request] "
labels: gateway:request
---

gateway-request:v1
{
  "schema_version": 1,
  "request_id": "gateway-YYYYMMDD-unique-suffix",
  "operation": "rest.labels.list",
  "target": {
    "repository": "owner/repository"
  },
  "params": {}
}
