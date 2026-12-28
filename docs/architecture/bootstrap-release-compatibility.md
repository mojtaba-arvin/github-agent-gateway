# Bootstrap release compatibility reconciliation

## Purpose

Existing-consumer Template Update consumes an immutable Bootstrap release commit. Bootstrap and Gateway publish independently, so a valid Bootstrap release does not prove that the running Gateway accepts its source commit. Gateway must discover and qualify new Bootstrap releases before advertising them for new Preview requests.

## Ownership and trust boundary

- Bootstrap publishes immutable release assets and the canonical `bootstrap-compatibility.json` descriptor.
- Gateway is the only writer to its own source registry, API contract, schemas, catalog, tests, and Skill documentation.
- The reconciler runs in Gateway Actions with two short-lived, repository-scoped GitHub App installation tokens: a read-only token limited to the public Bootstrap repository and a writer token limited to Gateway with Contents, Issues, and Pull Requests permissions.
- The workflow's implicit `GITHUB_TOKEN` is read-only and is never used for reconciliation writes or auto-merge.
- Bootstrap receives no Gateway write credential, PAT, App private key, or cross-repository mutation authority; the Bootstrap-scoped token is read-only and is minted by Gateway at runtime.
- A Bootstrap release remains valid even when Gateway is offline or rejects its descriptor.

## Discovery cadence

The Gateway-owned reconciler polls the public Bootstrap Releases API every 15 minutes and also supports correlated manual dispatch. Every explicit manual dispatch must also supply a distinct reconcile_nonce: Gateway request IDs are preserved for exact target-run correlation, while the nonce gives each new manual reconciliation a distinct operation idempotency key. Reusing the same nonce intentionally deduplicates the same manual request. This is a bounded pull-discovery interval, not an event-triggered push from Bootstrap. GitHub Actions may delay scheduled starts under platform load, so 15 minutes is the configured cadence rather than a hard real-time SLA. Keep the six-hour fallback removed: the same single-flight concurrency group, deterministic issue/branch/PR reuse, and fail-closed provenance checks make the more frequent polling safe. Bootstrap must not gain Gateway write credentials merely to trigger this workflow; if a future authenticated webhook relay is introduced, it must preserve Gateway-owned verification and least-privilege writes.

## Release qualification

The scheduled/manual workflow paginates all public stable Bootstrap releases and ignores pre-descriptor historical releases. For each candidate descriptor it verifies:

1. Stable `vMAJOR.MINOR.PATCH` tag and exact dereferenced Git commit.
2. Descriptor schema version, component identity, version, tag, tag commit, functional source commit, supported manifest schema versions, Gateway operation channel, protocol, and pending status.
3. GitHub asset digests and SHA256SUMS entries for descriptor, release manifest, and source archive.
4. Release-manifest product/version/tag/source commit and exact source-archive SHA-256.
5. Existence of both the tag commit and functional source commit in the Bootstrap repository.

The tag/release commit and functional source commit are different fields and are never substituted for each other. Unsupported or contradictory metadata fails closed.

A release with a valid descriptor but an invalid Gateway Child locator/Skill lock is not eligible. The pinned Gateway Child source must be at least stable version 0.3.3, the first source whose post-publication self-pin and GH-021 Template Update contract are aligned. Each published stable descriptor-bearing release is evaluated independently. A deterministic validation rejection (including a child-pin, descriptor, archive, or digest mismatch) may be skipped only when a strictly newer stable descriptor-bearing release has fully verified. The skipped tag, version, and exact reason are written to the workflow summary and included in the generated compatibility PR. The read-only consumer Preview classifier uses the same verified release-discovery function and the independently pinned rollout baseline; it must not maintain a second release-validation loop. Its structured classification output and workflow summary preserve the skipped-release diagnostics. An unorderable descriptor-bearing tag, or an invalid newest descriptor-bearing stable release, fails closed without changing active pins. Transient API/network failures are never treated as skippable release-invalidity. The reconciler inspects each candidate's verified source ZIP, checks the locator, lock, and manifest tuple, then reads VERSION from the exact immutable Gateway ref.

## Reconciliation transaction

The GH-021 capability catalog stores the current Template Update release version, tag, release commit, functional source commit, and descriptor digest. The reconciler compares verified descriptors by numeric semantic version, rejects downgrades, and selects the newest verified release. SHA256SUMS authenticates the descriptor, manifest, and archive; the checksum file itself is authenticated by its GitHub asset digest when present and is never required to hash itself.

For each new primary source it generates one deterministic issue and branch keyed by tag, release SHA, and descriptor digest. Repeated schedule/manual runs reuse the same issue, branch, or open PR. The generated PR updates together:

