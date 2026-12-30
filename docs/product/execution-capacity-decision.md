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

## Optional routing mode: design constraints (not implemented)

This section records a future-compatible design only. It does not authorize implementation, deployment, provider registration, or a change to today's Gateway behavior.

### Two distinct traffic classes

Do not conflate these two use cases:

1. **Gateway-originated operational requests.** An agent submits an operation through Gateway and asks an external provider to execute a task. A single Gateway-level setting can select the optional route for this class, provided the agent/client has a direct route to the optional Router or the existing Gateway ingress can reach it.
2. **Repository CI events.** GitHub emits push, pull-request, merge-queue, or tag events and the repository's existing CI workflows run. A Gateway setting cannot retroactively intercept GitHub Actions events or rewrite 100 repositories' existing workflow definitions. Moving this class requires a one-time event/trigger registration or workflow migration for the selected repositories, plus deliberate handling of duplicate checks and branch-protection contexts.

The first class can be switched centrally in Gateway. The second class cannot be promised as a pure Gateway-only toggle unless the repositories have already been prepared with a common integration point. This distinction must be shown clearly in all future UX and documentation.

### Public Gateway privacy boundary

The public upstream Gateway is public-target-only. It must verify that the Gateway installation itself is public and that each target repository is explicitly public before dispatch, then repeat the target check immediately before App token creation. Private, inaccessible, or unknown targets fail closed. No Router, CircleCI, or other provider route may bypass this restriction. Rejected private-target requests are removed from the public Issue inbox and their screening run logs are scheduled for deletion. A private fork of Gateway is a separate operator-controlled installation and may use private targets under its own App and policy; the upstream's public-only rule is not inherited as a universal restriction on private forks.

### Required default and opt-in behavior

- Default mode remains exactly the current GitHub Actions / Issue Inbox / target-repository CI flow. No Cloudflare, CircleCI, external account, token, hosted endpoint, or additional user registration is required.
- The optional mode is disabled by default. A future single Gateway-level setting may select `github-actions` (default) or `router` for Gateway-originated work. Provider selection (for example CircleCI) is a separate optional setting.
- Turning the setting off, removing credentials, deleting the Router, or losing the external provider must restore/use the existing path without changing target repository code or required checks.
- The Router is an optional transport/dispatcher, not a new execution runtime. It must not duplicate the agent's edit/test/fix loop.
- The user must be able to use Gateway from this repository without creating a Cloudflare or CircleCI account. Hosted Router/Provider connections are opt-in. A self-hosted Router deployment may be documented as an advanced option, but must not be required for the default product.
- No automatic paid plan, overage, trial dependency, or billing escalation is allowed.

### Availability and fallback semantics

The existing path must remain independently operational at all times.

- If the Router is configured but unreachable, the submitting client/Gateway ingress must fall back to the existing GitHub Actions request path; it must not wait indefinitely for Router recovery.
- If CircleCI is unavailable, rejects dispatch, reaches a quota/concurrency limit, or fails to return a terminal result, the external attempt must be marked unavailable/failed/unknown as appropriate and the current GitHub Actions path must remain usable.
- If the Router accepted a request but its acknowledgement was lost, retry must use a stable idempotency key and query/reconcile the existing job before creating another execution.
- A timeout is not proof that no execution started. Do not start a competing fallback run until the external attempt is reconciled or safely fenced.
- Provider dispatch acknowledgement is never a passing check. Only a terminal result correlated to the exact repository, PR/ref, and immutable commit SHA may be published as a result.
- Do not silently replace or remove existing required GitHub Actions checks. Any future CI migration must explicitly preserve branch protection, required-check names, cancellation semantics, and fork/untrusted-PR isolation.

### CircleCI feasibility findings (documentation-level verification)

CircleCI's official documentation establishes the following supported building blocks:

- The recommended CircleCI API endpoint can trigger a pipeline by pipeline-definition ID for GitHub App pipeline definitions. The request can carry config, checkout, and pipeline parameters. The legacy project pipeline endpoint is not the correct endpoint for GitHub App pipelines.
- Important exact-SHA caveat: the documented API v2 trigger request exposes branch/tag references for config and checkout; it does not document an arbitrary commit-SHA revision field. Therefore a Router cannot claim exact-SHA execution merely because it sends a branch name. A candidate central config would need to explicitly fetch and check out the requested immutable SHA (with verified repository credentials), or use a GitHub App event trigger whose event is tied to the source revision. This exact-SHA path is a mandatory live proof and may be a blocker for the one-toggle design.
- GitHub App pipeline definitions can use a configuration source in one repository and a checkout source in another repository. The checkout source is part of the pipeline definition; the documented manual API-trigger examples show branch/tag selection but do not establish that a single API-triggered pipeline can dynamically switch its checkout repository per request. A central pipeline serving repository-native GitHub events is therefore better-supported by the docs than a single central project serving arbitrary Router-originated jobs for 100 different repositories.
- A pipeline definition can have zero or more triggers. The trigger API accepts a GitHub App event source with a repository external ID. This makes a centrally configured pipeline with triggers associated with multiple repositories a supported architecture to investigate.
- The Free-plan limit of up to 10 projects applies to each `circleci`-type Free organization (with up to three such organizations per user). It is a project-count limit, not a documented limit of 10 API dispatches or 10 triggers. The docs do not establish an unlimited trigger count, so do not claim that 100 repositories are guaranteed without a live test.
- The CircleCI Free plan's monthly open-source credits apply to eligible public open-source Linux builds; private/non-open-source workloads use the separate personal Free allowance. A Router does not change project, plan, credit, concurrency, resource-class, or eligibility limits.

