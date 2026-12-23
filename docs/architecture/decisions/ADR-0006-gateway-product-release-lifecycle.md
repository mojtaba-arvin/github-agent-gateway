# ADR-0006: Gateway product release lifecycle

- **Status:** Accepted
- **Date:** 2026-12-12
- **Decision owners:** Gateway maintainers
- **Scope:** The Gateway repository's own product/control-plane releases. This ADR does not define the GH-008 operation's behavior for creating Releases in target repositories, nor the separate opt-in Python/PyPI publication workflow.

## Context

Git tags identify source revisions, but a tag alone does not provide consumers with a curated account of product changes, compatibility impact, security fixes, upgrade guidance, or a clear indication that a version is intended for use.

GitHub Agent Gateway is a reusable, self-hosted execution boundary used by repository operators and AI-powered tool builders. Consumers need to understand which product contract they are adopting, what changed since the previous release, which capabilities are live-verified versus pending acceptance, and whether an upgrade changes protocol or configuration behavior.

The repository already has a root `VERSION`, a human-readable capability catalog, a machine-readable capability contract, protocol documentation, and GitHub-native CI. The current development version is recorded in `VERSION`; development identifiers must not be mistaken for published stable releases.

## Decision

1. **Publish deliberate GitHub Releases.** A release is a curated, user-facing statement that a specific immutable source revision is an intentional product version. Not every Git tag is a release.
2. **Use Semantic Versioning for published product versions.** Stable versions use `MAJOR.MINOR.PATCH`. Prereleases use SemVer prerelease identifiers such as `-rc.1`. Existing `-dev.N` identifiers remain development build identifiers and are not publishable releases under this policy.
3. **Keep one canonical version source.** The root `VERSION` file is the version declared by a candidate release. A selected release tag must match it exactly after removing the leading `v`.
4. **Maintain a user-facing changelog.** `CHANGELOG.md` records meaningful changes under `Unreleased` and versioned headings. Entries explain user-visible capability, compatibility, security, or operational impact; commit history alone is not the changelog.
5. **Treat contracts as part of the product.** Release notes link to the capability catalog, machine-readable contract, protocol, and relevant operator/agent documentation. Code presence must not be described as generally available when the capability evidence status says acceptance is pending.
6. **Automate repeatable checks with GitHub-native infrastructure.** An explicitly dispatched workflow validates the selected existing tag, `VERSION`, changelog entry, full repository test suite, capability catalog, and workflow templates before creating the GitHub Release. It requires an active `v*` tag ruleset that blocks tag updates and deletion, verifies the tag exists, and never creates or moves a tag. It uses the repository-scoped `GITHUB_TOKEN` with the minimum `contents: write` permission needed to create a Release. No PAT, App private key, external service, or new credential is introduced.
7. **Separate software completion from publication.** Merging release-policy implementation does not publish a version. A maintainer deliberately selects and dispatches a candidate tag after its source revision and release notes are ready. Historical tags are not retroactively converted into Releases by automation.
8. **Treat the self-consumer pin as a release invariant.** The locator, Skill lock, and bootstrap desired-state manifest must carry the same immutable SHA and version; the referenced commit's VERSION must equal the lock version, and the pin must be an ancestor of (but not equal to) the release target. A release commit cannot pin itself because the pin update changes the commit SHA. Each release therefore validates the prior published pin before publication, then promotes both fields to the new tag target in a deterministic post-publication PR. The PR uses a narrowly scoped App token, normal branch governance, and idempotent retry/reopen behavior. The next release is blocked until the promotion is merged. The release manifest records the validated prior pin.

## Compatibility and change classification

- **PATCH:** backward-compatible bug fixes, documentation corrections, and security fixes that do not change a public contract.
- **MINOR:** backward-compatible capabilities, operation additions, or protocol extensions with safe defaults.
- **MAJOR:** incompatible changes to supported request/response contracts, operation semantics, configuration, permissions, or documented consumer behavior that require migration.
- **Prerelease:** candidates that are not yet declared stable. A prerelease must be visibly marked as such in the GitHub Release.
- **Development build:** `0.1.0-dev.N` and similar development identifiers are not stable releases and are not published by the product release workflow.

A capability's evidence status remains authoritative. A Release does not upgrade a capability from pending acceptance to live verified.

## Consequences

### Positive

- Consumers can identify a supported version and inspect a curated change history.
- Compatibility and security impact become reviewable before adoption.
- Release creation becomes repeatable and auditable without adding an external runtime or credential.
- Existing development tags and repository history remain intact.

### Constraints

- Maintainers must keep `VERSION` and `CHANGELOG.md` accurate for a release candidate.
- A release workflow can verify repository evidence, but it cannot prove that every consumer fork has correctly configured its own App, permissions, installation, or target access.
- The self-consumer pin promotion is a separate PR after publication; it must not write directly to the default branch or mutate an immutable tag.
- Actual publication remains an explicit maintainer action.

## Non-goals

- Publishing every tag.
- Retroactive publication of historical tags.
- Independent SemVer streams for every Gateway operation.
- Replacing the capability catalog, protocol specifications, or the separate Python/PyPI release process.
- Treating GitHub Releases as a substitute for tests, live capability evidence, or target-specific qualification.

## Verification

The policy is enforced by the release validator, immutable self-pin validator, promotion CLI, focused unit tests, the repository test suite, and the manual-dispatch release workflow. The workflow must validate the exact selected tag revision and prior self-pin, create no Release when pre-publication validation fails, and create/reuse a normal self-pin promotion PR after publication.
