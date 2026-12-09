# Repository-local task contract v1

> **Audience:** Developers maintaining the repository-local task runner or its adapter. **Status:** This defines agent-task:v1; it is not the current gateway-request:v1 API Gateway protocol. See [Protocol v1](../../agent/protocol/gateway-protocol-v1.md) for the current request contract and the [documentation map](../../README.md) for workflow boundaries.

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
- `task_type`: exactly one of `inspect`, `test`, or `build`.
- `ref`: a full lowercase 40-character Git commit SHA in the same target repository.

Unknown/duplicate fields, branch names, tags, URLs, shell strings, workflow names, actor IDs, and arbitrary payloads are rejected. The request cannot select a repository or script path.

## Authorization

The authenticated event actor is `github.actor_id`. The workflow compares this numeric ID with `trusted_actor_ids` in `.github/agent-policy.json`, fetched from the target repository's default branch. The body itself never grants authorization.

The policy has exactly these fields (source pinning is a separate Gateway-owned config):

```json
{
  "schema_version": 1,
  "trusted_actor_ids": [12345678],
  "enabled_task_types": ["test"]
}

{
  "schema_version": 1,
  "gateway_repository": "OWNER/GATEWAY",
  "gateway_ref": "<reviewed 40-character gateway commit SHA>"
}
```

The example values must be replaced. Store the second object as `.github/agent-gateway.json`; the policy remains `.github/agent-policy.json`. Actor IDs must be positive JSON integers, not usernames or quoted strings. Enabled task types must be a non-empty unique subset of the fixed allowlist.

## Execution

The workflow first verifies that `ref` is an ancestor of the current protected default-branch commit. A full SHA that belongs only to an unmerged branch, pull request, or fork is rejected. It then checks out the validated merged commit and executes the fixed path:

- `.github/agent-tasks/test.sh`
- `.github/agent-tasks/build.sh`
- `.github/agent-tasks/inspect.sh`

The selected script must exist at the exact requested commit. The task body cannot provide a command, script path, URL, workflow name, token, or API endpoint.

Every task job uses `contents: read` only and receives no secrets. There is no write-capable task type in task-v1. Operations that modify repository state, create releases, publish packages, or administer repository metadata are outside this contract and require a separately designed privileged workflow with independent approval and adversarial tests. Scripts should be idempotent because workflow reruns may execute them again.

See [target repository setup](target-repository-setup.md) for installation and [security and operations](../../product/architecture.md) for trust boundaries.
