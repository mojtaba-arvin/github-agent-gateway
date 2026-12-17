# Changelog

All notable user-facing changes to GitHub Agent Gateway are documented here. Entries describe product impact and compatibility, not merely commit history.

The format follows the categories in the [Gateway product release policy](docs/product/release-policy.md).

## [Unreleased]

## [0.1.0] - 2026-12-17

### Added
- Publish the first stable Gateway product/control-plane release with the GitHub App Issue Inbox, durable serialized queue, strict typed request contracts, and source-first distribution model.
- Complete the canonical Bootstrap dev39 self-adoption flow through a read-only immutable-Release Preview and a manifest-only PR that merged with exact manifest read-back.

### Changed
- Keep the three GH-021 Bootstrap routes independent: legacy initial adoption remains pinned to dev19, canonical self-adoption to immutable dev39 Release commit `f86f6faaf069fbe7cd93a09f551dd294aa63e5cb`, and existing-adopter Template Update to its separately approved dev39 source `855b8b796a7ecb782570266475470bb7037714dc`.
- Report GH-021 as bounded: initial-adoption Preview and read-only child qualification are live verified, but initial-adoption Apply remains subject to destination Issue-title, Issues-enabled, ownership, and package-closure preconditions; existing-PR in-place update/replay remains pending.
- Consume OpenStrategist preflight execution artifacts and persist correlated outcome records.

### Fixed
- Permit self-adoption Apply to bind the exact newer destination SHA returned by Preview instead of incorrectly requiring it to equal the immutable source Release SHA; retain candidate ancestry, plan digest, and destination revalidation.
- Require exact replacement-PR content-transfer evidence and revalidate the replacement PR head before branch deletion.

## [0.1.0-rc.8] - 2026-12-17

### Fixed
- Distinguish branch content transferred byte-for-byte to an open replacement PR from content merged to the default branch or explicitly discarded; bind the exact replacement PR head and revalidate it before deletion.

### Changed
- Approve the mixed-bundle-capable Bootstrap dev39 source `855b8b796a7ecb782570266475470bb7037714dc` for GH-021 Template Update Preview/Apply; retain prior dev39 sources `39b749e51aeef586c893a0ffdf7b48bf69c0f819`, `7611a5c81fa3740fc9f0304093738dcd28a6dde4`, and `2398ec4005e3a87c88fa6e07af683da70174623d`, plus dev34, only for explicit compatibility.
- Refresh the canonical Gateway Skill and machine-readable contract to use dev39 for new Template Update requests; keep legacy initial-adoption and self-adoption pins unchanged.

## [0.1.0-rc.7] - 2026-12-16

### Added
- Add GH-026 guarded repository default-branch update with exact current-default and target-SHA preconditions, single-field mutation, and independent read-back.

### Changed
- Publish the GH-026 operator contract in the Gateway skill, capability catalog, and target-agent template.


## [0.1.0-rc.6] - 2026-12-16

### Changed
- Advance GH-021 existing-adopter Template Update to the approved immutable Bootstrap dev39 source in RC8; retain dev34 only for explicit compatibility while keeping legacy initial-adoption and self-adoption pins on dev19.
- Keep all other retired Template Update source SHAs rejected; legacy initial-adoption and self-adoption pins remain independently pinned to dev19.

### Added
- Add GH-025 typed operations for the fixed non-secret NEW_WORK_PAUSED boolean process flag; generic Actions variable and all secret management remain excluded.

### Fixed
- Retain the `gateway-request` index on closed source Issues until terminal queue-marker reconciliation, and reconcile legacy GH-022 results only when the exact preview, parent queue, child Apply, admitted SHA, request ID, digest, and target all agree.
- Bind asynchronous Apply terminal results to the exact request digest, target repository, Preview run, parent queue run, and request-specific child Apply run; reject cross-request queue-slot correlation.
- Paginate the exact durable Apply workflow's queued and in-progress run inventories, validate every page and stable total, and fail closed on truncated, duplicate, or escaped pagination.
- Keep exact durable queue-worker recovery independent of an unavailable or sample-limited repository-wide stale-run inventory; defer broad cleanup without blocking a safe serialized wake-up.
- Dispatch admitted Apply workflows from the queue-discovery worker to remove the second runner-queue hop while preserving serialized dispatch.
- Fall back from an oversized GH-005 compare response to bounded tree-only proof without increasing the 1 MB response cap; return typed lifecycle-evidence failures when the fallback cannot complete.

### Changed
- Record bounded GH-021 App-backed Template Update Apply acceptance: PR creation and exact read-back succeeded for eight adopters using Bootstrap dev22: resilient-delivery #187, open-ielts-strategy #484, openstrategist #159, voxpipe #446, data-to-decision-copilot #389, health-monitoring-helmet #639, ghif #285, and agent-native #859. The Gateway self-target Preview remains fail-closed on three managed-path drift conflicts and performed no writes; GH-021 is not declared generally accepted.


