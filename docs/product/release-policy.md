## Current distribution model

Gateway v0.8.3 is a source-first GitHub App/workflow product. The canonical deliverable is the repository at the immutable version tag plus the GitHub Release notes and GitHub-generated source archives. No Python package, OCI image, executable, or separately built binary is declared for this release. The workflow-generated `gateway-release-manifest.json` is the sole workflow-produced Release asset; it binds the immutable tag target, release-notes digest, changelog digest, full-suite validation status, and exact workflow run identity. No manually uploaded assets are expected; do not invent or attach unrelated artifacts. If a future version introduces a binary/package/container deliverable, add its build, digest, provenance, and destination contract before publication.

# Gateway product release policy

This policy governs releases of the **GitHub Agent Gateway product repository itself**. It is separate from:

- **GH-008:** the Gateway capability that creates or manages Releases in target repositories.
- **Python/PyPI publication:** the optional, separately gated package publication process described in [the maintainer guide](../maintainers/python-pypi-release.md).

The rationale and trade-offs are recorded in [ADR-0006](../architecture/decisions/ADR-0006-gateway-product-release-lifecycle.md).

## What a Gateway Release means

A Git tag identifies a source revision. A GitHub Release additionally tells consumers that maintainers intend that exact revision to be adopted as a product version and provides curated notes about its changes, compatibility, security, and upgrade impact.

A tag is not automatically a Release. Development, automation, and internal qualification tags may remain tags without being presented as supported product releases.

## Version format

The root `VERSION` file is the single source of truth for a release candidate.

