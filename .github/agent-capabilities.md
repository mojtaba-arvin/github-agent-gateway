# GitHub Agent Capabilities

This file describes the capabilities of the gateway repository itself. Copy [the target capability template](../templates/agent-capabilities.md) into a target repository when opting in.

## Direct GitHub API operations

ChatGPT should use its connected GitHub integration directly for supported GitHub API operations. The gateway does not proxy those operations and does not expand connector permissions.

## Public gateway implementation

- Strict task-v1 parser and schema: implemented.
- Duplicate JSON key rejection: implemented by the Python parser.
- Numeric event-actor and target-policy validation: implemented.
- Target-local Issue/Issue-comment workflow template: implemented.
- Fixed task-type allowlist (test, build, inspect): implemented.
- Target execution: runs only in an opted-in target repository's own Actions workflow.
- Task-v1 does not use a private control repository, central inbox, global scheduler, App credentials, PATs, external runner, MCP server, or hosted service.
- The separate privileged control-plane workflow uses the owner's App only through the protected github-admin Environment for its fixed allowlist; task-v1 never receives those credentials.

## Verification status

The gateway repository's CI validates this repository's own parser, policy, and tests. It does not prove that any other repository has opted in or can execute tasks.

A target repository must independently add its policy, workflow, and fixed scripts, enable Actions, submit a harmless request, and read back the exact workflow run before marking its capability AVAILABLE_VERIFIED.

## Important limitations

- No global queue, priority scheduler, preemption, exactly-once delivery, or automatic stale-run recovery.
- No execution when Actions are disabled in the target repository.
- Matching public Issue/comment events can start a read-only validation run before actor authorization; unauthorized actors cannot reach task execution.
- Task scripts are repository code executed at the requested immutable SHA without secrets. Protect them and make them idempotent.

## Privileged GitHub control plane

- State: `PREPARED_NOT_APPLIED` until the owner configures the `github-admin` Environment and its App ID/private-key values, required reviewer, Prevent self-review, and main-only deployment branch policy.
- Initial executable operation: one-time public MIT template seed only.
- General metadata updates and repository creation from the resulting template are not yet enabled.
- Task-v1 remains read-only and never receives App credentials.
