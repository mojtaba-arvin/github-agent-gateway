# Target Repository GitHub Agent Capabilities

## Direct GitHub API operations

Use the connected GitHub integration directly for supported operations. It does not require Actions and does not depend on this gateway.

## Repository-local execution

- Status: `NOT_ENABLED`
- Gateway repository: `mojtaba-arvin/github-agent-gateway`
- Pinned gateway commit: `<40-character reviewed SHA or NOT_CONFIGURED>`
- Target policy: `.github/agent-policy.json`
- Target workflow: `.github/workflows/agent-task.yml`
- Enabled task types: `<test/build/inspect or none>`
- Fixed scripts: `.github/agent-tasks/<task-type>.sh`

Only set status to `AVAILABLE_VERIFIED` after a harmless request has completed successfully and the exact target workflow run and result have been read back.

## Request and audit

- Submit a new Issue or comment on an existing non-PR Issue using the exact `agent-task:v1` envelope.
- Authorized numeric actor IDs are maintained in `.github/agent-policy.json`.
- Request ID: `<unique request ID>`
- Workflow run ID: `<run ID>`
- Target commit SHA: `<full SHA>`
- Run conclusion and result: `<verified outcome>`

## Security boundaries

- This target repository's own Actions workflow executes the task; no private control repository or central credential is used.
- Task scripts receive no secrets and have read-only repository permissions.
- Task scripts execute repository code at the requested SHA. Protect policy, workflow, and scripts with PR governance.
- Reruns may execute scripts again; scripts must be idempotent.
- If Actions are disabled, status is `NOT_ENABLED`; do not route execution through another repository.
