# GitHub agent capabilities

## Active integration

The current ChatGPT GitHub integration exposes repository metadata and read/write operations for Issues, branches, repository contents, commits, pull requests, reviews, and selected Actions workflow runs/jobs/logs/artifacts. Agents should discover the actual callable GitHub operations at runtime and use them directly when available.

Known integration gaps for this repository bootstrap:
- Repository metadata and feature flags: READ AVAILABLE. Current live state reports Discussions disabled; repository feature-flag mutation is NOT AVAILABLE through the exposed operations.
- Ruleset inventory: READ AVAILABLE; the current repository ruleset list is empty. Ruleset mutation is NOT AVAILABLE.
- Main branch metadata: READ AVAILABLE and currently reports `protected=false`. Detailed classic branch-protection read returns HTTP 403 (`Resource not accessible by integration`); full classic protection details remain UNVERIFIED. Classic protection mutation is NOT AVAILABLE.
- Actions repository-level default permissions and the separate "allow Actions to create/approve PRs" settings: NOT AVAILABLE through the currently exposed operations.
- Workflow file state and exact workflow runs/jobs/logs: READ AVAILABLE. The current policy workflow is active and its exact PR-head run can be inspected.
- Shell, Git checkout, local test execution, and push from an ephemeral runner: NOT CONNECTED in this agent session.

## Custom GitHub App

The owner confirmed App ID `6081322` is installed for `mojtaba-arvin` with All repositories selected. That is OWNER_CONFIRMED, not a live API verification.

- App registration/installation/scope: OWNER_CONFIRMED
- Private key available to a trusted secret manager: UNVERIFIED
- Installation token minted with least-privilege repository scope: UNVERIFIED
- Agent Runner connected as callable tools: PLANNED_NOT_CONNECTED
- Runtime token injection: UNVERIFIED

Do not ask for per-repository PATs or App private keys. Do not place credentials in this repository. The intended provider lives centrally in the private `commands` repository and must be invoked only inside its trusted runtime. The App installation alone does not grant this connector new permissions.

## Safe execution order

1. Use the active GitHub integration for operations it supports.
2. Use the central App-backed Agent Runner only after it is actually connected and verified.
3. For unsupported settings, prepare a guarded owner-run `gh api` command and mark the state UNVERIFIED until read-back confirms it.
4. Never bypass rulesets, branch protection, required checks, environment approvals, or repository policy.
