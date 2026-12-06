# Enable the gateway in a target repository

This is a per-repository opt-in. No private control repository, central inbox, central secret, App private key, or external service is involved.

## 1. Enable GitHub Actions

Actions must be enabled in the target repository for Git/shell/build/test tasks. If Actions are disabled, keep using ChatGPT's direct GitHub connector for supported API operations; execution tasks cannot run.

## 2. Install the policy

Copy `.github/agent-policy.example.json` from this repository to `.github/agent-policy.json` in the target repository.

Set:
- `gateway_ref`: a reviewed, immutable 40-character commit SHA from this public gateway repository.
- `trusted_actor_ids`: the numeric GitHub user IDs allowed to request execution. Do not use usernames or values supplied by the request.
- `enabled_task_types`: only the task types implemented by this target repository.

Keep this policy on the protected default branch. The workflow always reads it from that branch, not from the requested task ref.

## 3. Install the workflow

Copy `templates/target-agent-task.yml` to `.github/workflows/agent-task.yml` in the target repository. Keep the workflow on the protected default branch.

The workflow:
- Listens only to Issue creation and new Issue comments.
- Excludes pull requests and requires the event to be on the default branch.
- Compares GitHub's authenticated numeric `github.actor_id` with the policy.
- Checks out this gateway at the exact SHA in `gateway_ref`.
- Accepts only a strict task type and full commit SHA.
- Checks out the target commit from the same repository and invokes one fixed script path.
- Uses only read-only target-repository permissions and passes no secrets to the task script.

Do not change the trigger to `pull_request_target`. Do not add secrets or write permissions to the task job.

## 4. Add repository-owned task scripts

Create only the scripts that the repository supports:

- `.github/agent-tasks/test.sh`
- `.github/agent-tasks/build.sh`
- `.github/agent-tasks/inspect.sh`

Each script contains fixed, reviewed commands for this repository. The task request cannot choose a shell command or script path. Scripts run against the exact target commit SHA with no credentials. Treat them as arbitrary code execution and never expose secrets to this workflow.

## 5. Submit a task

Create an Issue in the target repository or add a comment to an existing non-PR Issue. The complete body must begin with this marker and contain only the task JSON:

```text
agent-task:v1
{
  "schema_version": 1,
  "request_id": "task-20261206-000001",
  "task_type": "test",
  "ref": "0123456789abcdef0123456789abcdef01234567"
}
```

The `ref` must be a full lowercase commit SHA that exists in the same target repository. The event actor—not an actor ID in the body—must be in `trusted_actor_ids`.

## Audit and limitations

The Issue/comment is the request record; the target repository's Actions run and logs are the execution record. There is no global queue, priority scheduler, preemption, automatic stale-run recovery, or exactly-once delivery. Reruns must be safe; write task scripts to be idempotent where possible.

Direct GitHub API operations should still be performed by ChatGPT through its connected GitHub integration instead of consuming an Actions runner.
