# Quick start

> **Audience:** Repository owner enabling the separate repository-local task runner. **Status:** This is not the current GitHub App-backed API Gateway setup. For the current product, start at [Fork and operator setup](../../operator/fork-setup.md). See the [documentation map](../../README.md) for the distinction.

This guide is for a repository owner who wants to enable repository-local test/build/inspect execution through GitHub Actions.

## 1. Decide whether you need this

Use the connected GitHub integration directly for supported API operations (Issues, comments, files, branches, commits, PRs). Do not install the gateway just to perform those operations.

Install the gateway only when the task needs Git checkout, shell, build, or tests. The workflow will run in the target repository, not here.

## 2. Check prerequisites

- You can administer the target repository and create a PR.
- GitHub Actions are enabled in the target repository.
- Issues are enabled, and trusted requesters can create Issues/comments.
- The target default branch is protected by the repository's normal PR governance.
- You know the numeric GitHub user ID of every requester to authorize.
- The target has a fixed, reviewed script for each task type you plan to enable.

If Actions are disabled, stop: do not use this repository or another repository as a runner relay.

## 3. Choose and pin a gateway revision

Choose a reviewed commit from this public repository. Do not put `main`, a branch name, or a tag in the Gateway component config.

Example revision for the initial task-v1 implementation:

```text
031b5c726ae111369a7f9fbd03f9dc7f37600fbf
```

For later updates, review the new gateway diff and change the pinned SHA through a normal PR in the target repository.

## 4. Add the policy and workflow to the target repository

On the target repository's feature branch, create:

- `.github/agent-policy.json`
- `.github/agent-gateway.json`
- `.github/workflows/agent-task.yml`

Copy the public [policy example](../../../.github/agent-policy.example.json) and [workflow template](../../../templates/target-agent-task.yml). From a local checkout of the target repository, you can fetch both files at the pinned revision without cloning this gateway repository:


```bash
GATEWAY_SHA=031b5c726ae111369a7f9fbd03f9dc7f37600fbf
mkdir -p .github/workflows
curl -fsSL "https://raw.githubusercontent.com/mojtaba-arvin/github-agent-gateway/${GATEWAY_SHA}/.github/agent-policy.example.json" -o .github/agent-policy.json
curl -fsSL "https://raw.githubusercontent.com/mojtaba-arvin/github-agent-gateway/${GATEWAY_SHA}/templates/target-agent-gateway.json" -o .github/agent-gateway.json
curl -fsSL "https://raw.githubusercontent.com/mojtaba-arvin/github-agent-gateway/${GATEWAY_SHA}/templates/target-agent-task.yml" -o .github/workflows/agent-task.yml
```

Then edit `.github/agent-policy.json` to set numeric actor IDs and enabled task types, and `.github/agent-gateway.json` to set the exact Gateway repository and immutable `gateway_ref`. The commands above download public files only; they do not enable Actions or change repository settings.

To look up a GitHub user's numeric ID, use `gh api users/USERNAME --jq .id` or the public GitHub user API. Verify the returned account before adding its numeric ID to the allowlist.
Example policy and Gateway config shapes (replace every placeholder before committing):

```json
{
  "schema_version": 1,
  "trusted_actor_ids": [12345678],
  "enabled_task_types": ["test"]
}

{
  "schema_version": 1,
  "gateway_repository": "OWNER/GATEWAY",
  "gateway_ref": "031b5c726ae111369a7f9fbd03f9dc7f37600fbf"
}
```

The numeric ID above is an example identity value, not a universal default. Replace it with the GitHub user IDs you explicitly trust. Never accept actor IDs from the task body.

## 5. Add fixed task scripts

Create one script for each enabled task type. Example for a Python repository that uses the standard-library unittest framework:

`.github/agent-tasks/test.sh`

```bash
#!/usr/bin/env bash
set -euo pipefail
python3 -m unittest discover -s tests -v
```

Only enable `test` if that command is the correct, deterministic test command for your repository. For other languages or build systems, write a repository-specific script that invokes the already-declared toolchain. Do not add package installation, production credentials, deployment actions, or arbitrary request-provided commands.

The task script must exist at the exact commit SHA named in the task request. If you request an older commit that predates the script, execution fails because the workflow checks out that commit before looking for the script.

## 6. Review and merge the setup

Commit the policy, workflow, and scripts to a topic branch and open a PR. Review them as executable repository code. Merge only through the target repository's normal branch protection and required checks.

Do not expose secrets to this workflow. Its permission is read-only and the task job receives no secret values.

## 7. Submit one harmless test request

Create an Issue in the target repository or comment on an existing non-PR Issue. The complete Issue body/comment must be exactly this structure, with a unique request ID and a real target commit SHA:

```text
agent-task:v1
{
  "schema_version": 1,
  "request_id": "task-20261206-000001",
  "task_type": "test",
  "ref": "0123456789abcdef0123456789abcdef01234567"
}
```

Do not wrap the request in Markdown fences in GitHub. Do not add prose before or after it.

The event actor must be listed in `trusted_actor_ids`. If ChatGPT's connected GitHub integration has write permission, it can create the Issue/comment directly; otherwise an authorized repository user must submit it through GitHub.

## 8. Verify the run

Open the target repository's Actions tab and inspect the `Agent task` run created by that Issue/comment.

Confirm:
- `Authenticate and validate task` completed successfully.
- `Run repository-owned task script` completed successfully.
- The run checked out the expected target SHA.
- The workflow summary shows the expected task type and request ID.
- The script output matches the expected result.

Record the run ID, request ID, target SHA, and conclusion in the repository's capability notes. Only then mark the capability `AVAILABLE_VERIFIED`.

## 9. Understand the limits

- Each request starts its own workflow run; there is no shared queue or priority scheduler.
- A rerun may execute the script again. Make scripts idempotent.
- Anyone who can create a matching Issue/comment may cause the read-only validation job to start, even though only allowlisted actor IDs can reach the execution job. Consider repository interaction restrictions and Actions usage monitoring for public repositories.
- A trusted actor can ask the workflow to run code only at a commit already merged into the current protected default branch. The workflow rejects unmerged or stale non-ancestor SHAs. Protect the workflow and policy; never expose secrets.
- If Actions are disabled, execution is unavailable. Direct GitHub API operations remain separate.
