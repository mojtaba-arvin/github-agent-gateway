# Changelog

All notable user-facing changes to GitHub Agent Gateway are documented here. Entries describe product impact and compatibility, not merely commit history.

The format follows the categories in the [Gateway product release policy](docs/product/release-policy.md).

## [Unreleased]

### Added
- Add GH-008 `rest.releases.create_evidence` for exact T02 workflow-bound preflight/measured/claim evidence Releases, with annotated-tag ancestry, fixed body markers, idempotency, and exact read-back; keep versioned Release operations unchanged.

### Changed
- Fence primary and recovery `gateway-result:v1` JSON payloads in Issue comments while preserving the exact payload and compatibility with legacy unfenced comments.
- Advance GH-021 initial-adoption Preview/Apply to immutable Bootstrap v1.2.1 release commit `b00b2acac7c59a15b074aa71c5a049b4d317ac7b`; retain Bootstrap v1.0.13 `876d8c1164c120be2a3c0fba8c6c67045ab32bc2` and earlier approved sources only for exact already-bound Apply plans. Keep the existing-adopter Template Update and immutable self-adoption engine contracts unchanged.

### Fixed
- Classify allow-listed Bootstrap capability-base failures as stable, sanitized diagnostics so known fail-closed Preview blockers are actionable without exposing raw target details.
- Send the bounded unadmitted-request GraphQL metadata search through `POST /graphql` with compact JSON variables; retain the 25-result page bound, metadata-only fields, and 1 MB response guard.

## [0.8.4] - 2026-12-28

### Fixed
- Pass the authenticated Gateway App ID and target installation ID to `workflow.dispatch`, allowing protected target workflows to validate their App installation identity.
- Reconcile the exact accepted tag, ref, and workflow-dispatch sequence after an unconfirmed release result; verify the correlated workflow run, named artifact, published Release metadata, and SHA-256 asset digests, then resolve as published without authorizing any replay.

## [0.8.3] - 2026-12-27

### Fixed
- Poll transient 404 responses after creating an immutable release tag, verifying the exact ref and annotated tag object without repeating writes.
- Derive GH-021 repository-administration evidence branches from the exact supplied target tracking Issue as `chore/issue-N`; verify that the Issue is open, non-PR, and uses the `chore` title type before mutation, then close it from the evidence PR after merge. Preserve legacy deterministic branch behavior when no tracking Issue is supplied.

## [0.8.2] - 2026-12-27

### Fixed
- Restrict GH-029 to exact, conflict-free pull requests in `mergeable_state=blocked`; reject `unstable` before invoking GitHub's Auto-merge mutation.
- After an explicit GraphQL mutation rejection, verify the exact pull request and Auto-merge state through REST. Close the failed attempt as no-write only when the exact head remains open and Auto-merge is still disabled; preserve ambiguous outcomes for manual reconciliation.

## [0.8.1] - 2026-12-27

### Fixed
- Require both Contents:write and Pull requests:write for GH-029's fixed GitHub GraphQL Auto-merge mutation, matching the permissions required by App installation tokens.

## [0.8.0] - 2026-12-27

### Added
- Add GH-029 guarded per-pull-request Auto-merge enablement with exact target/head preconditions, a fixed GraphQL mutation, idempotent same-method handling, and independent read-back; no direct merge or protection bypass.

### Fixed
- Reject stale or non-clean pull-request heads and verify the exact Auto-merge method by independent read-back before reporting success.

### Changed
- Recognize Bootstrap's registered `template-update-three-way-v1` migration as an additive manifest-schema enum extension while retaining exact migration-base and closed-schema validation.
- Classify Bootstrap reconciliation-engine-only releases as consumer-rollout-required so the exact immutable engine source is exercised across enrolled consumers even when no managed destination files change.
- Authenticate the previous published-release lookup in the Gateway Product Release workflow to avoid unauthenticated GitHub API rate limits.

## [0.7.0] - 2026-12-26

### Added
- Add the read-only GH-028 installation rate-limit snapshot, returning sanitized core, Search, and GraphQL Points buckets with metadata:read only.

