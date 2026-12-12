# Changelog

All notable user-facing changes to GitHub Agent Gateway are documented here. Entries describe product impact and compatibility, not merely commit history.

The format follows the categories in the [Gateway product release policy](docs/product/release-policy.md).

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
