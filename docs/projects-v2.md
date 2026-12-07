# GitHub Projects v2 operations

## Purpose

The Projects v2 capability provisions a private, user-owned planning board populated with a bounded set of Issues from an allowlisted repository. It is separate from task-v1 and from the repository administration control plane.

The executor accepts a fixed, typed request. It does not accept GraphQL documents, API paths, mutation names, arbitrary fields, or shell commands.

## Authentication architecture

This target is a **personal-account-owned Project v2**, not an organization-owned Project. GitHub's permission model distinguishes those resources:

- The existing GitHub App (App ID `6081322`) is the primary identity for repository operations. It mints a one-hour installation token scoped to only `mojtaba-arvin/github-repository-bootstrap` with `Issues: read`, used only to fetch and validate the target Issues.
- The real GraphQL test confirmed that the current App installation cannot create a Project under the personal user owner. The installed permission grant contains repository permissions but no Projects permission. GitHub's App Projects automation guidance specifically describes **Organization Projects** permission for organization-owned boards; it does not grant the App installation token authority to create this personal user-owned Project.
- For the personal user-owned Project v2 GraphQL mutations, GitHub currently requires a classic PAT with only the `project` scope. This is a deliberately narrow exception to the Gateway's App-first model.
- Store that PAT only as `GATEWAY_PROJECTS_TOKEN` in the Gateway repository's protected `github-admin` Environment. Never store it in the Bootstrap repository, issue body, workflow input, artifact, or log.
- Use a short expiration (30 days or less) and rotate/revoke it when expired or no longer needed. The PAT is not used for repository reads or writes; the App installation token performs the Bootstrap Issue reads.

The PAT is exposed only to the single protected Apply step that executes Projects GraphQL. Preview receives neither credential. The Gateway App private key (`GATEWAY_APP_PRIVATE_KEY`) is configured and consumed only in this Gateway repository's protected `github-admin` Environment. Neither it, its JWT, the App installation token, nor `GATEWAY_PROJECTS_TOKEN` may be copied to the Bootstrap/target repository, `commands`, task-v1, issue/comments, workflow inputs, artifacts, or logs.

For an organization-owned Project, a separate design may use the App installation token with Organization Projects:write and the appropriate repository read permissions. Do not silently switch project ownership or assume that permission applies to personal Projects.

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

- Keep `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY` as the existing App credentials **only in this Gateway repository's protected `github-admin` Environment**. Never configure this private key in Bootstrap or another target repository.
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
