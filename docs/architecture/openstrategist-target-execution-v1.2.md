# OpenStrategist Gate 1 target execution consumer (v1.2)

## Purpose and boundary

The target-execution consumer is a specialized, owner-delegated execution path for OpenStrategist Gate 1. It is not a generic Gateway REST proxy and does not replace the existing read-only evidence collectors or the existing OpenStrategist workflow-dispatch consumer.

OpenStrategist remains the source of truth for the registered Gate 1 cohort, project/repository mappings, evidence ledger, Measurement Contracts, proposals, owner Decision Records, delegation policy, and case records. The Gateway consumer validates those records at an exact source SHA, then performs one narrowly authorized action in exactly one mapped public target repository. It records the result back to OpenStrategist through a normal protected PR.

The only initial target actions are:

- `pull_request.create`: create a bounded topic branch and ordinary PR from the exact preflight base SHA; never write directly to the target default branch.
- `issue.close`: close one exact currently-open issue after verifying its immutable identity, project marker, expected labels, and authorized rationale; publish an audit comment and verify the resulting state.

Release publication, arbitrary issue edits, labels/comments, arbitrary workflow dispatch, generic repository automation, and direct default-branch writes are out of scope.

## Gateway request envelope

The consumer is dispatched only through an owner-authored Gateway Issue Inbox request. The request targets this Gateway repository and the protected workflow on `main`:

```text
gateway-request:v1
{
  "schema_version": 1,
  "request_id": "<unique-gateway-request-id>",
  "operation": "workflow.dispatch",
  "target": {
    "repository": "mojtaba-arvin/github-agent-gateway"
  },
  "params": {
    "workflow": ".github/workflows/openstrategist-target-execution-consumer.yml",
    "ref": "main",
    "inputs": {
      "preflight_run_id": "<successful-openstrategist-preflight-run-id>",
      "expected_preflight_request_id": "<exact-preflight-request-id>"
    },
    "request_id_input": "gateway_request_id",
    "source_issue_number_input": "gateway_source_issue_number",
    "actor_id_input": "gateway_requester_id",
    "actor_login_input": "gateway_requester_login",
    "idempotency_key": "<same-unique-gateway-request-id>"
  }
}
```

The protected dispatcher injects the Gateway request ID, source Issue number, and authenticated requester identity. The consumer re-fetches the exact source Issue and verifies the owner ID/login, open state, request ID, workflow path, ref, input set, and idempotency key before proceeding. The workflow runs only on protected `main` under the Gateway App actor.

## Preflight artifact and v1.2 plan

The consumer accepts only a completed-successful `.github/workflows/execution-controller.yml` run from OpenStrategist `main`, bound to the exact expected preflight request ID and the Gateway request ID. It downloads exactly one unexpired artifact named `execution-preflight-<run-id>`, capped at 2 MB, containing exactly:

- `execution-plan.json`
- `gateway-request.json`

The plan is validated against `schemas/openstrategist-target-execution-plan-v1.2.schema.json` using JSON Schema Draft 2020-12. Its immutable bindings include the project, proposal/version/ref/digest, selected option, Decision Record/ref/digest, Measurement Contract/ref/digest, case record/ref/digest, evidence-ledger/ref/digest, execution-ledger/ref/digest, input evidence IDs, hypotheses, policy/version, actor, target repository, action/action class, preflight request, Gateway request, source/base SHAs, idempotency key, decision, and execution bounds.

The consumer checks the artifact's run identity, workflow path, dispatch event, main ref, successful conclusion, exact request correlation, artifact uniqueness/expiry/size, exact file set, plan schema, and request binding. A stale or incomplete artifact is rejected before any target write token is minted.

## Target and decision authorization

Every plan is revalidated against the exact OpenStrategist source checkout and current `main` state. The consumer verifies:

1. The repository is one of the twelve explicit Gate 1 cohort mappings in `data/projects/gate1-cohort-v1.json` and `data/projects/registry.json`.
2. Immutable GitHub repository ID, owner ID `6056661`, full name, public visibility, default branch, and current default-branch SHA all match the registry and plan.
3. The active v1.2 delegation policy and limits match the plan.
4. The current proposal, owner-approved v1.2 Decision Record, registered active Measurement Contract, case record, and evidence-ledger digest are byte/digest bound to the same project, hypothesis, action class, and selected option.
5. The Decision Record is assigned to the owner, has an accepted or modified disposition, and explicitly delegates the requested action class and repository scope.
6. Source-observed, project-specific baseline/target evidence and all referenced evidence IDs are present in the exact ledger; missing, inferred, stale, or mismatched evidence fails closed.
7. Cycle capacity remains within the delegated bounds: at most three changes per cycle, two PRs per cycle, one PR per project, and two concurrent projects. Per-PR bounds are at most 20 files and 500 changed lines.

