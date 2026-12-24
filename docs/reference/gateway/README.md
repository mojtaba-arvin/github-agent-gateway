# Gateway capability contracts

This directory contains provider-neutral contracts for capabilities owned by the Gateway execution layer.

- [GitHub App capabilities](github-app-capabilities.json)
- [Bootstrap branch-name enforcement during initialization](bootstrap-branch-enforcement.md)
- [GitHub API endpoint inventory](github-api-endpoint-catalog.json) — 41 REST endpoint records, required App permissions, official documentation links, acceptance status, and intentionally excluded API families.
- Validate the endpoint inventory against the current official GitHub REST OpenAPI description with `python scripts/check_capability_openapi.py`. The `Capability catalog drift` workflow runs weekly and can also be started manually; it reports drift without modifying the catalog or opening automatic PRs.

Chatbot-specific connector inventories and routing instructions belong under `docs/integrations/<provider>/`.
