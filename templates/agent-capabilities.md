# GitHub Agent Capabilities — Standard Contract

This document describes the canonical Gateway installation for this repository. The exact target files are defined by `templates/target-installation-manifest.json` and are copied from one reviewed immutable Gateway commit.

## Routine GitHub collaboration

Use the connected GitHub integration for ordinary Issue/PR collaboration and other routine operations it supports. These operations do not consume target Actions runners.

## Privileged repository administration

Check the live central Gateway capability catalog and exact operation registry before privileged repository-administration mutations. When the user explicitly requests Gateway, or the exact operation is registered and the target is eligible, use the central Gateway Issue Inbox. Do not silently substitute a direct connector/API/CLI mutation.

Public Gateway Inbox requests are allowed only for independently verified public targets. Never send private, internal, or unknown target identifiers or metadata to a public Gateway. Private targets require an authorized private Gateway instance or an explicitly authorized non-Gateway fallback.

The central Gateway API supports only registered, typed operations with operation-specific permissions and resource scope. It is not a generic shell, arbitrary REST/GraphQL proxy, or target-local privileged workflow.

## Repository-local task-v1 execution

The canonical target installation contains:

- `.github/agent-policy.json`
- `.github/workflows/agent-task.yml`
- `.github/agent-tasks/inspect.sh`
- `.github/agent-tasks/test.sh`
- `.github/agent-tasks/build.sh`

The policy uses a reviewed immutable Gateway commit SHA, explicit numeric trusted actor IDs, and exactly `inspect`, `test`, and `build`.

The target repository's own Actions workflow validates Issue/Issue-comment task envelopes and invokes only the fixed repository-owned script for the selected task type. Generic scripts autodetect supported repository conventions and fail closed when no supported convention is detected. Do not customize the canonical scripts per project.

## Security and permissions

- Target task jobs have `contents: read` only.
- Validation and execution receive no repository or Environment secrets.
- No PAT, GitHub App key, installation token, write token, central secret, private control repository, external runner, MCP server, hosted service, permanent worker, or cross-repository dispatch is used for task-v1.
- Authenticated identity comes from `github.actor_id`, not task text.
- The policy, workflow, and scripts stay on the protected default branch and are changed only through the target repository's normal PR governance.
- Task requests use the strict `agent-task:v1` JSON contract with a full immutable target commit SHA that is already merged into the protected default branch.

## Operational availability

Keep the canonical files and policy identical even when Actions are unavailable. Record the observed state:

- `AVAILABLE_VERIFIED`: harmless task completed and exact run/result were read back.
- `AVAILABLE_LIMITED`: standard integration exists but an evidenced organization/plan limitation prevents full operation.
- `NOT_ENABLED`: GitHub Actions are disabled in this repository or by organization policy.
- `NOT_GRANTED`: the requester cannot create the request Issue/comment or a required repository permission is denied.
- `UNVERIFIED`: canonical files exist but no successful end-to-end run/read-back exists.
- `NOT_IMPLEMENTED`: one or more canonical files are missing or differ from the standard.

Record the Gateway SHA, canonical file hashes, task request ID, exact workflow run ID, requested target SHA, conclusion, and result read-back. A file or template alone is not proof of availability.

## Task request format

Submit the following as the complete body of a non-PR Issue or Issue comment, replacing only the unique request ID and full target commit SHA:

```text
agent-task:v1
{
  "schema_version": 1,
  "request_id": "task-20261206-000001",
  "task_type": "inspect",
  "ref": "0123456789abcdef0123456789abcdef01234567"
}
```

Do not add prose, Markdown fences, shell commands, URLs, actor IDs, or extra fields.

## Current central capability examples

- GH-001 workflow dispatch: exact allowlisted workflow path, typed inputs, Actions:write on the exact target installation, and exact run read-back.
- GH-005 guarded branch deletion: exact ref and expected SHA; rejects default/protected branches, active ruleset matches, and open PR references; verifies ref absence.
- GH-006 repository label definitions: list/create/update/delete through the Gateway with Issues:read/write; distinct from applying/removing an existing Issue/PR label.
- GH-012 repository metadata: `rest.repository.metadata.get/update` for Description, complete Topics list, and boolean `is_template`; template flag is live E2E verified.
- GH-014 governance: repository rulesets only; Administration:write; no arbitrary repository settings or Organization/Enterprise governance.
- GH-017 milestones: repository-scoped list/create/update/delete; close via state update; deletion refuses open assigned Issues and verifies absence.
- GH-018 Projects v2: Organization-owned Projects only; requires Organization Projects read/write on the exact Organization plus relevant repository read permissions. Personal user-owned Projects are excluded and use a separate maintainer-only provisioner.

The Gateway mints a short-lived, least-privilege App installation token for the exact target. No App private key, JWT, installation token, PAT, local policy, or privileged Environment is copied into the target repository. Report each operation's exact target, permission scope, terminal result, and read-back.

## Optional Python/PyPI release

- Status: `RELEASE_NOT_IMPLEMENTED` until the target-specific release workflow, independent `release-approval` Environment, protected tag rules, single-repository Release App, adversarial checks, and exact publication read-back are verified.
- Release workflows are not part of standard task-v1 and must be installed only after explicit user authorization.
- Qualification and approval must bind the exact current protected default-branch SHA; never move or overwrite an existing tag.
- A template, preview, or successful qualification alone does not prove a published release.