- executable Template Update source pin and compatibility set;
- strict Preview/Apply source enums/defaults;
- machine-readable capability catalog and provenance metadata;
- human-readable capability contract and operator Skill;
- regression tests proving initial adoption remains independently pinned;
- Gateway product version, release changelog, and future-consumer Skill template.

All previous immutable sources remain in the explicit compatibility set for already-bound work. They are never promoted to the primary source. New Preview requests without an exact existing-PR binding use only the primary source. Apply remains bound to its exact prior Preview. No consumer Apply is triggered by Bootstrap release discovery.

## Publication and readiness

The generated PR uses the ordinary Gateway PR gate and enables GitHub Auto-merge; no check is bypassed. The new source is not active until the Gateway compatibility PR is merged and a compatible Gateway release is published. The self-consumer stays pinned to the previous immutable Gateway release during release preparation; the existing post-publication self-pin promotion updates it only after publication is read back.

Consumer Preview replay is a separate, bounded rollout step. It must not be coupled to release discovery and must never auto-Apply. The impact classifier distinguishes destination-managed file changes from changes to the Bootstrap consumer reconciliation engine (`template_update.py` and `adoption_reconciliation.py`). An engine-only release still sets `consumer_update_required=true` and checks out the exact verified source for a bounded full-scope Preview/Apply pass, without inventing destination file changes. Unrelated internal-only changes remain `GATEWAY_INTERNAL_ONLY`.

## Failure and retry semantics

- Missing descriptor: historical release; skip.
- Invalid superseded descriptor-bearing release: skip only when a strictly newer stable release is fully verified; record tag/version/reason in the workflow summary and generated PR.
- Invalid newest descriptor-bearing release, unorderable tag, incomplete pagination, or missing manifest evidence: fail the run without changing active pins.
- Transient API/network failure: fail the run; never reinterpret unavailable evidence as an invalid superseded release.
- Duplicate discovery: no duplicate issue, branch, or PR.
- Out-of-order release: never downgrade the catalog primary.
- Partial branch/PR creation: deterministic retry resumes the exact branch and content.
- Existing open PR: reuse it; merged PR: treat as terminal success.
- Gateway unavailable: Bootstrap release remains published and Gateway stays on its last verified source.

## Acceptance

Tests cover numeric SemVer ordering, strict checksum parsing, immutable provenance, invalid-superseded versus invalid-newest release handling in both reconciliation and consumer Preview, unorderable tags, transient download failures, workflow/PR diagnostics, preservation of old sources, separation from initial adoption, deterministic generation, and retry-safe issue/branch/PR behavior. A live acceptance run must verify a new descriptor, produce one PR, re-run as a no-op, pass the full Gateway PR gate, merge, publish a compatible Gateway release, and independently read back the release before any consumer Preview replay is eligible.


## Additive release-contract classification

The release-impact classifier remains fail-closed, but it distinguishes additive consumer evolution from changes that require a path-bound migration:

- A schema file absent from the baseline is an additive managed-file addition only when the target manifest declares the exact path as `bootstrap-managed`, its `source_path` equals that path, and its manifest SHA-256 equals the verified release-archive digest. A new unmanaged schema, or any modification to an existing schema without a registered migration, remains unsafe.
- An existing schema may gain only explicitly allowlisted optional definitions/properties and migration-enum values. The declared migration base must parse identically to the previous schema. For the `update-policy-v1` migration, the allowed additive enum extensions include `update-policy-v1`, `template-update-three-way-v1`, and `legacy-inspect-preserve-v1`; the one explicit schema replacement is `$defs.repository_administration.properties.desired.properties.delete_branch_on_merge` from `{ "const": true }` to `{ "type": "boolean" }`, allowing a consumer to preserve its false branch-cleanup preference. This exact old/new pair is accepted only at that path under the verified path-bound migration; arbitrary constraint changes remain unsafe.
- A component-compatibility transition that retires an older supported pair requires a registered `gateway-capabilities-v1` or `gateway-capabilities-v2` migration on `.github/agent-capabilities.md`. The migration is accepted only when its `base_source_path` exists in the verified target archive and its SHA-256 equals the manifest-bound `base_sha256`.
- Missing, stale, mismatched, or unrelated migration records do not authorize a compatibility break. Existing negative tests continue to require `INCOMPATIBLE_UNSAFE` for unregistered removals and non-additive schema changes.

This keeps new managed schemas and explicitly registered compatibility transitions deployable without treating arbitrary schema or support-matrix changes as safe.
