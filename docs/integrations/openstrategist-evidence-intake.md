# OpenStrategist source collection through the existing Gateway App

## Architecture and identity

The self-owned OpenStrategist portfolio uses the existing **Gateway GitHub App** already installed on the operator's repositories. There is no separate OpenStrategist Collector App, no second App registration, and no collector-specific App credential.

Both source reads and destination writes use the same App identity:

| Purpose | Credential | Token scope |
|---|---|---|
| Installation inventory and source reads | `GATEWAY_APP_ID` + `GATEWAY_APP_PRIVATE_KEY` | One source repository at a time; read-only permissions |
| Destination persistence | The same Gateway App credentials | Only `mojtaba-arvin/openstrategist`; Contents write, Pull requests write, Checks read |
| Gateway Issue Inbox | The same Gateway App credentials | Only `github-agent-gateway`; Issues write |

The App registration and installation must grant the union of permissions required by these operations, including Checks read. Each installation token is still minted with a narrower operation-specific permission set and exact repository scope. Source tokens are never reused for destination writes, and the destination writer token is never used to read source repositories. No PAT, second App, or source-repository secret is involved.

The workflow previously used `OPENSTRATEGIST_COLLECTOR_APP_ID` and `OPENSTRATEGIST_COLLECTOR_APP_PRIVATE_KEY`. Those variables pointed to a different App ID (6145197), which had no matching source installations. That caused the inventory to discover zero repositories and mark the existing 20 candidates unavailable. The workflow now uses the existing Gateway App ID (6081322) and its existing private-key secret instead.

## Workflows and implementation

- Source installation discovery: `.github/workflows/openstrategist-source-discovery.yml`
- Scheduled evidence ingestion: `.github/workflows/openstrategist-evidence-ingestion.yml`
- Installation inventory: `scripts/openstrategist_collection.py`
- Bounded collection and delivery: `scripts/openstrategist_ingest.py`

The canonical collector implementation is checked out from a reviewed immutable OpenStrategist commit. Source-controlled repository code is never executed.

The scheduled ingestion workflow:

1. Lists installations of the existing Gateway App and their selected repositories.
2. Excludes suspended installations, private/internal repositories, archived repositories, forks, repositories without a valid push timestamp, and repositories whose last push is older than 14 days.
3. Selects a rotating batch of at most 25 repositories.
4. Mints an exact-repository installation token with read-only permissions, including Checks read.
5. Rechecks immutable repository ID, public visibility, non-archived/non-fork state, and the activity window immediately before collection.
6. Runs the canonical OpenStrategist collector in single-repository mode.
7. Validates candidate and Evidence Bundle schemas and runs the privacy audit.
8. Delivers bundles, candidates, and checkpoints through a normal PR to OpenStrategist.
9. Waits for the destination policy gate, merges only through normal GitHub rules, and verifies the exact changed blobs on destination `main`.
10. Publishes a sanitized run summary to the Gateway Issue Inbox.

The accepted change on OpenStrategist `main` triggers its own evidence-processing workflow. OpenStrategist owns full-corpus validation, deterministic projections, strategic protocols, assessments, and product outputs; Gateway owns bounded GitHub source reads, delivery, and operational audit.

## Source eligibility and privacy

- Only public, non-fork, non-archived repositories pushed within the previous 14 days are eligible.
- Source tokens are scoped to one immutable repository ID and request read-only permissions.
- No source code, Issue/PR bodies or comments, commit messages/patches, profiles, workflow logs, artifacts, or secrets are exported.
- External metadata is treated as untrusted and minimized.
- Evidence Bundle persistence is append-only and idempotent by deterministic bundle identity.
- Destination PR checks and repository merge rules remain authoritative.
- Tokens, private keys, and App JWTs never enter destination files, Issues, artifacts, or logs.

## Destination layout

- `data/ingestion/github/<repository-id>/<bundle-id>.json` — append-only Evidence Bundles.
- `data/ingestion/github/checkpoints/<repository-id>.json` — last accepted bundle identity and evidence count.
- `data/source-candidates/github/<repository-id>.json` — current provisional candidate manifest.

## Operator-owned portfolio inventory

The separate owner-portfolio discovery operation also uses the existing Gateway App. GH-023 (`rest.installation.repositories.list`) mints an installation-wide token with `metadata:read` only because GitHub's `GET /installation/repositories` endpoint is installation-scoped. The operation authenticates the Issue actor, verifies the exact owner identity, filters to explicitly public repositories, and paginates the installation inventory to completion. Private/internal and unknown-visibility records are never emitted.

This inventory path is separate from evidence ingestion, but it does not require or imply a second GitHub App.

## Current limitations

- The current ingestion scope is the repositories selected in installations of the operator's existing Gateway App; it is not a public third-party installation product.
- Polling is scheduled, not webhook-driven or real-time.
- The current destination is public, so private source evidence is out of scope.
- Full-corpus strategic processing remains owned by OpenStrategist and is not executed inside Gateway.