## [0.1.0-rc.5] - 2026-12-14

### Changed
- Pin existing-adopter Bootstrap Template Update to immutable Bootstrap v0.1.0-dev.27 release commit `f1ad259cac4a74cfc39487ad71dbdf4ba26925b6`; keep dev19 initial-adoption and self-adoption pins independent. Preserve historical dev22/dev26 acceptance evidence and the immutable dev25 publication.

### Fixed
- Revalidate a draft Release's tag target, VERSION prerelease status, title, and matching changelog section before publication; verify the published metadata and tag target afterward.
- Normalize only CR/LF transport line breaks in GitHub Contents Base64 before strict decoding; keep malformed Base64 and invalid UTF-8 release metadata fail-closed.
- Serialize durable Inbox wake-ups after request persistence; inspect the exact Apply workflow's queued/in-progress state before dispatch and defer to the scheduled scanner when inspection is unavailable.
- Validate version-tag names against `VERSION` at the exact target commit before creating `v*` tags.
- Require target-scoped idempotency keys for tag and Release creation; verify existing tag targets, Release title/tag equality, prerelease metadata, matching CHANGELOG section, and exact read-after-write metadata before reporting success.
- Keep requests in `MANUAL_REVIEW_REQUIRED` out of automatic Apply dispatch even when stale retry/initial-dispatch flags are present.

### Changed
- Record bounded GH-021 App-backed Template Update Apply acceptance: PR creation and exact read-back succeeded for eight adopters using Bootstrap dev22: resilient-delivery #187, open-ielts-strategy #484, openstrategist #159, voxpipe #446, data-to-decision-copilot #389, health-monitoring-helmet #639, ghif #285, and agent-native #859. The Gateway self-target Preview remains fail-closed on three managed-path drift conflicts and performed no writes; GH-021 is not declared generally accepted.


## [0.1.0-rc.4] - 2026-12-13

### Changed
- Pin existing-adopter Bootstrap Template Update to immutable Bootstrap v0.1.0-dev.24 release commit `1fd0184fea630e0c200059ae5ae0910b53b26dae`; retain the separate dev19 pins for legacy initial adoption and self-adoption.
- Align the schema-v2 consumer Skill with the explicit `template_update_preview` / `template_update_apply` contract and exact Preview base, digest, and idempotency binding.

## [0.1.0-rc.3] - 2026-12-13

### Fixed
- Treat an Environment without custom deployment branch policies as an empty policy inventory in GH-019 reads and guarded updates; retain fail-closed behavior when custom policy inventory is enabled but unavailable.

## [0.1.0-rc.2] - 2026-12-13

### Added
- Add atomic request and idempotency claims, read-only queue inventory, explicit manual/terminal recovery modes, and periodic orphan reconciliation so queue recovery is durable and does not replay ambiguous writes.
- Add deterministic branch-inventory reconciliation and lifecycle evidence, including annotated archive-tag proof before deleting unique branch content.
- Add OpenStrategist Gateway dispatch and structured, field-level failure diagnostics for Gateway operations.

### Changed
- Serialize queue admission, dispatch, recovery, and manual-review reconciliation more strictly; bound duplicate checks, comment reads, active-workflow inventory, and branch-tree inspection to reduce API cost and fail closed on incomplete evidence.
- Align GH-005 lifecycle permissions and capability documentation with the implemented preflight contract; preserve explicit pending status for the new unique-content discard path until live acceptance is complete.
- Add queue-capacity, comment-read benchmark, and sanitized GitHub App API-usage evidence.
- Keep Gateway at prerelease status; GH-005 unique-content discard remains code/contract tested but not live-accepted, and no stable support window is implied.

### Security
- Harden queue integrity by atomically claiming request and idempotency identities, serializing target dispatches, and requiring trusted result markers before accepting reconciled completion.

### Fixed
- Make dispatch recovery and terminal-result reconciliation durable across interrupted runs; prevent same-group continuation races and distinguish cancellation, transport failure, and handled API errors.
- Correct branch deletion precondition diagnostics and changed-path preservation checks.
- Align Gateway permission and workflow contracts with the implemented five-scope lifecycle preflight.

## [0.1.0-rc.1] - 2026-12-12

### Added
- Provide a GitHub App-backed Issue Inbox for versioned, schema-validated requests, authenticated actor checks, exact target identity/visibility checks, and auditable terminal results.
- Add a durable queue with bounded admission, FIFO ordering, per-target serialization, rate-limit-aware retries, exact request digests, idempotency checks, and manual review for ambiguous writes.
- Expose registered GitHub REST and GraphQL operations with strict request schemas and operation-scoped App permissions.
- Add the first source-first product release lifecycle with a protected immutable-tag rule and a tag-bound GitHub Release workflow.

### Security
- Use short-lived, single-repository GitHub App installation tokens; keep private keys in the protected GitHub Actions token-minting boundary and never accept caller-supplied credentials or arbitrary hosts.

