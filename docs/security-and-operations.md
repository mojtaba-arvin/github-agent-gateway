# Security and operations

## Trust boundaries

There are three distinct code/permission boundaries:

1. **ChatGPT/GitHub connector:** performs only the API operations its current connection and repository permissions support.
2. **Validation job:** runs in the target repository. It reads target policy from the target default branch, checks the authenticated event actor ID, checks out the pinned public gateway, and validates the request. It has `contents: read`.
3. **Task job:** runs separately in the target repository, checks out the requested target commit by full SHA, and executes one fixed repository-owned script. It has `contents: read` and receives no secrets.

The public gateway repository's own Actions workflows do not execute code from target repositories.

## Authorization

- GitHub supplies the authenticated actor identity as `github.actor_id`.
- The validator compares that numeric ID with `trusted_actor_ids` in `.github/agent-policy.json` fetched from the target default branch.
- The policy must be protected by the target repository's normal branch protection and PR review process.
- The Issue/comment body is untrusted data and cannot grant authority.
- PR comments are excluded. Never change the trigger to `pull_request_target`.

## Immutable inputs

- `gateway_ref` must be a full lowercase 40-character commit SHA in this public gateway repository.
- Task `ref` must be a full lowercase 40-character commit SHA in the same target repository.
- The task script is loaded from the requested target commit only after the validation job fetches the SHA and proves it is an ancestor of the current protected default-branch HEAD. A syntactically valid SHA from an unmerged branch, pull request, or fork is rejected.
- The task request cannot choose a script path, shell command, URL, API endpoint, workflow, repository, or credential.

## Secrets and permissions

The workflow uses explicit `contents: read` permissions. It does not reference repository secrets, GitHub App credentials, installation tokens, or PATs. Checkout steps set `persist-credentials: false`.

Do not add secrets or write permissions to make tasks convenient. If a task genuinely requires write access or production credentials, it is outside this gateway's current safe contract and needs a separately designed, reviewed workflow—not an expansion of this task job.

A read-only `GITHUB_TOKEN` still represents repository access. Do not print it or attempt to discover it from the runner. Do not weaken the workflow's permission boundary.

## Executable code risk

The task job executes repository-owned shell code at the requested SHA. A trusted actor can request execution only at a commit already merged into the current protected default branch. The workflow rechecks ancestry at request time, so a stale or unmerged ref fails closed.

Before allowing this:
- Protect `.github/workflows/agent-task.yml`, `.github/agent-policy.json`, and `.github/agent-tasks/` with PR governance.
- Restrict `trusted_actor_ids` to numeric identities that should be able to request code execution.
- The workflow enforces merged-commit ancestry; do not remove the `git merge-base --is-ancestor` guard or reduce the default-branch checkout to shallow history.
- Never expose production credentials, private data, deployment environments, or write tokens to the task job.

## Public repository resource-use risk

A matching Issue/comment can start the read-only validation job before actor authorization is evaluated. An unauthorized actor cannot pass the validator and reach the task job, but can still cause a short validation run in a public repository.

If this is unacceptable:
- Restrict who can create Issues/comments using repository interaction settings where available.
- Monitor Actions usage and abuse patterns.
- Do not rely on labels, usernames, or author association as a replacement for numeric actor authorization.

## Delivery, retries, and audit

- Each matching event starts an independent workflow run.
- There is no global queue, priority, preemption, lease, or automatic stale-run recovery.
- Delivery is not exactly-once. A manual rerun may execute the task script again.
- Make scripts idempotent and avoid non-repeatable side effects.
- The Issue/comment is the request record; the Actions run, logs, and summary are the execution record.
- Keep request IDs unique and record exact run IDs and SHAs for operational traceability.

## When Actions are disabled

No workflow can execute in a repository with Actions disabled. This gateway does not enable Actions, use a private repository as a relay, or dispatch work to another repository. ChatGPT may still perform supported API operations through its connected GitHub integration, subject to permissions.


## Privileged operations are not implemented

The standard Gateway is deliberately limited to `inspect`, `test`, and `build`. It cannot update repository Description/Topics, create or move tags, create GitHub Releases, publish packages, deploy production workloads, or perform arbitrary GitHub writes. The task-v1 workflow must remain read-only and secret-free.

Any future metadata or release capability must be implemented as a separate fixed-function workflow, not as another task-v1 type. Before it can be enabled, the public Gateway must contain a strict request schema and validator, a protected-default-branch workflow, an exact preview/digest contract, a dedicated GitHub Actions Environment with required reviewers and Prevent self-review, an owner-controlled reviewer identity unavailable to the Agent, no bypass actor, post-approval-only credentials, adversarial negative tests, and exact before/after or publication read-back. If the owner cannot configure an independent reviewer or GitHub cannot enforce the environment controls for the repository's plan/visibility, the capability remains blocked.

GitHub Environment protection rules and environment secrets are enforced by GitHub before the protected job starts; environment secrets are unavailable until the required rules pass. The repository owner must configure and independently verify those settings. A workflow file cannot self-configure or prove its own Environment reviewer policy. See [GitHub's deployment environment documentation](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments).