### Changed
- Advance GH-021 existing-adopter Template Update and self-adoption to immutable Bootstrap v1.1.0 release commit `75fb12ba67215479cb8a706900b64f2b5318c1fc`, binding functional source `2941d6ea642a717bf51eaed95445a0fcec71df23` and retaining v1.0.15 as compatibility-only for already-bound requests.

### Fixed
- Reconcile GH-021 initial-adoption Preview READY and explicit BLOCKED/no-write terminal results from their immutable result and empty mutation journal; keep retry disabled and prevent known no-write outcomes from entering manual review.
- Advance GH-021 initial-adoption Preview/Apply to immutable Bootstrap v1.0.13 release commit `876d8c1164c120be2a3c0fba8c6c67045ab32bc2`, which registers the exact Gateway child v0.4.0 snapshot while remaining distinct from existing-adopter Template Update v1.1.0; retain Bootstrap v1.0.12 `052716a23467266e4e081dc3482a72f58100dde3` only for already-bound Apply compatibility. The v1.0.12 Preview failures occurred before target writes.
- Reconcile authenticated `dispatching` target markers so completed target workflows are not stranded as nonterminal Gateway receipts.

## [0.6.1] - 2026-12-25

### Added
- Add the bounded OpenStrategist Gate 1 target-repository execution consumer with a versioned execution plan, least-privilege target tokens, a durable execution ledger, and strict evidence-path confinement.

### Changed
- Scope workflow-dispatch duplicate validation to the exact derived idempotency marker in both Preview and Apply, while preserving request identity and safe replay protection.
- Recover eligible Inbox requests that missed Preview admission markers through a bounded, idempotent reconciliation path; never bypass normal Preview validation.
- Treat queued-run inventory as an explicit available/unavailable state and fail closed on incomplete or permission-denied inventory instead of treating it as an empty queue.

### Fixed
- Keep GH-021 initial adoption (destinations without a schema-v2 manifest) on immutable Bootstrap v1.0.12 release commit `052716a23467266e4e081dc3482a72f58100dde3`.
- Keep GH-021 existing-adopter Template Update (schema-v2 manifests) on immutable Bootstrap v1.0.13 release commit `876d8c1164c120be2a3c0fba8c6c67045ab32bc2`, whose release manifest pins functional source `e137d7e8a411b4c0768ee9c2f780803548e28d20` and Gateway child `0.4.0` at `1adf15e1a814099b07c9430b4a83ce0162de8e26`; v1.0.12 is compatibility-only for already-bound Template Update work.
- Keep GH-021 self-adoption on the independently verified v1.0.13 source while retaining its separate immutable self-adoption engine pin and historical Apply compatibility.
- Preserve safe Template Update Preview error codes and aggregate validated conflict reason counts without exposing repository identities, paths, or raw conflict payloads.
- Verify workflow dispatch and release outcomes against stable, complete run inventories and exact tag, workflow, request, branch, and source-SHA evidence.
- Recover closed unconfirmed request receipts and publish their verified results without replaying potentially completed target mutations.
- Require stable bounded workflow-run inventory snapshots before dispatch reconciliation can conclude success or authorize recovery.
- Preserve explicit no-write Preview failures as nonterminal diagnostics and keep them out of Apply verification.
- Install the pinned target-execution schema dependency before the complete tagged-commit test suite in the Gateway Product Release workflow, preventing release validation from failing on a missing `jsonschema` import.

## [0.5.0] - 2026-12-25

### Added
- Add GH-027, a typed repository merge-method settings operation for four allowlisted booleans with strict partial-update and read-back guarantees.

### Changed
- Permit one reconciliation-authorized reuse of an exact successful tag-push artifact only when the prior non-retryable GH-008 rejection proves zero target mutations; preserve failed-run and expired-artifact retry constraints.