#### CircleCI Free-plan evidence — 2026-12-30

The current published plan makes CircleCI the strongest documented recurring-free candidate for a controlled public open-source proof:

- The Free plan is $0/month, requires no credit card, includes up to five active users, and advertises 30x concurrency.
- Personal/non-open-source Free usage receives 30,000 credits per month (6,000 minutes at the smallest 1-CPU Docker resource class).
- Eligible public open-source Linux/Arm/Docker builds can receive up to 400,000 credits per month. At the published 5 credits/minute rate for the smallest Linux Docker class, that is an equivalent ceiling of 80,000 small-class build minutes. This allowance is eligibility-scoped; it must not be assumed for private repositories, non-open-source projects, Windows, or macOS workloads.
- Free-plan credits expire at the monthly boundary and do not roll over. Keep the provider's quota and concurrency limits separate; neither is evidence of runner availability or an end-to-end 100-requests/minute result.
- The published 30x concurrency is a plan limit, not a guarantee of 30 immediately available runners or a latency SLA.

This improves the documentation-level candidate assessment but does **not** select or enable CircleCI. The live proof remains mandatory: connect a single project/pipeline to the Gateway repository, trigger a bounded read-only workload, prove checkout of the exact immutable SHA, record actual queue/runner timing and credit use, verify result publication against the original GitHub commit, and exercise outage/quota fallback. Do not copy the Gateway App private key into target repositories; any provider-side credential would require a separately reviewed, protected secret boundary. GitHub Actions remains canonical and required until the complete proof passes.

Pricing and allowance references:
- [CircleCI Free-plan pricing and concurrency](https://circleci.com/pricing/)
- [CircleCI credits and open-source eligibility](https://circleci.com/docs/guides/plans-pricing/credits/)
- [CircleCI credit pricing by resource class](https://circleci.com/pricing/price-list/)

Official references:
- [CircleCI API v2 — recommended Trigger a new pipeline endpoint](https://circleci.com/docs/api/v2/)
- [CircleCI Pipelines overview — config source and checkout source](https://circleci.com/docs/guides/orchestrate/pipelines/)
- [CircleCI API v2 — pipeline definition triggers](https://circleci.com/docs/api/v2/)
- [CircleCI organizations, integrations, and Free-plan project limits](https://circleci.com/docs/guides/permissions-authentication/users-organizations-and-integrations-guide/)
- [CircleCI credits and open-source eligibility](https://circleci.com/docs/guides/plans-pricing/credits/)

These docs prove that the API and multi-repository configuration/trigger primitives exist. They do **not** prove the complete 100-repository design end to end. The documented manual API trigger does not by itself prove exact-SHA checkout. Before adoption, a controlled live proof must verify: a single CircleCI project/pipeline definition, multiple repository event sources, whether API-triggered jobs can dynamically select the target checkout repository, an immutable exact-commit checkout strategy, private/public repository access, fork PR security, callback/result correlation, quota behavior, and fallback while Router or CircleCI is unavailable. No provider or deployment should be selected based on documentation alone.

### One-setting migration requirement

The future design goal is that Gateway-originated work can be redirected with one central configuration change after optional infrastructure has been provisioned. That does not mean a brand-new Router can discover, authenticate, and migrate 100 repositories without setup. If the goal is also to move repository-native CI events, a one-time bulk enrollment/trigger setup (or a one-time workflow integration update) is unavoidable unless CircleCI's own GitHub App triggers are used to subscribe to those repositories. The setup must be automatable and reversible, and must not require hand-editing every repository one by one.

A future proof-of-concept must answer, with actual API results, whether one central CircleCI project and pipeline definition can serve the intended repository set and whether Router-triggered runs can check out the exact requested SHA. If that cannot be demonstrated, do not claim the 100-repository single-toggle requirement is satisfied.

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
