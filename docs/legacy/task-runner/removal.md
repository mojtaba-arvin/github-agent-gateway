# Remove the gateway from a target repository

> **Audience:** Repository owner removing the separate repository-local task runner. **Status:** This does not remove or uninstall a central GitHub App Gateway fork. See the [documentation map](../../README.md) to identify the workflow being removed.

Removal is a normal target-repository change. No central account, private repository, token, or external service needs cleanup.

1. Open a PR in the target repository.
2. Remove `.github/workflows/agent-task.yml`.
3. Remove `.github/agent-policy.json`.
4. Remove the repository-owned `.github/agent-tasks/` scripts if they are no longer used elsewhere.
5. Remove or update the gateway section in `.github/agent-capabilities.md` and root `AGENTS.md`.
6. Merge the PR through the target repository's normal protection and required checks.
7. Verify that new Issue/comment events no longer start an `Agent task` workflow.

Existing Issues/comments and historical Actions runs remain in GitHub as audit history. Removing the workflow does not delete that history. No App key, PAT, central secret, private control-repository workflow, or runner needs revocation because this gateway does not use them.
