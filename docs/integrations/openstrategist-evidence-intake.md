# OpenStrategist source collection through Gateway

## Architecture and operator boundary

The source maintainer's only action is a one-time installation of the public, read-only OpenStrategist Collector GitHub App and selection of repositories. Source repositories receive no workflow, secret, collaborator grant, Issue, CLI command, or code change.

Gateway is the trusted GitHub intake plane: it owns Collector App credentials, installation discovery, source eligibility, exact-scope read-only tokens, bounded source API reads, destination PR delivery/read-back verification, and sanitized operational audit. OpenStrategist owns the canonical Evidence Bundle and source-candidate contracts, evidence destination, full-corpus processing, deterministic projections, strategic protocols, assessments, and product outputs. The source-reader identity and destination-writer identity are separate. See [OpenStrategist ADR-0009](https://github.com/mojtaba-arvin/openstrategist/blob/main/docs/architecture/decisions/ADR-0009-openstrategist-processing-ownership.md).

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
2. Excludes suspended installations, private/internal repositories, archived repositories, forks, repositories without a valid push timestamp, and repositories whose last push is older than 14 days.
3. Selects a rotating batch of at most 25 repositories to bound API usage and avoid starving later repositories.
4. Mints a separate installation token scoped to exactly one repository ID with read-only permissions.
5. Rechecks immutable repository ID, public visibility, non-archived/non-fork state, and the 14-day activity window immediately before collection.
6. Runs the canonical OpenStrategist collector in single-repository mode; no project-map file is needed.
7. Creates/updates a provisional candidate keyed by immutable repository ID. Attribution remains unknown/unattributed and lifecycle classification remains uncertain.
8. Performs intake-level schema and privacy checks before delivery; OpenStrategist repeats full-corpus schema/privacy validation after the destination PR is accepted.
9. Writes append-only Evidence Bundles, current candidate manifests, and per-source checkpoints to a branch in OpenStrategist.
10. Opens a destination PR, waits for its checks, and merges only through normal GitHub merge rules. It never writes directly to the destination `main` branch and never bypasses required checks or reviews.
11. Fetches destination `main` and verifies the exact Git blob for every changed bundle, candidate, and checkpoint path before treating the run as accepted.
12. Appends a sanitized run summary to the automatically maintained Gateway Issue Inbox.
13. The accepted change on OpenStrategist `main` triggers `.github/workflows/openstrategist-evidence-processing.yml`, which runs full-corpus validation and deterministic projection in the product repository.

Gateway remains more than a generic proxy: it performs the bounded source API reads because it is the only holder of the Collector App private key. It does not execute downstream strategic/product processing. OpenStrategist owns that processing after evidence is accepted. No token is passed to OpenStrategist through workflow inputs, Issues, artifacts, or logs.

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
- Activity policy: only non-fork, non-archived public repositories pushed within the previous 14 days are eligible.
- Source tokens are exact-repository scoped and read-only.
- Destination tokens are exact-destination scoped and separate from source-reader tokens.
- No source-controlled code is executed.
- Payloads exclude source code, Issue/PR bodies and comments, commit messages/patches, user profiles, workflow logs, artifacts, and secrets.
- External metadata is untrusted and minimized before export.
- Bundle persistence is append-only and idempotent by deterministic bundle identity.
- Destination PR checks and repository merge rules remain authoritative.

## Operator-owned public portfolio inventory (separate from Collector App intake)

The self-owned OpenStrategist pilot uses the Gateway operator App, not the external Collector App described above. Capability GH-023 (`rest.installation.repositories.list`) mints a short-lived installation-wide token with `metadata:read` only, because GitHub's `GET /installation/repositories` endpoint is installation-scoped. The token exists only inside the protected Gateway workflow. The operation re-fetches the Gateway Issue to authenticate the actor, requires the requested personal owner ID/login to match that actor, verifies the exact public OpenStrategist target is owned by that actor and belongs to the same installation, and paginates the installation inventory to completion.

Before any result, comment, artifact, or log is constructed, the Gateway filters in memory to repositories with an exact owner ID/login match and explicit `public` visibility. Private/internal and unknown-visibility records, identifiers, names, raw payloads, and counts are not emitted. The result contains only public owner repository IDs/locators, default branch, archived/disabled state, observation time, and non-secret installation identity. All other Gateway API operations continue using exact single-repository tokens.

The scheduled workflow `.github/workflows/openstrategist-owner-portfolio-discovery.yml` uses the protected owner configuration in `.github/openstrategist-portfolio.json`, runs daily, checks out the public OpenStrategist processor at an immutable run-time SHA, and feeds the sanitized snapshot into `scripts/portfolio.py`. It writes the manifest and append-only observation into a managed topic branch in `mojtaba-arvin/openstrategist`, opens or updates one normal PR, waits for the destination policy gate, and verifies the exact remote branch SHA and changed Git blobs. It never writes directly to `main`. The OpenStrategist policy currently disables automatic merging, so this workflow does not merge the PR.

This operator-owned inventory path is not the Collector App onboarding path. It does not enumerate repositories selected by external maintainers, does not use Collector App credentials, and does not change any source repository.
## Current limitations

- The Collector App must be registered and installed by its owner; GitHub App registration cannot be performed through the repository contents API.
- A live installation owned by an external maintainer has not yet been used for end-to-end acceptance.
- Polling is scheduled, not webhook-driven or real-time.
- The current destination is public, so private source evidence is out of scope.
- OpenStrategist processing currently publishes a deterministic ingestion inventory projection as a short-lived workflow artifact; strategic protocol automation remains limited to protocols that have an implemented runner.
- Moving source API reads out of Gateway requires a separately approved authenticated token broker; no token broker is currently deployed.
- The current reconciliation marks suspended installations as suspended, per-installation inventory failures and exact-source access/visibility failures as unavailable, and repositories absent from the active public selected scope as unavailable. It deliberately does not infer whether absence means uninstall, deselection, deletion, privatization, or a permission downgrade. Adaptive rate-limit backoff beyond one bounded retry and live external-maintainer acceptance remain follow-up work.

The schedule is intentionally separate from the public Inbox request path: it executes only from protected Gateway `main` using the pinned owner configuration, and it records the processor SHA and inventory observation ID in the destination PR. The GH-023 Inbox operation remains available for an authenticated one-off qualification/read request.
