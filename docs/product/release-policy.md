## Current distribution model

Gateway v0.1.2 is a source-first GitHub App/workflow product. The canonical deliverable is the repository at the immutable version tag plus the GitHub Release notes and GitHub-generated source archives. No Python package, OCI image, executable, or separately built binary is declared for this release. The tag-bound workflow emits exactly one machine-readable provenance manifest (\`gateway-release-manifest.json\`) as the sole workflow-generated Release asset. Zero manually uploaded assets are expected; do not attach binaries, packages, or unrelated artifacts. If a future version introduces a binary/package/container deliverable, add its build, digest, provenance, and destination contract before publication.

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
2. Set root `VERSION` to the intended stable or prerelease version.
3. Move the relevant entries from `Unreleased` to a dated version heading in `CHANGELOG.md`.
4. Merge the reviewed release-candidate changes through the normal PR process.
5. Verify an active tag ruleset covers `v*` and blocks tag updates and deletion.
6. Submit one GH-008 `rest.releases.publish_from_workflow` request with the exact target SHA, tag message, release notes, workflow path, and artifact name. This operation creates the immutable annotated tag; never move or overwrite an existing tag.
7. The tag-push triggers the **Gateway Product Release** workflow. It verifies the exact tag target, VERSION and dated changelog section, runs the full unit suite, and uploads the single `gateway-product-release` workflow artifact containing `gateway-release-manifest.json`.
8. GH-008 inventories the exact workflow run and artifact, creates the GitHub Release, uploads the generated manifest, verifies its remote SHA-256 digest, and publishes the Release.
9. Verify the Release URL, immutable tag target, prerelease flag, published notes, and manifest asset digest.

The workflow does not create tags or Releases itself. GH-008 owns the tag-to-Release transaction. A failed validation prevents Release publication; the immutable tag is never moved or overwritten.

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
