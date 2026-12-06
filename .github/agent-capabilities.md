# GitHub agent capabilities and implementation status

## Active ChatGPT GitHub integration

The current integration exposes repository metadata and read/write operations for Issues, branches, repository contents, commits, pull requests, reviews, and selected Actions workflow runs/jobs/logs/artifacts. Agents must discover callable operations at runtime and use the connector directly when supported; the gateway is not a reason to route ordinary API operations through Actions.

Known limitations previously observed for this repository:
- Repository metadata and feature flags: READ AVAILABLE; feature-flag mutation is NOT AVAILABLE through the exposed operations.
- Ruleset inventory: READ AVAILABLE; ruleset mutation is NOT AVAILABLE.
- Main branch metadata: READ AVAILABLE and previously reported protected=false. Detailed classic branch-protection read returned HTTP 403; full classic protection remains UNVERIFIED.
- Actions repository-level default permissions and the separate allow-Actions-to-create/approve-PR settings: NOT AVAILABLE through the exposed operations.
- Workflow files and exact workflow runs/jobs/logs: READ AVAILABLE.
- Direct shell/Git checkout/local test execution in the ChatGPT connector: NOT AVAILABLE. GitHub-hosted Actions workflows can provide ephemeral execution when enabled and correctly authorized.

## Gateway implementation status

Implemented in this repository:
- Strict command v1 parser and JSON Schema.
- Immutable numeric actor ID comparison and default-deny actor/repository/operation policy.
- Operation-specific payload validation and size bounds.
- P0-P3 priority selection with aging, state transition validation, lease-expiry detection, and deterministic idempotency markers.
- Hard-coded allowlisted GitHub REST executor.
- Reusable workflow for validated API operations, pinned to an explicit immutable gateway commit.
- Target task workflow template with no central credentials.
- Unit tests for the pure command/policy/scheduler primitives.

Not yet implemented end-to-end:
- Private commands inbox ingress and structured Issue parser.
- Durable GitHub Issue-backed queue/claim adapter and serialized scheduler orchestration.
- Central App token minting and exact per-repository permission scoping in commands.
- Persistent idempotency ledger/read-after-write recovery around every mutation.
- Audit state/result publisher and stale-run reconciler.
- Target repository dispatch provisioning and run-result callback.
- Live integration tests against a disposable test repository.

Do not describe the gateway as operational until the missing private-control-plane pieces and live acceptance tests are complete.

## Custom GitHub App

The owner previously confirmed App ID 6081322 is installed for mojtaba-arvin with All repositories selected. This is OWNER_CONFIRMED, not a live verification of private-key availability, token minting, or effective permissions.

- App registration/installation/scope: OWNER_CONFIRMED
- Private key available as a secret in the private control repository: UNVERIFIED
- Least-privilege installation token minted for a target repo: UNVERIFIED
- Central caller workflow wired to this gateway reusable workflow: NOT_CONNECTED
- Runtime token injection: UNVERIFIED

Never request per-repository PATs or expose App private keys/installation tokens. The App installation alone does not grant this connector new permissions.

## Safety rules

1. Use the active GitHub connector for supported API operations.
2. Use GitHub-hosted Actions only for operations that need a workflow execution context, Git, shell, build, or tests.
3. Keep the inbox, trusted actor IDs, repository allowlists, and App private key in the private commands repository.
4. Never treat a public comment as authorization; compare immutable numeric GitHub actor IDs.
5. Never pass the central App token into a target workflow or untrusted code.
6. Never bypass rulesets, branch protection, required checks, environment approvals, or repository policy.
