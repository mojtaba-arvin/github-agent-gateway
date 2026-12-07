# GitHub Agent Gateway architecture

## Design decision: three explicit execution paths

The Gateway is a public validator library and workflow collection. It does not use `mojtaba-arvin/commands` as a runtime dependency. It has no arbitrary API proxy, generic shell endpoint, external runner, MCP server, or permanent worker. A separate protected control-plane workflow uses the owner's GitHub App for a strict allowlist of administrative operations; it is not part of task-v1.

Every target repository is an independent security and execution boundary. When opted in, its protected default branch contains:
- `.github/agent-policy.json`: trusted numeric actor IDs, enabled task types, and the pinned gateway SHA.
- `.github/workflows/agent-task.yml`: a copy of the public workflow template.
- `.github/agent-tasks/{test,build,inspect}.sh`: fixed, reviewed scripts for enabled task types.

## Choose the right path

1. **Supported GitHub API operation:** ChatGPT uses its connected GitHub integration directly. No Actions run is required.
2. **Unsupported privileged operation:** submit a strict `agent-admin:v1` request to the Gateway. The control-plane workflow validates the owner actor, produces a digest-bound preview, dispatches an apply workflow as `github-actions[bot]`, waits for the protected `github-admin` Environment approval, and mints a one-repository scoped App token only after approval. The first rollout only seeds the clean template repository.
3. **Git/shell/build/test operation:** if the target repository has opted in and Actions are enabled, create a marked Issue or comment in that same repository. Its own workflow validates and runs the task.
4. **Actions disabled:** connector-direct API operations and the Gateway control plane may remain available independently, but target repository execution is unavailable. The gateway never relays task-v1 through another repository.

## Request lifecycle

1. ChatGPT creates an Issue or comment in the target repository. The complete body begins with `agent-task:v1` and contains the strict task-v1 JSON object.
2. GitHub emits an Issue or Issue-comment event. PRs and PR comments are excluded.
3. The target workflow reads `.github/agent-policy.json` from the target default branch.
4. The validator uses authenticated `github.actor_id`, not a body-supplied identity, and compares it with `trusted_actor_ids`.
5. The workflow checks out the public gateway at the exact immutable `gateway_ref` SHA, validates the task envelope, fetches the target SHA, and proves merged ancestry against the current default-branch HEAD.
6. A separate job checks out the requested full commit SHA from the same target repository and invokes `.github/agent-tasks/{task_type}.sh`.
7. The Issue/comment is the request record; the target repository's Actions run and logs are the execution record.

## Security boundaries

- Issue/comment bodies are untrusted input. Authorization comes only from the authenticated event actor ID compared with policy on the protected default branch.
- The workflow itself must exist on the default branch. It ignores PRs and requires the event ref to be that default branch.
- Gateway and target checkouts use immutable commit SHAs and disable persisted checkout credentials.
- The task job has only `contents: read`. No App private key, installation token, PAT, environment secret, or central credential is passed to the task script.
- A task script runs repository code and therefore must be treated as code execution. The workflow fetches the requested full SHA and requires it to be an ancestor of the current protected default-branch HEAD before execution. Unmerged PR/fork commits and stale non-ancestor refs are rejected.
- Protect the policy, workflow, and task scripts with ordinary PR governance. Never expose production credentials, private data, write tokens, or deployment environments to the task job.
- Do not use `pull_request_target` or execute untrusted PR code with secrets.

## Public-repository resource-use consideration

A matching Issue/comment starts the read-only validation job before actor authorization is evaluated. An unauthorized actor cannot reach the execution job, but may still cause a short validation run in a public repository. Restrict issue/comment interactions where appropriate and monitor Actions usage. Numeric actor authorization remains mandatory; repository interaction restrictions are an additional cost-control measure, not a replacement.

## State, audit, retries, and limits

This is deliberately not a distributed queue. There is no global priority scheduler, lease manager, cross-repository concurrency coordinator, preemption, or automatic stale-run reconciler. Each matching event starts an independent run. Delivery is not exactly-once; manual reruns may execute the task script again. Scripts should be idempotent and safe to rerun.

There is no cross-repository dispatch. Target code never runs in this public gateway repository's Actions.

## GitHub identity and credentials

ChatGPT's existing GitHub integration performs direct API operations under its connected identity. Target Actions workflows use the target repository's built-in read-only `GITHUB_TOKEN` permission set. No custom GitHub App private key, installation token, PAT, or central secret is required.


## Privileged capability boundary

The Gateway has a separate seed-repository executor. It does not yet have a general Metadata Admin Executor or Release Executor. These are not aliases for the read-only task runner and must not be added to task-v1. The future design requires separate fixed request schemas, validators and workflows, digest-bound human approval through a protected GitHub Environment, a reviewer identity distinct from the Agent's connected identity, credentials available only after approval, protected tags, and read-back verification. Until those components and negative tests exist and the target Environment settings are independently verified, report `RELEASE_NOT_IMPLEMENTED` / `METADATA_ADMIN_NOT_IMPLEMENTED`; do not infer availability from GitHub App permissions or generic task execution.


See [control-plane-architecture.md](control-plane-architecture.md) and [control-plane-provisioning.md](control-plane-provisioning.md) for the owner-App workflow and its activation requirements.


## Projects v2 management

A separate opt-in workflow, documented in [Projects v2 operations](projects-v2.md), provisions a user-owned Projects v2 board from a bounded list of open Issues in the invoking repository. It uses a strict typed request, read-only digest-bound preview, bot-triggered handoff, protected owner approval, and a dedicated Projects credential available only to the apply job. The executor runs fixed GraphQL operations only, links the project to the repository, adds missing Issue items, creates Priority/Workstream fields, and verifies read-back. It does not expose a generic GraphQL proxy and does not change task-v1's read-only contract.
