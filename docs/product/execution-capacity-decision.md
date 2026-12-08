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

A second service that repeats checkout, patching, test, build, and debugging would duplicate this workflow without addressing the current constraint. The current constraint is GitHub Actions execution capacity and queue delay, not the absence of a general-purpose code execution service.

## Gateway boundary

Gateway remains an optional GitHub control-plane extension. It must not become a shell runner, CI host, or mandatory proxy for operations supported by the active GitHub Connector.

The target repository remains the source of truth for source code, tests, required checks, branch rules, PRs, and CI evidence. A successful dispatch is not a successful check; completion must be verified against the exact repository, ref, commit SHA, and terminal workflow conclusion.

## Capacity exploration allowed by this decision

The only execution-capacity direction currently worth exploring is an optional, no-paid-infrastructure burst path that preserves the existing GitHub Actions workflow and its required-check semantics. Candidate capacity sources may include:

- GitHub Codespaces, strictly within the personal account's included quota and with spending disabled.
- An opt-in runner on the user's own workstation, only while it is online and explicitly enabled.

These are unapproved experiments, not a commitment to build a new Runtime product. No paid server, hosted runner, or always-on infrastructure may be assumed.

Any future design must prove all of the following before adoption:

- GitHub-hosted Actions remains the automatic fallback when supplemental capacity is unavailable or exhausted.
- A job executes exactly once; no duplicate or racing execution can publish conflicting results.
- The final required check is tied to the exact source SHA and is visible in the original target repository's PR.
- The design does not add unnecessary Actions jobs or consume more of the constrained primary Actions capacity merely to decide where to run.
- Quota exhaustion, Codespaces creation failure, laptop sleep/disconnection, and runner loss are handled without leaving a false-success check.
- No spending can occur after included Codespaces quota is exhausted.
- Untrusted pull-request code cannot access the user's workstation, credentials, personal files, or persistent runner state. A persistent personal workstation runner must not execute untrusted public-repository contributions.

If a safe fallback cannot be demonstrated without an additional paid or always-on coordinator, keep the current GitHub Actions queue. Waiting is preferable to silently weakening CI or exposing the workstation.

## Superseded proposal

The former independent Runtime integration proposal, including DEV-004 through DEV-007 as Runtime-owned work and the Runtime task/result schemas, has been removed from the active documentation and implementation plan. Its historical commits and pull requests remain only as GitHub audit history. Do not recommend creating a separate Runtime repository or service again unless the user explicitly revises this decision or a new, concrete requirement cannot be met by the existing agent workflow, GitHub Connector, Gateway API operations, or target-repository CI.
