# OpenStrategist source collection through Gateway

## Architecture and operator boundary

The source maintainer's only action is a one-time installation of the public, read-only OpenStrategist Collector GitHub App and selection of repositories. Source repositories receive no workflow, secret, collaborator grant, Issue, CLI command, or code change.

The Gateway workflow is the control plane. OpenStrategist owns the Evidence Bundle contract, provisional source-candidate contract, and evidence destination. The source-reader identity and destination-writer identity are separate.

## One-time Gateway configuration

Create the public Collector App using the [OpenStrategist registration guide and manifest](https://github.com/mojtaba-arvin/openstrategist/blob/main/docs/integrations/openstrategist-collector-app.md), then configure it in Gateway:

| Gateway setting | Value |
|---|---|
| Actions variable | `OPENSTRATEGIST_COLLECTOR_APP_ID` |
| Actions secret | `OPENSTRATEGIST_COLLECTOR_APP_PRIVATE_KEY` |

The Collector App must have only read permissions for repository metadata, contents, issues, pull requests, and Actions metadata. Publish the App so external maintainers can install it on selected repositories.

The destination writer reuses the existing Gateway operator App, but mints a short-lived token scoped only to `mojtaba-arvin/openstrategist` with Contents write, Pull requests write, and Checks read. Its credentials remain `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY`; no destination PAT or source-repository secret is required. The Gateway App must have those permissions on the OpenStrategist destination installation.

The source Collector App private key is never used for destination writes. The Gateway operator App is never used to read source repositories.

## External maintainer experience

1. OpenStrategist publishes the Collector App.
2. The maintainer installs it and selects one or more repositories.
3. No additional source-side setup or recurring action is required.
4. Gateway discovers the installation and selected public repositories automatically.

## Automated workflow

Workflow: `.github/workflows/openstrategist-evidence-ingestion.yml`

Orchestrator: `scripts/openstrategist_ingest.py`

Discovery helper: `scripts/openstrategist_collection.py`

Canonical collector source is checked out from a reviewed, immutable OpenStrategist commit. Source-controlled repository code is never executed.

Every six hours, the workflow:
1. Lists active App installations and selected repositories.
2. Excludes suspended installations and anything not explicitly public.
3. Selects a rotating batch of at most 25 repositories to bound API usage and avoid starving later repositories.
4. Mints a separate installation token scoped to exactly one repository ID with read-only permissions.
5. Rechecks immutable repository ID and public visibility immediately before collection.
6. Runs the canonical OpenStrategist collector in single-repository mode; no project-map file is needed.
7. Creates/updates a provisional candidate keyed by immutable repository ID. Attribution remains unknown/unattributed and lifecycle classification remains uncertain.
8. Validates the candidate and Evidence Bundle against their canonical JSON Schemas, then runs OpenStrategist's privacy audit to reject prohibited free-text fields and credential-like values.
9. Writes append-only Evidence Bundles, current candidate manifests, and per-source checkpoints to a branch in OpenStrategist.
10. Opens a destination PR, waits for its checks, and merges only through normal GitHub merge rules. It never writes directly to the destination `main` branch and never bypasses required checks or reviews.
11. Fetches destination `main` and verifies the exact Git blob for every changed bundle, candidate, and checkpoint path before treating the run as accepted.
11. Appends a sanitized run summary to the automatically maintained Gateway Issue Inbox.

Schedules are best-effort, not real-time. A full inventory sweep may require multiple six-hour runs when more than 25 repositories are installed.

## Destination layout

- `data/ingestion/github/<repository-id>/<bundle-id>.json` — append-only Evidence Bundles.
- `data/ingestion/github/checkpoints/<repository-id>.json` — last accepted bundle identity and evidence count.
- `data/source-candidates/github/<repository-id>.json` — current provisional candidate manifest.

GitHub Bundle IDs are deterministic over project identity, normalized evidence IDs, and declared coverage. Identical snapshots reuse the same bundle identity and are not written again; changed evidence or coverage creates a new file. Candidate creation time and first-seen time remain stable across unchanged discoveries.

## Issue Inbox

The workflow creates the single `[OpenStrategist] Collection Inbox` Issue in Gateway on first execution, then appends one sanitized comment per run. It records counts, source IDs/names, coverage gaps, failure codes, and the destination PR/run correlation. It never includes tokens, private keys, raw API errors, source free text, or evidence payloads.

Routine collection and recovery do not require a human-created Issue or workflow dispatch. Transient API failures (HTTP 429, 5xx, and transport failures) receive one bounded immediate retry; remaining failures are retried on later scheduled sweeps.

## Security and privacy invariants

- Public-source-only: private, internal, and unknown-visibility repositories are excluded before collection.
- Source tokens are exact-repository scoped and read-only.
- Destination tokens are exact-destination scoped and separate from source-reader tokens.
- No source-controlled code is executed.
- Payloads exclude source code, Issue/PR bodies and comments, commit messages/patches, user profiles, workflow logs, artifacts, and secrets.
- External metadata is untrusted and minimized before export.
- Bundle persistence is append-only and idempotent by deterministic bundle identity.
- Destination PR checks and repository merge rules remain authoritative.

## Current limitations

- The Collector App must be registered and installed by its owner; GitHub App registration cannot be performed through the repository contents API.
- A live installation owned by an external maintainer has not yet been used for end-to-end acceptance.
- Polling is scheduled, not webhook-driven or real-time.
- The current destination is public, so private source evidence is out of scope.
- The current reconciliation marks suspended installations as suspended, per-installation inventory failures and exact-source access/visibility failures as unavailable, and repositories absent from the active public selected scope as unavailable. It deliberately does not infer whether absence means uninstall, deselection, deletion, privatization, or a permission downgrade. Adaptive rate-limit backoff beyond one bounded retry and live external-maintainer acceptance remain follow-up work.