The target repository is independently re-read immediately before execution. A changed default-branch SHA, repository identity, visibility, owner, or policy source invalidates the plan.

## Action safeguards

### `pull_request.create`

- Requires an explicit policy-compliant topic branch linked to the exact target Issue.
- Creates the branch from the immutable preflight base SHA; no force push and no direct default-branch write.
- Enforces the decision's allowed paths and rejects workflow, policy, secrets, or other denied paths.
- Enforces the 20-file / 500-line bound and exact-base/stale-head checks.
- Requires verified target branch protection, admin enforcement, force-push/deletion protections, no review bypass, and a non-empty required-check set.
- Opens a normal PR, waits for all required checks, and requires review threads resolved when delegated.
- Enables auto-merge only after all checks pass and without an admin override.
- A PR is not counted as executed until its merge commit is independently read back and verified. Failed checks, stale heads, rejected paths, or unresolved reviews are terminal rejected/stale outcomes, not successful execution.

### `issue.close`

- Re-reads the exact target Issue and checks immutable issue ID, expected title, required labels, project ID/marker, and open state.
- Publishes the authorized rationale and an execution-ID audit marker before the close mutation.
- Closes only the exact issue with the decision-authorized state reason.
- Re-reads the issue and verifies closed state and the matching audit marker. An already-closed issue is accepted only when the exact execution marker and state reason prove the same prior action.

## GitHub App permissions and token scope

Tokens are minted only after plan and decision validation and are scoped to one repository:

| Purpose | Repository scope | Permissions |
|---|---|---|
| Read/record OpenStrategist authorization and persist the Execution Record through a protected PR | `mojtaba-arvin/openstrategist` only | Metadata:read, Actions:read, Contents:write, Pull requests:write |
| Target PR action | Exactly the validated target repository | Metadata:read, Contents:write, Pull requests:write, Issues:read, Checks:read, Commit statuses:read, Actions:read, Administration:read |
| Target issue close | Exactly the validated target repository | Metadata:read, Contents:read, Issues:write |

No portfolio-wide target write token is used. Tokens, private keys, and raw credential-bearing responses must never be logged or persisted in plans, results, or Execution Records.

## Execution Record and case update

Every terminal result is bound to the execution ID, Gateway request ID, preflight run/request, target repository ID, project, proposal, Decision Record, Measurement Contract, evidence-ledger digest, action class, idempotency key, source/base/head/merge SHAs, target PR or Issue URL, required-check outcomes, event type, and timestamps.

The consumer updates the matching Gate 1 case and appends the v1.2 Execution Record to OpenStrategist through a normal protected PR. The record distinguishes inspected, ready, rejected, stale, failed, and completed outcomes. A PR action remains pending until merge read-back succeeds; a dispatch acceptance or open PR is not evidence of completed execution.

## Failure and retry semantics

The consumer is fail-closed. It rejects unknown repositories/actions, missing or expired evidence, mismatched IDs/digests, unapproved or stale decisions, exceeded delegation limits, changed target base SHAs, invalid token scope, duplicate execution IDs, stale branches, denied paths, excessive patches, unverified protection, failed required checks, unresolved review threads, and any attempt to bypass admin protections.

Retries are idempotent and bound to the same execution/request IDs. Existing target PRs are reused only when the exact execution marker and repository/base/head identity match. A conflicting or ambiguous prior write is not replayed; it is recorded as unresolved for reconciliation.

## Implementation and tests

- Workflow: `.github/workflows/openstrategist-target-execution-consumer.yml`
- Plan schema: `schemas/openstrategist-target-execution-plan-v1.2.schema.json`
- Consumer: `scripts/consume_openstrategist_target_execution.py`
- Regression suite: `tests/test_openstrategist_target_execution_consumer.py`
- Runtime/test dependency: pinned `jsonschema` in `requirements-target-execution.txt`

The read-only OpenStrategist evidence-collection and preflight workflows remain separate from this delegated write path. The consumer never upgrades a collection run into a target write without a fresh, exact, owner-authorized v1.2 plan.
