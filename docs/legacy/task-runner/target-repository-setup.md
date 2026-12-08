# Enable the gateway in a target repository

> **Audience:** Maintainer installing the separate repository-local task workflow. **Status:** This configures a target-local task runner, not the central GitHub App-backed API Gateway. For the current product, use [Fork and operator setup](../../operator/fork-setup.md). See the [documentation map](../../README.md).

This guide installs the optional task workflow in one repository. It does not configure a central service. All policy, workflow runs, task scripts, Issues/comments, and logs stay in the target repository.

## Prerequisites

- You can create a branch and PR in the target repository.
- GitHub Actions are enabled in that exact repository and permitted by any organization policy.
- Issues are enabled; the intended requester can create Issues or comments.
- The target default branch is protected by the repository's normal PR governance.
- You know the numeric GitHub user ID of each trusted requester.
- The repository has fixed, reviewed commands for the task types you will enable.

If Actions are disabled, stop. Do not use the private `commands` repository or another repository as a runner relay. Supported connector-direct API operations remain separate.

## 1. Select an immutable gateway revision

Review the public gateway commit and pin its full 40-character lowercase SHA. Never pin a branch name or `main`.

Initial task-v1 implementation example:

```text
031b5c726ae111369a7f9fbd03f9dc7f37600fbf
```

When upgrading, review the gateway diff and update the pin through a target-repository PR.

## 2. Add the target policy

Create `.github/agent-policy.json` on a feature branch. Start from [agent-policy.example.json](../../../.github/agent-policy.example.json), then replace the placeholder values.

Example:

```json
{
  "schema_version": 1,
  "gateway_ref": "031b5c726ae111369a7f9fbd03f9dc7f37600fbf",
  "trusted_actor_ids": [12345678],
  "enabled_task_types": ["test"]
}
```

Requirements:
- `schema_version` must be integer `1`.
- `gateway_ref` must be a reviewed immutable SHA from this public repository.
- `trusted_actor_ids` must be a non-empty array of unique positive JSON integers. Replace the sample ID with actual trusted identities.
- `enabled_task_types` must be a non-empty unique subset of `test`, `build`, and `inspect`.
- Keep this file on the protected default branch. The workflow reads it from that branch, not from the requested task commit.

## 3. Add the workflow

Copy [target-agent-task.yml](../../../templates/target-agent-task.yml) to:

```text
.github/workflows/agent-task.yml
```

Keep it on the target repository's protected default branch. Do not add `pull_request_target`, write permissions, secrets, App credentials, PATs, or cross-repository dispatch.

The workflow:
- Triggers only on new Issues and new Issue comments.
- Excludes pull requests and PR comments.
- Runs a read-only validation job using the event's authenticated numeric actor ID.
- Reads the policy from the target default branch.
- Checks out this public gateway at the pinned SHA and validates the strict task-v1 envelope.
- Runs a separate target-repository job with `contents: read` only.
- Checks out the requested target SHA and invokes the fixed script for the selected task type.

## 4. Add repository-owned task scripts

Create scripts only for task types you enable:

```text
.github/agent-tasks/test.sh
.github/agent-tasks/build.sh
.github/agent-tasks/inspect.sh
```

Example for a Python repository using standard-library unittest:

`.github/agent-tasks/test.sh`

```bash
#!/usr/bin/env bash
set -euo pipefail
python3 -m unittest discover -s tests -v
```

Replace the example with the correct deterministic command for your repository. Do not add generic placeholder scripts or enable a task type without a real script. The task request cannot choose the command or script path.

**Important:** the validation job first fetches the requested `ref` and verifies `git merge-base --is-ancestor <ref> HEAD` against the full current default-branch history. Only then does the execution job check out the requested commit and look for `.github/agent-tasks/<task-type>.sh`. A commit predating the script or not merged to the default branch fails.

Task scripts run without secrets. Do not make them depend on production credentials, write tokens, private data, or deployment environments.

## 5. Add capability documentation

Create/update `.github/agent-capabilities.md` and root `AGENTS.md` to explain:
- Which API operations are done directly by the connected GitHub integration.
- Whether this repository opted into the gateway.
- The pinned gateway SHA, enabled task types, and script paths.
- The numeric actor policy and how to submit a task.
- Exact verified workflow run evidence or the current unverified/disabled status.
- The fact that no private control repository or central credential is used.

Copy [templates/agent-capabilities.md](../../../templates/agent-capabilities.md) into the target repository and replace its placeholders. See the [security model](../administrative-workflows/privileged-operations.md).

## 6. Open a PR and verify setup

Review the policy, workflow, and scripts as executable code. Merge through the target repository's ordinary PR and branch-protection process.

After merge, verify the files exist on the default branch and Actions are enabled. Do not mark the capability verified yet; a real task run is still required.

## 7. Submit a task

Create an Issue or comment on an existing non-PR Issue. The complete body must be exactly the following shape, with a unique request ID and a real target commit SHA:

```text
agent-task:v1
{
  "schema_version": 1,
  "request_id": "task-20261206-000001",
  "task_type": "test",
  "ref": "0123456789abcdef0123456789abcdef01234567"
}
```

No Markdown fences, prose, or additional fields. The task ref must exist in the same target repository, be an ancestor of the current protected default-branch HEAD, and contain the selected script. Unmerged PR/fork commits and stale non-ancestor SHAs are rejected. The authenticated event actor must be listed in `trusted_actor_ids`.

ChatGPT can create the Issue/comment only if its connected GitHub integration has the necessary write permission. Otherwise, an authorized repository user submits it through GitHub.

## 8. Verify the execution

In the target repository's Actions tab, open the `Agent task` run created by the request.

Verify:
- Validation job succeeded.
- Execution job succeeded.
- The checked-out SHA is the requested target SHA.
- The summary contains the expected task type and request ID.
- The task output is correct.

Record request ID, workflow run ID, target SHA, and conclusion in the target capability notes. Only then mark `AVAILABLE_VERIFIED`.

## 9. Reruns and cleanup

Every event starts its own run. There is no global queue or exactly-once guarantee. A rerun may execute the script again; make scripts idempotent.

To remove the integration, follow [removal.md](removal.md). Historical Issues and workflow runs remain in GitHub.
