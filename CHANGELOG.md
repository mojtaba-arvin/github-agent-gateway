# Changelog

All notable user-facing changes to GitHub Agent Gateway are documented here. Entries describe product impact and compatibility, not merely commit history.

The format follows the categories in the [Gateway product release policy](docs/product/release-policy.md).

## [Unreleased]

### Fixed
- Distinguish branch content transferred byte-for-byte to an open replacement PR from content merged to the default branch or explicitly discarded; bind the exact replacement PR head and revalidate it before deletion.

## [0.1.0-rc.8] - 2026-12-17

### Changed
- Approve Bootstrap dev39 source `2398ec4005e3a87c88fa6e07af683da70174623d` for GH-021 Template Update Preview/Apply while retaining dev34 only for explicit compatibility.
- Refresh the canonical Gateway Skill and machine-readable contract to use dev39 for new Template Update requests; keep legacy initial-adoption and self-adoption pins unchanged.

## [0.1.0-rc.8] - 2026-12-17

### Changed
- Approve Bootstrap dev39 source `2398ec4005e3a87c88fa6e07af683da70174623d` for GH-021 Template Update Preview/Apply while retaining dev34 only for explicit compatibility.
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
- Dispatch admitted Apply workflows from the queue-discovery worker to remove the second runner-queue hop while preserving serialized leases and idempotent dispatch.
- Fall back from an oversized GH-005 compare response to bounded tree-only proof without increasing the 1 MB response cap; return typed lifecycle-evidence failures when the fallback cannot complete.

## [0.1.0-rc.5] - 2026-12-14

### Changed
- Advance GH-021 existing-adopter Template Update to the immutable Bootstrap `v0.1.0-dev.28` release commit after the current-pin reconciliation fix passed exact-head validation.

### Fixed
- Revalidate a draft Release's tag target, VERSION prerelease status, title, and matching changelog section before publication; verify the published metadata and tag target afterward.
- Normalize only CR/LF transport line breaks in GitHub Contents Base64 before strict decoding; keep malformed Base64 and invalid UTF-8 release metadata fail-closed.
- Serialize durable Inbox wake-ups after request persistence; inspect the exact Apply workflow's queued/in-progress state before dispatch and defer to the scheduled scanner when inspection is unavailable.
- Validate version-tag names against `VERSION` at the exact target commit before creating `v*` tags.
- Require target-scoped idempotency keys for tag and Release creation; verify existing tag targets, Release title/tag equality, prerelease metadata, matching CHANGELOG section, and exact read-after-write metadata before reporting success.
- Keep requests in `MANUAL_REVIEW_REQUIRED` out of automatic Apply dispatch even when stale retry/initial-dispatch flags are present.

### Changed
- Pin existing-adopter Bootstrap Template Update to immutable Bootstrap v0.1.0-dev.27 release commit `f1ad259cac4a74cfc39487ad71dbdf4ba26925b6`; keep dev19 initial-adoption and self-adoption pins independent. Preserve historical dev22/dev26 acceptance evidence and the immutable dev25 publication.

## [0.1.0-rc.5] - 2026-12-14

### Added
- Add durable queue reconciliation for rejected, duplicate, and orphaned requests, with atomic request/idempotency claims and explicit manual-review quarantine when claim admission is ambiguous.
- Add batch-scoped GH-005 authorization so multi-branch cleanup remains bound to one reviewed target, default-branch SHA, and exact ref/SHA/disposition set.

### Changed
- Exclude only authenticated bot-authored, explicitly labeled machine-state index Issues from GH-005 linked-work checks; ordinary and unlabelled Issues remain blockers.
- Preserve per-Issue benchmark diagnostics on failed parity runs and derive benchmark failure status from the canonical metrics counters.

### Fixed
- Classify duplicate atomic claims as deterministic not-planned outcomes, close their source Issues only after publishing the failure result, and remove the gateway-request label.
- Quarantine ambiguous atomic-claim failures with exact request identity and digest evidence; disable automatic replay until manual review.
- Read GraphQL error and rate-limit counters from the metrics source when determining queue-comment benchmark status.
- Recognize branch content already merged through an associated PR to the current default branch, even when later commits edit the same file; require the merged commit to remain reachable and retain exact-SHA preflight.
- Repair deterministic request-failure cleanup so terminal GH-005 failures can close the source Issue and remove the request label without a secondary exception.
- Make the product release workflow accept the Gateway-injected request ID and expose it in the run name so GH-001 can correlate deliberate RC publication.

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
- Align GH-005 lifecycle permissions and capability documentation with the executable preflight contract; preserve explicit pending status for the new unique-content discard path until live acceptance is complete.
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
- Expose registered GitHub capabilities for workflow dispatch and run diagnostics, bounded REST and repository-scoped GraphQL operations, repository metadata, labels and milestones, governance inspection and approved mutation, refs and tags, Releases, deployments, Environments, and public personal-owner installation inventory.
- Add sanitized API-usage and queue-capacity evidence, including separate measurement of Gateway control-plane traffic and GitHub App installation-token operations.

### Changed
- Keep the Gateway GitHub-only: it does not provide a shell, general-purpose execution runtime, unrestricted REST proxy, or arbitrary GraphQL tunnel.
- Use short-lived, minimum-permission GitHub App installation tokens for target operations; keep App credentials in protected Gateway Actions rather than consumer repositories. The installation-wide metadata-read token is a narrowly scoped exception for GH-023 public personal-owner inventory.
- Preserve consumer-owned branch protection, rulesets, required checks, and approval policies; Gateway operations fail closed when identity, permissions, pagination, or read-back evidence is incomplete.
- Treat branch deletion as non-atomic because GitHub does not expose compare-and-delete; require exact-SHA and lifecycle preflight, then verify the ref is absent.
- Document bounded acceptance: GH-003 exposes only registered REST routes, with workflow-permission and immutable-release route acceptance still pending; GH-012 homepage URL support also awaits live acceptance.
- Keep GH-018 Projects v2 Organization-only and not production-enabled without a qualifying Organization installation and permission grant.
- Keep GH-021 Bootstrap initial adoption, self-adoption, and fresh current-source consumer acceptance explicitly pending; existing-adopter Template Update evidence remains limited to the recorded consumers and immutable source pins.
- Preserve the GH-008 24 KB inline Issue upload limit; larger assets use verified workflow artifacts.
- Identify this as a prerelease candidate, not a stable support-window or compatibility guarantee.

### Security
- Separate Gateway control-plane credentials from target execution credentials, redact credentials and private-target metadata from public results, and prohibit automatic replay after ambiguous or partial writes.
- Restrict each capability to registered methods, paths, fields, and permission contracts; do not broaden App grants automatically.

### Fixed
- Add durable lifecycle reconciliation for trusted workflow results, bounded duplicate/idempotency validation, and GraphQL comment batching with complete REST-pagination fallback.
- Improve queue telemetry to distinguish handled HTTP responses, unhandled API errors, transport errors, and rate-limit responses.
- Filter GH-005 active workflow inventory server-side by active status with bounded 20-run pages, avoiding oversized full workflow-history responses.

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

### Fixed
- Align GH-005 live-evidence documentation and contract assertions with the eight verified Gateway App-backed DISCARD retirements; retain the independent-consumer acceptance boundary.