### Fixed
- Upload the exact release provenance manifest as an Actions artifact so GH-008 can verify and retrieve the tag-bound workflow output.
- Correlate GH-008 release workflow dispatches from the exact run ID returned by GitHub, with bounded 404 read-back and no redispatch.
- Poll the exact workflow run ID returned by `workflow.dispatch` for up to five bounded reads when GitHub initially returns 404; preserve `result_unconfirmed`, sanitized attempt/status diagnostics, and prohibit redispatch.
- Bind GH-008 release workflow read-back to the independently verified tag, exact workflow, request correlation, and run head branch/SHA; do not rely on the Actions API's absent workflow-run `ref` field.

## [0.4.0] - 2026-12-25

### Fixed
- Permit only the registered `update-policy-v1` migration identifier as a narrow additive extension to the existing manifest-schema migration enum; unrelated enum changes and all existing schema constraints remain fail-closed.
- Treat a newly declared optional property under `additionalProperties: false` as additive without opening the object to undeclared keys; continue rejecting schema-valued/true additional-property guards and other property guards.

### Added
- Extend GH-024 with optional `delete_branch_on_merge`; update only requested repository merge settings and independently verify each value while preserving existing `allow_auto_merge` requests.
- Restore unattended 15-minute Bootstrap consumer reconciliation for installation-enrolled manifests, with policy-qualified exact Preview/Apply binding, redacted diagnostics, and independently verified PR/Issue/branch lifecycle handling.
- Add receipt-bound release recovery that distinguishes an already-published release from a narrowly safe retry, validates artifact expiry and release state, reuses the predecessor's semantic idempotency tombstone, and dispatches at most one correlated workflow run.

### Fixed
- Advance GH-021 initial-adoption Preview/Apply to the verified Bootstrap 1.0.8 immutable release commit after the v0.2.19 source exposed a three-value Gateway contract unpacking regression. Preserve v0.2.19 and older revisions only for already-bound Apply requests.
- Advance existing-adopter Template Update to immutable Bootstrap v1.0.8 release commit `ff348abf385b83321c51c683806499839613e701`; retain Bootstrap v1.0.6 and older source revisions only for exact compatibility-bound work.
- Initialize all enrolled-consumer and legacy-rollout outcome counters before processing; prevent a missing self-adoption/legacy lifecycle counter from aborting a verified read-only Preview or Apply run.

## [0.3.12] - 2026-12-24

### Added
- Reject non-canonical issue-linked branch names before REST and GraphQL ref-creation operations, returning a deterministic validation result before token mint or GitHub mutation.

### Fixed
- Align Gateway branch creation with Bootstrap's issue-only naming contract; reject slugs, arbitrary suffixes, and malformed recovery names.


## [0.3.11] - 2026-12-24

### Fixed
- Reduce verified Bootstrap release discovery latency by polling every 15 minutes while preserving Gateway-owned pull verification, least-privilege tokens, and manual recovery dispatch.


## [0.3.10] - 2026-12-24

### Fixed
- Promote GH-021 Template Update and Self-adoption to the immutable Bootstrap v1.0.0 release commit `4aef0587d5adb5b06a1f2405c0f9f803ea65346d`.
- Preserve Bootstrap v0.3.0 source `1eefd7daca9214dc1599807ba7b4048c9aa5fc3c` only for already-bound Template Update work; new Preview requests use v1.0.0.
- Align the strict request schema, executable API contract, machine-readable capability catalog, Skills, product documentation, and tests.


## [0.3.9] - 2026-12-24

### Fixed
- Align GH-021 self-adoption engine, request schema, and latest immutable Bootstrap release source to v0.3.0; reject the stale dev39 source for new self-adoption previews.

### Compatibility
- Preserve dev39 as historical evidence only. New self-adoption Preview and Apply requests are bound to the exact v0.3.0 source and candidate ancestry; existing-adopter Template Update remains independently pinned.


## [0.3.8] - 2026-12-24

### Fixed
- Reconcile existing-consumer Template Update to Bootstrap 0.3.0 from its verified release descriptor; preserve older immutable sources only for bound compatibility.


### Documentation
- Document the opt-in GH-008 workflow/source SHA binding and its provenance/manifest verification requirements in the canonical Gateway Skill.

