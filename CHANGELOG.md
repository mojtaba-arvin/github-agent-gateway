# Changelog

All notable user-facing changes to GitHub Agent Gateway are documented here. Entries describe product impact and compatibility, not merely commit history.

The format follows the categories in the [Gateway product release policy](docs/product/release-policy.md).

## [0.1.0-rc.1] - 2026-12-12

### Added
- Provide a GitHub App-backed Issue Inbox for versioned, schema-validated requests, authenticated actor checks, exact target identity/visibility checks, and auditable terminal results.
- Add a durable queue with bounded admission, FIFO ordering, per-target serialization, rate-limit-aware retries, exact request digests, idempotency checks, and manual review for ambiguous writes.
- Expose registered GitHub capabilities for workflow dispatch and run diagnostics, bounded REST and repository-scoped GraphQL operations, repository metadata, labels and milestones, governance inspection and approved mutation, refs and tags, Releases, deployments, Environments, and public personal-owner installation inventory.
- Add sanitized API-usage and queue-capacity evidence, including separate measurement of Gateway control-plane traffic and GitHub App installation-token operations.

### Changed
- Keep the Gateway GitHub-only: it does not provide a shell, general-purpose execution runtime, unrestricted REST proxy, or arbitrary GraphQL tunnel.
- Use short-lived, minimum-permission GitHub App installation tokens for target operations; keep App credentials in protected Gateway Actions rather than consumer repositories. The installation-wide metadata-read token is a narrowly scoped exception for GH-023 public personal-owner inventory.
- Preserve consumer-owned branch protection, rulesets, required checks, and approval policies; Gateway operations fail closed when identity, permissions, pagination, or read-back evidence is incomplete.
- Treat branch deletion as non-atomic because GitHub does not expose compare-and-delete; require exact-SHA and lifecycle preflight, then verify the ref is absent.

### Security
- Separate Gateway control-plane credentials from target execution credentials, redact credentials and private-target metadata from public results, and prohibit automatic replay after ambiguous or partial writes.
- Restrict each capability to registered methods, paths, fields, and permission contracts; do not broaden App grants automatically.

### Fixed
- Add durable lifecycle reconciliation for trusted workflow results, bounded duplicate/idempotency validation, and GraphQL comment batching with complete REST-pagination fallback.
- Improve queue telemetry to distinguish handled HTTP responses, unhandled API errors, transport errors, and rate-limit responses.

### Compatibility and acceptance limitations
- GH-003 supports only registered REST routes; workflow-permission and immutable-release route acceptance remains pending. GH-012 homepage URL support also remains pending live acceptance.
- GH-005 ref deletion is guarded but cannot be atomic. GH-008 inline Issue transport uploads are limited to 24 KB; larger assets use verified workflow artifacts.
- GH-018 Projects v2 is Organization-only and is not production-enabled without a qualifying Organization installation and permission grant.
- GH-021 Bootstrap initial adoption, self-adoption, and fresh current-source consumer acceptance are not yet fully qualified. Existing-adopter Template Update evidence is bounded to the explicitly recorded consumers and immutable source pins.
- This is a prerelease candidate. Pending capability acceptance and limitations above are not implied to be generally available; this candidate does not establish a stable support window or compatibility guarantee.

## [0.1.0-dev.40] - 2026-12-12

### Added
- Define a versioned Gateway product release lifecycle with a curated changelog, compatibility guidance, and deliberate GitHub Release publication.

### Changed
- Pin GH-021 initial adoption, self-adoption, and existing-adopter Template Update to immutable Bootstrap v0.1.0-dev.19; preserve the existing least-privilege permission model.
- Align GH-021 capability catalog and operator documentation with the registered minimum permission sets, including `workflows:write` for Template Update and existing-PR Apply.
- Record fresh GH-022 qualification evidence for the Bootstrap dev19 release path and PrefetchGuard existing-PR Apply scope.
- Record live GH-007 protected-tag creation and GH-008 immutable Release publication evidence for Bootstrap dev19.

### Fixed
- Add `workflows` to the GH-022 `required_permissions` schema allowlist so workflow-file writes can be qualified before Apply.
- Add regression coverage for GH-022 workflow permission qualification and update Bootstrap source-pin contract tests.

## [Unreleased]
