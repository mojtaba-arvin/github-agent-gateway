# OpenStrategist exact evidence collection through the Gateway App

## Authorization and scope

OpenStrategist evidence collection uses the existing **Gateway GitHub App**. It is not a scheduled portfolio crawler and it does not write evidence into OpenStrategist.

The workflow `.github/workflows/openstrategist-evidence-ingestion.yml` accepts only a Gateway-dispatched `workflow_dispatch` with:
- a non-empty Gateway request ID and originating Gateway Issue number;
- the trusted requester identity matching the owner recorded in `data/projects/collector-map.json`;
- exact source repository IDs equal to the reviewed collector map;
- the approved one-page-per-endpoint limit.

The workflow rejects direct user dispatches, empty or non-allowlisted repository selections, and any page limit other than one. The scheduled trigger and batch-discovery path are disabled. The Gateway preflight remains authoritative for the current Decision Record and measurement-contract window.

The current owner-approved Decision Record permits only bounded, read-only evidence collection with persistence disabled. This workflow therefore has no destination writer token, destination PR creation, automatic merge, or direct write to OpenStrategist. Any future persistence capability requires a separate owner-approved Decision Record and a new exact Gateway preflight; it is not enabled by this workflow.

## Credentials

| Purpose | Credential | Permission |
|---|---|---|
| Source repository collection | Existing Gateway App installation token | Read-only and scoped to the exact allowlisted repository |
| OpenStrategist collector-map/checkpoint read | Same Gateway App | Contents read only, repository `mojtaba-arvin/openstrategist` |
| Gateway request summary | Same Gateway App | Issues write only, Gateway repository |

No PAT, second App registration, source-repository secret, destination writer token, or source-code execution is used. The reviewed collector implementation is checked out from an immutable OpenStrategist commit.

## Collection and artifacts

1. Gateway dispatches the workflow with the request ID, originating Issue, trusted requester identity, and exact repository IDs.
2. The workflow validates those values against the reviewed collector map before source collection.
3. The Gateway App inventories only the bounded installation metadata needed to resolve the exact repository IDs. Installation repositories are listed in 50-repository pages with a separate 20-page hard cap (up to 1,000 installed repositories); this inventory limit is independent of evidence endpoint limits.
4. The canonical collector reads only the exact allowlisted repository and caps every source evidence endpoint at one page.
5. Candidate and Evidence Bundle schemas are validated and the privacy audit runs before artifact publication.
6. The workflow uploads short-lived evidence diagnostics and a sanitized per-repository `api-usage.json` artifact, then publishes a sanitized run summary to the Gateway Issue Inbox.

The sanitized per-repository API-usage artifact is retained for seven days for operational verification. The evidence diagnostic artifact is short-lived. These artifacts are not committed to OpenStrategist and do not authorize a decision, repository mutation, or downstream execution.

## Privacy and integrity

- Only public repositories listed in the reviewed collector map are eligible.
- Source tokens are scoped to one immutable repository ID and read-only permissions.
- No source code, Issue/PR bodies or comments, commit messages/patches, profiles, workflow logs, source-repository artifacts, or secrets are exported.
- External metadata is treated as untrusted and minimized.
- Evidence identity and provenance remain deterministic; missing or unavailable source objects are reported as unavailable rather than fabricated.
- Tokens, private keys, and App JWTs never enter repository files, Issues, artifacts, or logs.

## Operator-owned portfolio inventory

The separate owner-portfolio discovery operation remains a read-only inventory path. GH-023 (`rest.installation.repositories.list`) uses the existing Gateway App with `metadata:read` because GitHub's installation-repositories endpoint is installation-scoped. It authenticates the Issue actor, verifies the exact owner identity, emits only explicitly public repositories, and paginates the installation inventory. Private/internal and unknown-visibility records are never emitted.

This inventory path is separate from evidence ingestion. It does not authorize evidence collection, destination persistence, or any downstream project execution.

## Current limitations

- Collection is explicitly dispatched through Gateway; there is no scheduled evidence-ingestion run.
- The approved scope is the exact repository IDs in the collector map. Source evidence endpoints remain limited to one page each; installation inventory uses the separate 50-repository/20-page cap.
- The 120-request hourly budget includes installation inventory and source collection requests; the Gateway guard remains fail-closed.
- Destination persistence is disabled. A future write path requires a new owner-approved decision and a separate Gateway preflight.
- Full-corpus strategic processing and decision proposals remain owned by OpenStrategist, not Gateway.
