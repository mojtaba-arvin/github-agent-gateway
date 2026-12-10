# OpenStrategist source collection through Gateway

## Status

The first implementation slice discovers public repositories installed on the dedicated OpenStrategist Collector GitHub App. It is not yet a complete evidence collection or persistence pipeline.

Workflow: `.github/workflows/openstrategist-source-discovery.yml`

Implementation: `scripts/openstrategist_collection.py`

Tests: `tests/test_openstrategist_collection.py` and `tests/test_openstrategist_collection_workflow.py`

## Operator configuration

The operator configures a dedicated GitHub App for OpenStrategist source collection and installs it on selected source repositories. The App must request read-only permissions only:

| Permission | Purpose |
|---|---|
| Metadata: read | Repository identity and installation repository listing |
| Contents: read | Commit and release metadata |
| Issues: read | Issue metadata |
| Pull requests: read | Pull request metadata |
| Actions: read | Workflow run metadata |

The App must not request Contents, Issues, Pull requests, Actions, or Administration write permissions.

Store the App ID as the Gateway repository Actions variable `OPENSTRATEGIST_COLLECTOR_APP_ID` and its private key as the Gateway repository Actions secret `OPENSTRATEGIST_COLLECTOR_APP_PRIVATE_KEY`. These values belong only in the operator-controlled Gateway repository. Never put them in a source repository, request Issue, artifact, or log.

The existing Gateway operator App remains a separate identity. It is not the read-only source Collector App. Destination writes, when implemented, must use a separate token scoped only to the OpenStrategist evidence destination.

## External maintainer experience

1. OpenStrategist publishes the Collector GitHub App.
2. The maintainer installs it and selects one or more repositories.
3. No workflow, secret, Issue, CLI, URL form, collaborator role, or code change is required in the source repository.
4. Gateway discovers the installation and selected repositories on its scheduled run.

App installation is the only required source-owner action. Routine collection must not require a human-created Gateway Issue.

## Current discovery behavior

- Runs on a best-effort 15-minute schedule; there is no manual trigger. Retries and recovery are handled by later scheduled reconciliation.
- Lists installations using a short-lived GitHub App JWT.
- Skips suspended installations.
- Lists only repositories selected by each installation.
- Excludes private, internal, and unknown-visibility repositories before including them in the inventory.
- Mints read-only installation tokens for discovery.
- Writes a short-lived inventory artifact with one-day retention.
- Does not write to source repositories.
- Does not collect evidence or persist Evidence Bundles yet.

The workflow is not a real-time event receiver. GitHub Actions does not expose an inbound webhook endpoint. Do not describe this scheduled inventory as webhook delivery or real-time collection.

## Next implementation stages

1. Turn each eligible public repository inventory entry into a bounded collection job using the canonical OpenStrategist Collector.
2. Mint exact-source, read-only installation tokens and enforce public visibility again immediately before collection.
3. Validate each Evidence Bundle against the canonical schema.
4. Persist bundles using a separate destination-writer token restricted to the OpenStrategist repository and approved evidence paths.
5. Add idempotent run/resource identity, append-only persistence, checkpoints, retries, and periodic reconciliation.
6. Verify uninstall, suspension, repository deselection, permission downgrade, and API failure behavior with a live test installation.

## Security and privacy

The current OpenStrategist repository is public. This implementation therefore accepts public source metadata only. Private sources are out of scope until a private evidence destination and its authorization, retention, deletion, and tenant-isolation controls are approved.

All source metadata is untrusted. Never execute source-controlled code. Never log tokens, App private keys, authorization headers, raw private payloads, or unfiltered external Issue/PR text.
