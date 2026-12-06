# Repository-local task contract v1

The gateway validates a task request, not a privileged API command. Ordinary GitHub API operations are performed directly by ChatGPT through its connected GitHub integration.

A task request must be the complete body of an Issue or Issue comment and start with this exact marker:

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
- `task_type`: one of `test`, `build`, or `inspect`.
- `ref`: a full lowercase 40-character Git commit SHA in the same target repository.

Unknown fields, branch names, tags, URLs, shell strings, workflow names, actor IDs, and arbitrary payloads are rejected. The target repository is derived from the authenticated GitHub event, never from task text.

The authenticated event actor is `github.actor_id`. The workflow compares it with `trusted_actor_ids` in `.github/agent-policy.json`, fetched from the target repository's default branch. The body itself never grants authorization.

See [target repository setup](target-repository-setup.md) for the policy file, workflow, and fixed task script layout.
