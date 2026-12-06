# Repository-local task contract v1

The gateway validates a task request, not a privileged GitHub API command. Ordinary GitHub API operations are performed directly by ChatGPT through its connected GitHub integration.

## Envelope

The complete body of a new Issue or Issue comment must begin with this exact marker, followed by one JSON object and no additional prose:

```text
agent-task:v1
{
  "schema_version": 1,
  "request_id": "task-20261206-000001",
  "task_type": "test",
  "ref": "0123456789abcdef0123456789abcdef01234567"
}
```

The JSON object must contain exactly four fields:
- `schema_version`: integer `1`.
- `request_id`: 8–128 characters from letters, digits, dot, underscore, colon, or hyphen.
- `task_type`: one of `test`, `build`, `inspect`, or the narrowly scoped `cleanup-branches` task.
- `ref`: a full lowercase 40-character Git commit SHA in the same target repository.

Unknown/duplicate fields, branch names, tags, URLs, shell strings, workflow names, actor IDs, and arbitrary payloads are rejected. The request cannot select a repository or script path.

## Authorization

The authenticated event actor is `github.actor_id`. The workflow compares this numeric ID with `trusted_actor_ids` in `.github/agent-policy.json`, fetched from the target repository's default branch. The body itself never grants authorization.

The policy has exactly these fields:

```json
{
  "schema_version": 1,
  "gateway_ref": "<reviewed 40-character gateway commit SHA>",
  "trusted_actor_ids": [12345678],
  "enabled_task_types": ["test"]
}
```

The example values must be replaced. Actor IDs must be positive JSON integers, not usernames or quoted strings. Enabled task types must be a non-empty unique subset of the fixed allowlist.

## Execution

The workflow checks out the target repository at `ref` and executes the fixed path:

- `.github/agent-tasks/test.sh`
- `.github/agent-tasks/build.sh`
- `.github/agent-tasks/inspect.sh`

The selected script must exist at the exact requested commit. The task body cannot provide a command, script path, URL, workflow name, token, or API endpoint.

The ordinary task job uses read-only permissions. The dedicated `cleanup-branches` job is the only task with `contents: write`; its script is hard-limited to two exact obsolete refs and revalidates their SHAs, PR disposition, protection, and replacement merge before deletion. Scripts should be idempotent because workflow reruns may execute them again.

The cleanup task is intentionally not a general branch-management API: its allowlist and expected commit IDs are compiled into the reviewed repository-owned script. A request cannot choose a branch name or SHA to delete.

See [target repository setup](target-repository-setup.md) for installation and [security and operations](security-and-operations.md) for trust boundaries.
