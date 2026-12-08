# Execution and CI capacity decision

**Decision date:** 2026-12-08  
**Status:** Accepted; supersedes the proposed independent Developer Execution Runtime integration.

## Decision

Do not create or provision a dedicated `developer-execution-runtime` repository, service, OCI image, queue, or execution API as part of the current Gateway roadmap.

The existing development workflow already covers the relevant engineering loop:

1. The agent edits the target repository and adds or updates its tests.
2. The agent pushes the change to its branch.
3. The target repository's existing GitHub Actions workflows run the canonical checks before merge.
4. The agent reads the exact check results, diagnoses failures, and updates the change.
5. The GitHub Connector is used directly whenever it supports the requested GitHub operation. Gateway is used only for operations that need its additional API coverage, App identity, authorization, audit, or orchestration value.

A second service that repeats checkout, patching, test, build, and debugging would duplicate this workflow without addressing the current constraint. The current constraint is execution capacity and queue delay, not the absence of a general-purpose code execution service.

## Gateway boundary

Gateway remains an optional GitHub control-plane extension. It must not become a shell runner, CI host, or mandatory proxy for operations supported by the active GitHub Connector.

The target repository remains the source of truth for source code, tests, required checks, branch rules, PRs, and CI evidence. A successful dispatch is not a successful check; completion must be verified against the exact repository, ref, commit SHA, and terminal workflow conclusion.

## Capacity exploration

The user has explicitly ruled out both GitHub Codespaces and a runner on their personal workstation/laptop. Neither may be proposed, documented as an accepted option, or used as a fallback.

The active direction is to evaluate third-party hosted execution/CI services that provide a recurring, no-cost plan and can scale parallel jobs. Direct GitHub Actions runner compatibility is useful but not required. Integration may instead use a GitHub App, webhooks, API callbacks, or commit/check status reporting.

No provider has been selected or approved yet. In particular:

- A one-time trial, expiring promotional credit, or temporary free allowance does not qualify as a durable free tier.
- A recurring monthly free allowance is useful, but its compute quota, concurrency, per-job resource limits, storage, and OSS/public-repository eligibility must be evaluated separately.
- A claim of unlimited concurrency does not mean unlimited free compute; monthly credits or usage caps still apply.
- No paid server, paid plan, paid overage, or automatic billing may be assumed or enabled.

The objective is to aggregate eligible recurring free capacity where provider terms permit it, not to promise unlimited free execution. GitHub Actions remains the canonical CI and required-check system unless and until an alternative has demonstrated reliable exact-SHA result reporting and safe integration.

## Adoption requirements

Any candidate provider or integration must demonstrate all of the following before adoption:

- A recurring free plan with no trial expiry, with published limits and eligibility that apply to the user's repositories.
- Real parallel execution capacity that materially reduces queue delay; concurrency limits and monthly compute limits must be measured independently.
- A supported GitHub integration path (GitHub App, webhook, API, or equivalent) that can associate each result with the exact repository, PR/ref, and commit SHA.
- A trustworthy success/failure/cancelled result visible on the original GitHub PR. A dispatch acknowledgement or provider dashboard status alone is insufficient.
- No duplicate or racing execution that can publish conflicting results for the same job/check.
- GitHub Actions remains available as the canonical fallback when an external provider is unavailable or its free quota is exhausted.
- Quota exhaustion, provider outages, cancellation, timeout, and lost callbacks cannot produce false-success checks or leave an ambiguous terminal state.
- Spending is disabled or hard-capped at zero; no paid overage or automatic upgrade is allowed.
- Untrusted pull-request code is isolated from credentials, personal data, and other tenants. Secrets are not exposed to forked or otherwise untrusted PR workloads.
- The integration does not add unnecessary Actions jobs that consume the already constrained GitHub Actions concurrency merely to route work.

If a provider cannot meet these requirements within its recurring free tier, it remains an experiment and must not become a required check or block the current workflow.

## Superseded proposal

The former independent Runtime integration proposal, including DEV-004 through DEV-007 as Runtime-owned work and the Runtime task/result schemas, has been removed from the active documentation and implementation plan. Its historical commits and pull requests remain only as GitHub audit history. Do not recommend creating a separate Runtime repository or service again unless the user explicitly revises this decision or a new, concrete requirement cannot be met by the existing agent workflow, GitHub Connector, Gateway API operations, or target-repository CI.
