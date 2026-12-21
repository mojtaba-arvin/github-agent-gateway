# Changelog


All notable user-facing changes to GitHub Agent Gateway are documented here. Entries describe product impact and compatibility, not merely commit history.

The format follows the categories in the [Gateway product release policy](docs/product/release-policy.md).

## [Unreleased]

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