- Stable: `MAJOR.MINOR.PATCH`, published with tag `vMAJOR.MINOR.PATCH`.
- Prerelease: SemVer prerelease, for example `1.2.0-rc.1`, published with tag `v1.2.0-rc.1` and marked as a GitHub prerelease.
- Development: `MAJOR.MINOR.PATCH-dev.N` (for example the repository's existing development series) is not a publishable product release.

The release workflow requires the selected tag to equal `v` + the exact root `VERSION` value. It does not infer a version from commit messages or rewrite tags.

## SemVer compatibility rules

| Change | Version increment |
|---|---|
| Backward-compatible bug fix, documentation correction, or compatible security fix | PATCH |
| Backward-compatible capability or protocol extension | MINOR |
| Breaking change to a supported protocol, request/response schema, operation behavior, configuration, permission contract, or documented consumer behavior | MAJOR |
| Candidate not yet declared stable | Prerelease identifier, such as `-rc.1` |

A change is breaking when a conforming consumer may need to change its configuration, request payload, parsing, permissions, or integration behavior to continue working. A breaking change must be called out explicitly and include migration guidance.

This version describes the Gateway product/control-plane contract as a whole. Individual operation identifiers and protocol schema versions remain governed by their own compatibility contracts; they do not receive independent SemVer release streams.

## Changelog contract

`CHANGELOG.md` is the canonical human-readable history.

- Every user-visible change is recorded under `[Unreleased]` before release.
- Entries describe impact and affected consumers, not just implementation activity or commit subjects.
- Use only relevant categories: Added, Changed, Fixed, Security, Deprecated, Removed, and Breaking Changes.
- Security entries must not disclose exploit details or sensitive operational data.
- A release heading uses the exact version from `VERSION` and includes its release date.
- Before publication, move the intended entries from Unreleased under the version heading and leave a fresh Unreleased section.
- If a category has no changes, omit it rather than adding empty headings.

## Release procedure

1. Review the intended source revision and ensure all required CI checks pass on that exact commit.
2. Set root `VERSION` to the intended stable or prerelease version and update the distributed target Skill template version.
3. Keep the self-consumer tuple (`gateway_ref`, source ref, Skill lock version, `gateway_skill_version`, and bootstrap current/desired self-pin versions) unchanged at the last published Release. Do not pre-bump the self-consumer lock: its version must continue to match the `VERSION` file at the immutable commit currently referenced by `gateway_ref`.
4. Move the relevant entries from `Unreleased` to a dated version heading in `CHANGELOG.md`.
5. Merge the reviewed release-candidate changes through the normal PR process.
6. Verify an active tag ruleset covers `v*` and blocks tag updates and deletion. Then create or verify the `vVERSION` tag at the exact intended commit; never move or overwrite an existing tag. The workflow requires an existing tag and does not create or move one.
   After a new tag ref is created, the Gateway performs bounded read-only polling of that exact ref and annotated tag object for transient 404 visibility delays. It never repeats tag-object or ref creation during polling. Persistent read-back failure remains unconfirmed and must be reconciled from read-only evidence before any retry.
7. From the default branch, explicitly dispatch the **Gateway Product Release** workflow with that tag.
8. The workflow checks out the selected tag, verifies tag/version/changelog consistency, validates the immutable self-consumer pin against the exact release target, runs the full unit suite, and creates the GitHub Release only after every check passes.
9. After publication, the workflow creates or reuses a deterministic normal PR that advances the self-consumer locator, Skill lock, and bootstrap desired-state pin to the exact published tag target SHA and version. It never writes directly to the default branch. Auto-merge is requested through GitHub's normal PR governance; if it cannot be enabled or the PR remains open, the next release preflight blocks until the pin promotion is merged.
10. Verify the Release URL, tag target, prerelease flag, published notes, provenance manifest, and self-consumer promotion PR/merge state.

The workflow is not a tag-push trigger. Existing tags do not cause retroactive publication. A failed validation creates no Release.

## Immutable self-consumer pin lifecycle

The Gateway consumes its own Skill through .github/agent-gateway.json and .github/agent-gateway-skill.json; bootstrap-manifest.json also records the desired Gateway source. These records form one atomic version tuple:

- gateway_ref and source.ref must be the same full 40-character commit SHA.
- gateway_skill_version, the Skill lock version, bootstrap-manifest gateway.skill_version, and desired component version must be identical.
- bootstrap-manifest gateway.commit and desired component commit must match gateway_ref.
- The referenced commit's root VERSION must equal the lock version, and the canonical Skill must exist at that commit.
- For a release candidate, the pinned source commit must equal the latest previously published Release target, be an ancestor of the new release target, and must not equal the new release target.

A release commit cannot contain its own SHA: changing gateway_ref changes the commit SHA again. Therefore, a release candidate intentionally carries the previously published immutable source pin. The tag-bound workflow validates that prior pin and records it in the provenance manifest. After the new Release is published, the workflow promotes all three current-state records to the exact tag target SHA and new version through a deterministic Issue-linked PR. The workflow creates or reuses a release-specific tracking Issue, names the branch according to the repository's issue-linked branch policy, and closes the Issue when the PR merges. This is a separate post-publication commit and avoids self-reference.

The preflight resolves the latest previously published Release and requires an exact SHA match; merely having a valid older pin is insufficient. This makes an unmerged promotion a hard blocker for the next release. The promotion is idempotent by release version: retries reuse the same branch/PR, already-merged promotions are recognized, and closed-unmerged promotions are reopened rather than silently ignored. The promotion token is limited to repository Contents and Pull Requests writes. Branch protection and required checks remain authoritative; no direct default-branch write, tag movement, PAT, or new credential is used. A later release cannot pass its self-pin preflight while the previous promotion remains stale or incomplete.

The distributed target templates retain their generated placeholders. Bootstrap's child installation contract fills target-specific immutable pins; the product self-consumer promotion does not rewrite those templates.

## Consumer upgrade guidance

Before upgrading, consumers should:

1. Read the release notes and all Breaking Changes / Deprecated sections.
2. Compare the release's capability catalog and machine-readable contract with their currently qualified version.
3. Review changes to required App permissions, supported operation schemas, and protocol behavior.
4. Follow any migration steps before updating their pinned Gateway source.
5. Re-run the first-safe-request and target-specific qualification procedure for their own App installation when the release changes relevant execution or permission behavior.

A release does not transfer live acceptance evidence from the maintainer's App to a consumer's fork. Each operator remains responsible for their own App, installation, trusted actor policy, and target access.

## Rollback and support

- Prefer reverting to a previously published immutable release tag/commit when an upgrade causes a regression.
- Never move an existing release tag to a different commit.
- If a release is withdrawn or superseded, preserve its historical record and publish a corrective release with explicit notes.
- No support window or compatibility guarantee beyond the documented SemVer contract is implied unless a later policy explicitly defines one.

## Release boundary

Software completion and release publication are separate. Passing CI and merging this policy does not publish a release. Publication requires an explicit maintainer-selected tag and a successful release workflow.
