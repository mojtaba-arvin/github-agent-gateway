# Maintainer-only Personal Projects v2 provisioner

> **Audience:** Upstream maintainer operating the separate personal-account Projects v2 provisioner. **Status:** Narrow owner-specific workflow; not a general Gateway capability and not GH-018. Do not follow this guide when setting up the normal Gateway App. GH-018 is a separate Organization Projects v2 capability authenticated with an App installation token and an explicit Organization Projects permission grant.

## Purpose

This maintainer-only workflow provisions a private, personal-account-owned planning board populated with a bounded set of Issues from one allowlisted repository. It does not implement GH-018, which is limited to organization-owned Projects and uses the Organization Projects App permission.

The executor accepts a fixed, typed request. It does not accept GraphQL documents, API paths, mutation names, arbitrary fields, or shell commands.

## Owner quick start: create a Project from Issues

This is the supported owner-operated path for the **currently deployed** Gateway Projects v2 provisioner. It is intentionally narrow; it is not a public, arbitrary-repository provisioning API.

1. Confirm the target repository and every requested Issue are in scope. The current remote workflow accepts only `mojtaba-arvin/github-repository-bootstrap`, only comments on Gateway Issue [#109](https://github.com/mojtaba-arvin/github-agent-gateway/issues/109), and only the trusted numeric actor ID `6056661` enforced in [the protected workflow](../../.github/workflows/projects-v2-app.yml). All requested Issues must be open Issues in that repository (not pull requests).
2. Configure the credentials described below in this repository's protected `github-admin` Environment. The Projects workflow retains its own protected Environment gate and uses the existing Environment-scoped App key plus the separate project-only PAT; neither belongs in the target repository or in `mojtaba-arvin/commands`. The generic Issue Inbox uses a repository-level App secret and does not depend on this Environment.
3. Open Gateway Issue #109 and add a **comment** containing the exact request envelope below. Use a unique request ID for each new provisioning request. Do not put the request in the target repository, a pull request, or a workflow input.
4. Open **Actions → Gateway Projects v2 App provisioning**. Confirm that the run was triggered by the expected owner comment and that the request identifies the intended target repository, title, and Issue numbers. Approve the pending `github-admin` Environment deployment only after that review. The workflow's protected Environment gate is the authorization checkpoint; a comment by itself does not grant the workflow credentials.
5. Wait for the run to finish with conclusion `success`. Then inspect the completion audit comment on Issue #109 and the workflow summary. Confirm the actual Project URL, private visibility, all requested Issue items, and the Priority/Workstream fields. A queued run, approval, or partial Project creation is not successful completion.

### Exact comment body

Replace the request ID, title, description, and Issue numbers with the values you intend to provision. Keep the marker and JSON keys exact:

```text
gateway-project-v2-remote:v1
{
  "target_repository": "mojtaba-arvin/github-repository-bootstrap",
  "request_id": "project-YYYYMMDD-unique",
  "title": "Repository Engineering Lifecycle Manager",
  "description": "Plan and deliver the repository engineering lifecycle roadmap.",
  "issue_numbers": [19, 20, 21, 22, 23, 24, 25, 26, 27]
}
```

The current deployment is deliberately pinned to the target repository and trusted actor in workflow code. A user of the public Gateway outside that allowlist cannot provision a board merely by changing `target_repository` or `request_id`. Supporting another owner/repository requires a reviewed Gateway change to the authorization and validation contract, workflow conditions, repository-scoped App token, protected Environment, replay protection, and tests. Never accept actor IDs or arbitrary repositories from the comment body.


## Authentication architecture

This target is a **personal-account-owned Project v2**, not an organization-owned Project. GitHub's permission model distinguishes those resources:

- The existing GitHub App (App ID `6081322`) is the primary identity for repository operations. It mints a one-hour installation token scoped to only `mojtaba-arvin/github-repository-bootstrap` with `Issues: read`, used only to fetch and validate the target Issues.
- The real GraphQL test confirmed that the current App installation cannot create a Project under the personal user owner. The installed permission grant contains repository permissions but no Projects permission. GitHub's App Projects automation guidance specifically describes **Organization Projects** permission for organization-owned boards; it does not grant the App installation token authority to create this personal user-owned Project.
- For the personal user-owned Project v2 GraphQL mutations, GitHub currently requires a classic PAT with only the `project` scope. This is a deliberately narrow exception to the Gateway's App-first model.
- Store that PAT only as `GATEWAY_PROJECTS_TOKEN` in the Gateway repository's protected `github-admin` Environment. Never store it in the Bootstrap repository, issue body, workflow input, artifact, or log.
- Use a short expiration (30 days or less) and rotate/revoke it when expired or no longer needed. The PAT is not used for repository reads or writes; the App installation token performs the Bootstrap Issue reads.

The PAT is exposed only to the single protected Apply step that executes Projects GraphQL. Preview receives neither credential. This separate personal Projects workflow uses the Environment-scoped App key while it retains its approval gate. Separately, `GATEWAY_APP_PRIVATE_KEY` is configured as a repository-level Actions secret for the generic Issue Inbox. Keep the values synchronized while this separate maintainer provisioner remains in use. Neither it, its JWT, the App installation token, nor `GATEWAY_PROJECTS_TOKEN` may be copied to the Bootstrap/target repository, `commands`, issue/comments, workflow inputs, artifacts, or logs.

GH-018 is the separate organization-owned path: it uses the Gateway App installation token with Organization Projects:read/write and the necessary repository read permission. It does not use this personal-account PAT flow. Do not silently switch project ownership or infer that one permission model authorizes the other.

## Verified App permission evidence

The protected Gateway workflow inspected the App installation metadata using an App JWT. The installed grant was:

```json
{
  "actions": "write",
  "administration": "write",
  "artifact_metadata": "read",
  "checks": "read",
  "contents": "write",
  "discussions": "write",
  "issues": "write",
  "metadata": "read",
  "pull_requests": "write",
  "statuses": "read",
  "workflows": "write"
}
```

There is no Projects permission in that installation grant. The real user-owned `createProjectV2` mutation returned a permission denial, even after the App token inherited all installed permissions. Do not describe the personal Project workflow as App-only.

## Security model

1. A trusted owner posts a fixed `gateway-project-v2-remote:v1` request as a comment on Gateway Issue #109.
2. The workflow accepts only the owner numeric actor ID, that exact issue, the exact allowlisted Bootstrap repository, and the canonical request ID/title/Issue list for this initial migration.
3. The workflow pauses at the Gateway repository's protected `github-admin` Environment before minting credentials.
4. After approval, it creates a fresh one-repository App installation token for Bootstrap Issues:read.
5. The executor re-fetches every requested target Issue, rejecting pull requests and closed Issues.
6. Only the Project GraphQL step receives `GATEWAY_PROJECTS_TOKEN`; it is checked for presence but never printed, persisted, or copied into outputs.
7. Only fixed GraphQL queries/mutations are executed. The project is created private, with a durable request/digest marker. A matching partial project can be resumed; an unrelated title collision is never adopted.
8. The executor adds missing Issues, creates Priority and Workstream fields when absent, and verifies all Issue numbers and field options by reading them back.

## Required Gateway Environment setup

In `mojtaba-arvin/github-agent-gateway`:

- The separate personal Projects provisioner may continue using the existing `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY` values from the protected `github-admin` Environment until migrated. The Issue Inbox uses repository-level App credentials. Never configure this private key in Bootstrap or another target repository.
- Create a classic PAT at https://github.com/settings/tokens/new with **only** the `project` scope and a short expiration.
- Add the PAT as the `GATEWAY_PROJECTS_TOKEN` secret in this Gateway repository's protected `github-admin` Environment. Do not add it to Bootstrap or any target repository.
- Keep the Environment's owner approval and `main` deployment restriction.

## Request format

Post this as a comment on [Gateway Issue #109](https://github.com/mojtaba-arvin/github-agent-gateway/issues/109), not in the Bootstrap repository:

```text
gateway-project-v2-remote:v1
{
  "target_repository": "mojtaba-arvin/github-repository-bootstrap",
  "request_id": "project-20261207-bootstrap-01",
  "title": "Repository Engineering Lifecycle Manager",
  "description": "Plan and deliver the repository engineering lifecycle roadmap.",
  "issue_numbers": [19, 20, 21, 22, 23, 24, 25, 26, 27]
}
```

This initial remote executor is intentionally allowlisted to this repository and request. Generalizing it requires a separate reviewed contract and is not enabled by accepting arbitrary repository names.

## Project fields

The provisioner creates these single-select fields when missing:

- **Priority:** P0, P1, P2, P3.
- **Workstream:** Program, E1, E2, E3, E4, E5, E6, E7, E8.

The built-in Status field remains GitHub-managed. The provisioner does not guess priority or set Issue statuses; the project manager assigns them during planning.

## Validation

- Unit tests cover strict target/request validation, duplicate/invalid Issue numbers, missing project credential, GraphQL authorization failure, item creation, field creation, and read-back.
- The real App-only attempt is documented and failed specifically at user-owned Project creation; no Project was created.
- The hybrid App + project-only PAT path must pass the real end-to-end read-back before the capability is declared operational.
- The target repository's local Projects v2 workflow remains disabled and must not be used.

## References

- [GitHub: Using the API to manage Projects](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/using-the-api-to-manage-projects)
- [GitHub: Automating Projects using Actions](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/automating-projects-using-actions)
- [GitHub: Choosing permissions for a GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app)