### Added
- Allow GH-008 release bundles to bind a protected-default-branch workflow SHA separately from an immutable source-tag SHA, but only after exact workflow identity, default-branch reachability, artifact SHA-256, provenance, manifest, repository, version, and versionCode verification.

## [0.3.7] - 2026-12-23

### Fixed
- Reconcile existing-consumer Template Update to Bootstrap 0.2.26 from its verified release descriptor; preserve older immutable sources only for bound compatibility.


## [0.3.6] - 2026-12-23

### Fixed
- Use the published Bootstrap v0.2.25 release commit as the primary source for new existing-consumer Template Update requests; retain Bootstrap v0.2.23 and earlier revisions only for already-bound compatibility.
- Validate the immutable release descriptor and reachable functional source snapshot before accepting a Bootstrap Template Update source pin.

### Fixed
- Reconcile existing-consumer Template Update to Bootstrap 0.2.25 from its verified release descriptor; preserve older immutable sources only for bound compatibility.


### Fixed
- Accept `result_unconfirmed` as a supported nonterminal protocol result so accepted-but-unverified mutations can be safely published and reconciled without being misclassified as executor errors or replayed.

## [0.3.5] - 2026-12-23

### Fixed
- Reconcile existing-consumer Template Update to Bootstrap 0.2.23 from its verified release descriptor; preserve older immutable sources only for bound compatibility.


### Fixed
- Verify the release descriptor, manifest, and source archive against SHA256SUMS without requiring SHA256SUMS to contain a self-referential entry; validate the checksum asset through its GitHub asset digest when available.
- Use separate least-privilege GitHub App tokens for public Bootstrap release reads and Gateway compatibility writes, avoiding repository-token PR creation restrictions.

## [0.3.4] - 2026-12-23

### Fixed
- Verify the Gateway Child locator, Skill lock, and Bootstrap manifest inside every Bootstrap release archive against the exact pinned Gateway VERSION before promoting a new Template Update source. Reject child versions below stable 0.3.3, skip invalid historical releases independently, and fail closed.
- Add correlated manual dispatch support for the Bootstrap release compatibility reconciler so operators can run the exact same verified workflow immediately without waiting for the schedule.


