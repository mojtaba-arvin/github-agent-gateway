# GitHub Agent Gateway architecture

## Design decision: no central control repository

The gateway does not use `mojtaba-arvin/commands` or any other private control repository. It does not depend on private-repository Actions, central secrets, a central Inbox, a global Scheduler, a token broker, or an always-on service.

Every target repository is an independent security and execution boundary. Its own protected default branch contains:
- `.github/agent-policy.json`: trusted numeric actor IDs, enabled task types, and the pinned gateway SHA.
- `.github/workflows/agent-task.yml`: the copied workflow template.
- `.github/agent-tasks/{test,build,inspect}.sh`: fixed, repository-owned task scripts.

## Request lifecycle

1. **API-first operations:** ChatGPT uses the connected GitHub integration directly for supported operations such as reading/writing Issues, comments, files, branches, commits, and PRs. These operations do not require Actions.
2. **Execution request:** for work requiring Git, shell, build, or tests, ChatGPT creates an Issue or adds a comment in the target repository. The body begins with the exact `agent-task:v1` marker and contains the strict task-v1 JSON object.
3. **Authenticated event:** the target workflow is triggered only by `issues.opened` or `issue_comment.created`. Pull-request comments are excluded. The workflow reads the event's authenticated immutable numeric `github.actor_id`; an actor ID supplied in the body is never accepted.
4. **Protected policy:** the workflow checks out `.github/agent-policy.json` from the target repository's default branch. The policy must authorize the event actor and task type, and pin the gateway to a full 40-character commit SHA.
5. **Validation:** the workflow checks out the public gateway at that exact SHA and validates the task envelope. The only task types are `test`, `build`, and `inspect`; the target ref must be a full lowercase commit SHA.
6. **Execution:** a separate job checks out that SHA from the same target repository and invokes the fixed script `.github/agent-tasks/{task_type}.sh`. Task text cannot provide a shell command, script path, URL, workflow name, or arbitrary API operation.

## Security boundaries

- An Issue or comment is untrusted input. Authorization comes only from the event's authenticated numeric actor ID compared with the policy file on the protected default branch.
- The workflow itself must exist on the default branch. It ignores PRs and requires the event ref to be that default branch.
- The gateway and target checkouts use immutable commit SHAs and disable persisted checkout credentials.
- The task job has only `contents: read`. No App private key, installation token, PAT, environment secret, or central credential is passed to the task script.
- A task script runs repository code and therefore must be treated as code execution. Keep the workflow and policy protected; do not expose secrets to this job. A trusted actor can ask it to run code at any commit in that same repository.
- Do not use `pull_request_target` or execute untrusted PR code with secrets.

## State, audit, retries, and limits

The Issue/comment is the human-readable request record; the target repository's Actions run and logs are the execution record. A workflow run can be inspected or rerun using GitHub's native UI/API.

This is deliberately not a distributed queue. There is no global priority scheduler, lease manager, cross-repository concurrency coordinator, preemption, or automatic stale-run reconciler. Each event starts its own run. Duplicate delivery is not promised to be exactly-once; task scripts should be safe to rerun and should use idempotent operations where possible.

If Actions are disabled in a target repository, only connector-direct GitHub API operations are available. The gateway does not attempt to enable Actions or route execution through a private repository.

## GitHub identity and credentials

ChatGPT's existing GitHub integration performs direct API operations under its connected identity. Target Actions workflows use the target repository's built-in, read-only `GITHUB_TOKEN` permission set. No custom GitHub App private key or centrally minted token is required by this design.