### Added
- Add a scheduled and manually dispatchable, fail-closed Bootstrap release compatibility reconciler. It verifies immutable release descriptors and provenance, then creates one idempotent, policy-gated Gateway PR for a newer Template Update source without granting Bootstrap cross-repository write access (GH-021, #13087).

## [0.3.3] - 2026-12-23

### Fixed
- Align existing-consumer Template Update Preview/Apply with Bootstrap v0.2.20 while retaining v0.2.19 only for already-bound compatibility; keep initial-adoption source pins independent.

### Fixed
- Recover the exact sanitized executor result when primary Issue publication fails after successful execution; publish it idempotently without rerunning the target operation, then apply the normal terminal lifecycle policy while leaving partial and unconfirmed results open.

### Fixed
- Preserve `/` separators in nested Git reference names while escaping individual path segments, so annotated tag creation, resolution, and deletion read back hierarchical refs correctly.

## [0.3.2] - 2026-12-23

### Added
- Add a first-class GH-005 batch branch-retirement workflow for up to 100 refs in one run, scoped to one public target repository; private targets remain behind a private Gateway inbox. Resolve the target from a digest-pinned owner authorization Issue, mint one least-privilege target App token, share repository inventories, and return independently verified per-ref outcomes.
- Invoke the batch workflow through one protected Gateway `workflow.dispatch` request, with injected request/source/actor identity and exact run-name correlation; remove the unreliable per-comment trigger.

### Security
- Require explicit per-request `confirm_unique_content_discard: true` before unique branch tree content can be discarded, even when owner standing authorization is present.
- Verify the Gateway App run actor, trusted human actor, source request Issue, closed authorization Issue, exact body digest, full batch schema, same-owner target, and public visibility before minting the target App token.

### Fixed
- Replace per-ref REST merged-PR lookups with bounded GraphQL alias batches; fetch exact candidate refs independently of the first 100 branch refs; inspect active branch rulesets; and continue independent mutation chunks while reporting partial outcomes without blind replay.
- Fail closed on stale shared default-branch state, protected refs, matching active rulesets, unresolved dependencies, and incomplete exact-SHA revalidation.
## [0.2.3] - 2026-12-23

### Fixed
- Preserve result links and fenced Markdown comments when parsing Gateway result and audit payloads, with regression coverage for observed fenced comments.
- Validate the immutable self-consumer pin against the exact previously published release and block publication when the pin is stale or inconsistent.

### Changed
- Promote the Gateway locator, Skill lock, and bootstrap desired-state pin to each newly published immutable release through a deterministic, idempotent, issue-linked PR; never write the release commit's own SHA into itself.

## [0.2.2] - 2026-12-23

### Fixed
- Enforce the reserved `gateway-request` label as a protocol-only marker: admission now requires the exact envelope at the beginning of the Issue body, and a repository policy removes the reserved label from ineligible Issues while preserving unrelated labels.
- Reconcile admitted Gateway request Issues to the canonical `gateway-request` label, removing legacy label variants without disturbing other classifications.
- Accept valid GitHub Label names containing internal spaces while retaining the 50-character limit and rejecting leading or trailing spaces.
- Reduce Inbox-to-Apply latency by dispatching the durable queue scan directly from the admission runner, removing the separate queue-wakeup Runner hop while retaining durable scheduled recovery and serialized Apply execution.
- Retry transient GitHub 502/503/504 responses while re-reading the exact Gateway source Issue before Apply execution. After bounded local retries, publish a structured `UPSTREAM_ERROR` and schedule the same immutable request in `gateway-queue:v1`; no new request identity or executor dispatch is created.

### Changed
- Promote new GH-021 initial-adoption and existing-adopter Template Update Preview/Apply requests to immutable Bootstrap v0.2.19 release commit `f15d9003f51495a3998a972b7306a77f71852492` (functional source `44d4d61b74093c154b88230bde60840739bf0626`); retain Bootstrap v0.2.18 release `1b409e11345615b2a363d42bc8df2fd6697b01ea`, v0.2.17 release `55603992cf3fcc220fe5971596797dc6523fb47f`, v0.2.16 release `9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e`, and legacy dev19 only for exact already-bound Apply work.

## [0.2.1] - 2026-12-22

### Fixed
- Dispatch the exact immutable tag-bound distribution workflow when API-created release tags do not emit a tag-push run; correlate the run to the Gateway request and reconcile retries without duplicate dispatch or publication.
- Allow GH-008 `publish_bundle` to validate configured tag prefixes and suffixes, including independent SDK namespaces such as `sdk-v`.
- Align GH-008 workflow-backed and bundle Release permissions and documentation with the least-privilege executor; document product-specific version/changelog paths and tag-template overrides.

### Changed
- Advance new GH-021 Template Update requests to the immutable Bootstrap v0.2.6 release commit dd88da09f93df369efea093e99c3cc1a148c1951; retain the former v0.2.5 release commit 31d246ebba12330a221ae92edbd27c2a1fa2e53d, v0.2.4 release commit 76f2b3281fd198b71b26c7bc55b3d3bd3490c86a, and v0.2.2 source e395d8b0fc1d78371b4bf6d27788b05575667fe0 as compatibility-only for already-bound work.
- Normalize GitHub App parent/child installation ID outputs before comparison and fail closed only when the normalized numeric IDs are missing or differ.

## [0.2.0] - 2026-12-21

### Added
- Add an optional Task-v1 runner-temporary policy overlay contract. The Gateway captures the canonical policy digest, selects only the exact `$RUNNER_TEMP/agent-policy.runtime.json` overlay when present, and fails closed if the canonical policy changes or the runtime file is unsafe.
- Document the Gateway v0.2.0 and Bootstrap v0.2.3 compatibility pair for Personal-owner Task-v1 runtime policy overlays.

### Fixed
- Correct the previous v0.1.5 GH-021 source label: the previously approved SHA `e6bae7a2be0bb20ce78536e1da6869564685a3db` has `VERSION` 0.2.1 and is compatibility-only, not the Bootstrap v0.2.2 release source.
- Pin new GH-021 Template Update requests to the exact Bootstrap v0.2.2 stable-release functional source snapshot `e395d8b0fc1d78371b4bf6d27788b05575667fe0`; retain the earlier Bootstrap v0.2.1 source snapshot `e6bae7a2be0bb20ce78536e1da6869564685a3db` as compatibility-only for already-bound work and preserve all prior immutable compatibility pins.
- Enforce GH-021 compatibility-only source policy before Inbox admission: non-primary Preview sources require an exact `existing_pr` binding, while Apply retains old source revisions only with the exact Preview base SHA, plan digest, and idempotency key.

## [0.1.5] - 2026-12-20

### Changed
- Correct the prior v0.2.2 source promotion note: `e6bae7a2be0bb20ce78536e1da6869564685a3db` is Bootstrap v0.2.1 and compatibility-only; `e395d8b0fc1d78371b4bf6d27788b05575667fe0` is the stable v0.2.2 functional source for new GH-021 requests.
### Fixed
- Correct the GH-021 source selection after confirming that the immutable Bootstrap v0.2.1 GitHub Release records `8d648c91cca290e0b238747093491fce6d87f764` as its functional source snapshot; the later `d353cfce18f9e16836dd86541a3119de4c73392a` commit is not the published v0.2.1 source snapshot.

## [0.1.4] - 2026-12-19

### Changed
- Separate read-only Actions workflow/run inventory from the Gateway App write token in the serialized queue wake-up path, avoiding 403 failures while preserving least-privilege dispatch.
- Promote the reviewed Bootstrap v0.2.1 functional source snapshot d353cfce18f9e16836dd86541a3119de4c73392a as the primary GH-021 Template Update source; retain the previous source 8d648c91cca290e0b238747093491fce6d87f764, Bootstrap v0.2.0 stable Release metadata commit ef7512189ca516b2279925cfe361324f11c33aa6, and RC5 functional snapshot 55535d6d903129dbbea218d9b4f1e005da16bf8f as compatibility-only for already-bound work.

### Fixed
- Ensure Template Update writes the exact applied Bootstrap source SHA into the adopter manifest's self-component pin.

## [0.1.3] - 2026-12-19

### Changed
- Promote the reviewed Bootstrap v0.2.1 source snapshot 8d648c91cca290e0b238747093491fce6d87f764 as the primary GH-021 Template Update source. Keep the Bootstrap v0.2.0 stable Release metadata commit ef7512189ca516b2279925cfe361324f11c33aa6 and RC5 functional snapshot 55535d6d903129dbbea218d9b4f1e005da16bf8f as compatibility-only entries for previously bound work.

### Fixed
- Align the executable GH-021 allowlist, capability catalog, request schema, and canonical Skill instructions on the same immutable Bootstrap source revision.
- Re-authenticate the exact Gateway source Issue with a repository-scoped read-only Gateway App token before Apply, avoiding dependence on the shared GitHub Actions installation API quota; keep write tokens minted only after request validation.
- Use repository-scoped, read-only Gateway App tokens for same-repository PR issue/commit metadata checks, retaining the GitHub Actions token only as a read-only fallback for fork PRs.
- Publish Gateway GitHub Releases with a repository-scoped Gateway App token instead of depending on the shared GitHub Actions installation API quota.
- Route bounded Gateway Actions workflow-run inventory through one repository-scoped read-only App token, retain allowlisted rate-limit headers in queue metrics, and keep Issue/Comment writes and workflow dispatch on the job-scoped GitHub Actions token.

## [0.1.2] - 2026-12-19

### Changed
- Keep the frozen Bootstrap 0.2.0-rc.5 functional source snapshot 55535d6d903129dbbea218d9b4f1e005da16bf8f as the primary GH-021 Template Update source. The later stable release-metadata-only commit ef7512189ca516b2279925cfe361324f11c33aa6 is not an execution source and must not be used or enter the GH-021 allowlist. Retain RC4 source 72f917ac2071e26f844f4fe1925f4413095052fc and earlier immutable source revisions only for their documented compatibility cases. The source snapshot carries the stable Gateway 0.1.1 child pin at 5b34eb3008920a73ecaa1c714e2593ffe5b271e4.
- Record live App-backed GH-008 acceptance for standalone `rest.releases.publish_bundle`: one Gateway request verified the exact Bootstrap RC4 artifact, immutable tag target, published Release, and all four remote asset SHA-256 digests without creating a duplicate Release or uploading duplicate assets.

### Fixed
- Reject the Bootstrap release-metadata-only commit as a GH-021 execution source and restore the frozen functional RC5 snapshot as the primary source without removing historical compatibility pins.

## [0.1.1] - 2026-12-19

### Changed
- Promote Bootstrap 0.2.0-rc.4 immutable commit 72f917ac2071e26f844f4fe1925f4413095052fc to the primary GH-021 Template Update source; retain prior primary 47134b8ad0ead59fcb87e240bb7b8686db746754 and prior 7bd2cdee2d3b89c762b50ed0cc1c8e611951138f as compatibility-only and preserve all previously admitted exact immutable pins.
- Keep the Bootstrap Template Update engine source distinct from the Gateway child source pinned by the Bootstrap manifest.

### Added
- Publish a complete verified Release from one exact tag-bound distribution workflow through `rest.releases.publish_from_workflow`; Bootstrap RC4 live acceptance verified all four remote asset digests (Gateway Request #9252 / Apply run #50444509298).
- Capture REST and GraphQL mutations from both the core executor and Bootstrap App adapter in one bounded, sanitized evidence stream; bind durable request claims to the exact prepared operation, request digest, and Gateway SHA.
- Extend the shared mutation lifecycle across core REST/GraphQL operations, Bootstrap App writes, atomic claims, queue/observer control-plane writes, and the Projects v2 provisioner; add exact read-after-write verification for generic REST writes, review comments, and ProjectV2 item mutations.
- Reconcile quarantined workflow cancellations by revalidating the immutable request digest and exact target run identity; only a verified completed/cancelled run can clear manual review, and no ambiguous operation is automatically replayed.

### Fixed
- Keep Gateway request correlation in the watchdog scheduler run-name through the always-available event payload, with a run-ID fallback for schedule events.
- Remove workflow-dispatch-only context from the Agent Native scheduler run-name so the five-minute schedule remains valid; pass manual Gateway correlation through the reusable watchdog and its append-only audit.
- Preserve the exact tag name and peeled commit when updating existing draft Release metadata; fail closed if read-after-write shows tag detachment or target drift.
- Treat unmatched workflow dispatch and still-pending workflow cancellation as RESULT_UNCONFIRMED; quarantine them instead of allowing an automatic replay.
- Quarantine failed executions with accepted or ambiguous mutation evidence as RESULT_UNCONFIRMED; keep the durable claim, disable automatic replay, and require read-only reconciliation before closing the request.
- Bind asynchronous workflow dispatch/cancel outcomes to RESULT_UNCONFIRMED when no unique terminal result is available, and preserve the exact workflow-run identity needed for later reconciliation.
- Retain Bootstrap PR #793 merge commit 47134b8ad0ead59fcb87e240bb7b8686db746754 (VERSION 0.2.0-rc.1) as a compatibility-only GH-021 Template Update source; promote Bootstrap 0.2.0-rc.4 commit 72f917ac2071e26f844f4fe1925f4413095052fc as the primary source and keep interim PR #791 commit 701ac02bd2049019c01ac9ebf25c587f6ff518b9 revoked.

- Approve the exact immutable Bootstrap commit containing the GH-021 Gateway child source-path compatibility fix, while retaining the allowlist for prior reviewed Template Update revisions.
- Accept Bootstrap PR #782 merge commit `bff8eb83638b51bce4c0461a912366bf074322fc` as a compatibility-only GH-021 Template Update source for the RC4-to-RC5 manifest migration; keep the primary source unchanged.

## [0.1.1-rc.5] - 2026-12-18

### Fixed
- Compute the queue-lag warning before building active-queue metrics so the durable Apply queue cannot fail with an uninitialized local (PR #8864).
- Promote Bootstrap main commit `7bd2cdee2d3b89c762b50ed0cc1c8e611951138f` as the primary source for new Template Update requests (GH-021). Keep `653aa7f005ee95a56cbf709ace7608cde36ac82a`, `f915df7610efad69b31a718ff2a5350e41de9617`, and `84514874908d5c7c8ef37d07a4058dd477c853fe` as compatibility-only GH-021 pins.
- Keep the consumer capabilities-document source at `templates/agent-capabilities.md`; never copy the Gateway repository's self-document into consumers.

### Changed
- Align the Gateway product version, target Skill template version, and release notes at `0.1.1-rc.5`.


### Fixed
- Compute the queue-lag warning before building active-queue metrics so the durable Apply queue cannot fail with an uninitialized local.

## [0.1.1-rc.4] - 2026-12-18

### Fixed
- Use Bootstrap main commit `7bd2cdee2d3b89c762b50ed0cc1c8e611951138f` as the primary source for new Template Update requests. Retain `f915df7610efad69b31a718ff2a5350e41de9617` and `653aa7f005ee95a56cbf709ace7608cde36ac82a` as compatibility-only GH-021 pins, and retain `84514874908d5c7c8ef37d07a4058dd477c853fe` as a compatibility-only GH-021 pin for previously admitted Preview/Apply pairs.
- Restore the target installation manifest's consumer capabilities-document source to `templates/agent-capabilities.md` in both standard installation and Bootstrap child bundles; never copy the Gateway repository's self-document into consumers.

### Changed
- Keep the request schema, runtime allowlist, machine-readable capability catalog, and generated target skill lock aligned at Gateway 0.1.1-rc.4.
- Request the Contents:write token scope required by GitHub to read merge-related repository settings in the strictly read-only GH-021 audit.

### Documentation
- Record the merged Bootstrap Gateway Child rc.4 pin and the completed 11-target GH-021 audit/evidence acceptance.

## [0.1.1-rc.3] - 2026-12-18

### Fixed
- Earlier RC3 manifest mapping treated the Gateway self-document as the consumer capabilities source; corrected in RC4 to copy the standard target contract from `templates/agent-capabilities.md`.
- Validate the parent adapter's child-file digest against the exact canonical routing source path declared by the immutable Gateway manifest.

## [0.1.1-rc.2] - 2026-12-18

### Added
- Add a read-only GH-021 post-merge repository-administration audit bound to the exact target repository, merged PR, and merge SHA; report MATCH/NEEDS_UPDATE/NOT_CONFIGURED/FORBIDDEN/UNKNOWN without invoking GH-024 or changing repository governance.

### Changed
- Approve Bootstrap source `653aa7f005ee95a56cbf709ace7608cde36ac82a` for new Template Update requests; retain `7cff4fc14c81933641b7f87359b30574382e6f47` and the earlier dev39/dev34 commits as compatibility-only pins.

### Fixed
- Keep the Template Update source allowlist synchronized across the runtime contract, request schema, and machine-readable capability catalog; retain prior immutable source compatibility.

## [0.1.1-rc.1] - 2026-12-17

### Fixed
- Publish the GH-024 repository Auto-merge consumer contract: require explicit administrator authorization, exact-target GH-022 qualification with `administration:write`, a compatible immutable Skill pin, terminal request correlation, and independent target read-back. Clarify that repository-level enablement is separate from per-PR Auto-merge and preserves all other repository governance settings.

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
- Align GH-005 live-evidence documentation and contract assertions with the eight verified Gateway App-backed DISCARD retirements while retaining the independent-consumer acceptance boundary.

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
- Allow GH-003 PUT updates to preserve legacy Actions workflow targeting with `conditions: {}` under an exact policy SHA precondition and full scope read-back; new wildcard policies and explicit scope changes remain rejected.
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

- Add bounded rate-limit-aware queue recovery with sanitized retry diagnostics and no dispatch from incomplete scans.
