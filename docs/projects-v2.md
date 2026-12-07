# GitHub Projects v2 operations

## Purpose

The Projects v2 capability provisions a user-owned planning board populated with a bounded set of Issues from the repository that receives the request. It is separate from task-v1 and from the repository administration control plane.

The installed workflow accepts only `agent-project-v2:v1` with the fixed operation `project.create_and_populate`. It does not accept GraphQL documents, API paths, mutation names, arbitrary fields, or shell commands.

## Request contract

Example:

```text
agent-project-v2:v1
{
  "schema_version": 1,
  "request_id": "project-20261207-bootstrap-01",
  "operation": "project.create_and_populate",
  "title": "Repository Engineering Lifecycle Manager",
  "description": "Plan and deliver the repository engineering lifecycle roadmap.",
  "issue_numbers": [19, 20, 21, 22, 23, 24, 25, 26, 27]
}
```

The parser rejects unknown keys, duplicate JSON keys, invalid IDs, duplicate or non-positive issue numbers, more than 50 issues, and payloads larger than 8 KiB. Every requested number must resolve to an open, non-PR Issue in the invoking repository.

## Security model

1. Preview runs with read-only repository access plus the narrow Actions permission needed to hand off a digest-bound apply request.
2. The numeric actor ID is checked against the protected `.github/project-v2-policy.json`.
3. Preview binds the request to repository, default-branch SHA, source event/actor, policy blob SHA, project metadata, and the resolved Issue node IDs.
4. A separate workflow-dispatch run is initiated by `github-actions[bot]`; the apply job pauses at the existing protected `github-admin` Environment.
5. Apply re-fetches the source Issue/comment and every selected Issue, recomputes the digest, and rejects changed state or a replayed request.
6. Only the apply job receives `GATEWAY_PROJECTS_TOKEN`. It is never available to preview, task-v1, request parsing, or untrusted PR code.
7. Only fixed GraphQL queries/mutations are executed. The project is created private and read back. Issue items are added only when absent. The Project itself is not linked to the repository's Projects tab; the selected Issues are its repository references. Priority and Workstream single-select fields are created only when absent.
8. The executor never deletes a project automatically. If provisioning stops after project creation, rerun with the same request only after reviewing the partial state; the request marker allows a project already created by that request to be resumed.

## Credential requirement for personal-account projects

GitHub Projects v2 is managed through GraphQL. For a personal-account-owned Project in this deployment, configure a dedicated **classic personal access token** with only the `project` scope. GitHub currently documents that fine-grained PATs cannot access Projects owned by a user account; classic PATs are therefore required for this user-owned Project flow. The project is deliberately not linked to the repository itself, avoiding any repository Contents permission or `public_repo` scope. Do not add `public_repo`, `repo`, `workflow`, `admin:org`, or unrelated scopes.

Store the token as the `GATEWAY_PROJECTS_TOKEN` secret in the protected `github-admin` Environment of the target repository. Never place it in an Issue, workflow input, repository file, ChatGPT message, or log. The workflow fails closed when the secret is missing. Rotate/revoke the token through GitHub Settings when it expires or is no longer needed.

This is a consciously narrow exception to the Gateway's normal App-installation-token model. Classic PATs are less secure and apply across the user's accessible resources, so keep the token restricted to the single `project` scope, set an expiration, store it only in the protected Environment, and rotate/revoke it promptly. For organization-owned projects, a GitHub App installation with Organization Projects: write may be preferable; that is a separate owner configuration and must be tested before use.

## Install

1. Merge the Gateway implementation.
2. Copy `templates/projects-v2.yml` to `.github/workflows/projects-v2.yml`.
3. Replace the single `REPLACE_WITH_MERGED_GATEWAY_COMMIT_SHA` value under `GATEWAY_SOURCE_SHA` with the exact merged Gateway commit SHA. Do not alter the SHA-format validation guards.
4. Copy `.github/project-v2-policy.example.json` to `.github/project-v2-policy.json`, set `enabled: true`, keep the exact project owner, and review trusted numeric actor IDs.
5. Configure the `github-admin` Environment with required owner review, Prevent self-review, and a main-only deployment branch policy.
6. Add `GATEWAY_PROJECTS_TOKEN` as an Environment secret using the least scopes above.
7. Merge the installation through the target repository's normal PR governance.
8. Submit a fresh request and approve only the apply run whose preview digest, repository, title, and Issue list you reviewed.

## Project fields

The provisioner creates these single-select fields when missing:

- **Priority:** P0, P1, P2, P3.
- **Workstream:** Program, E1, E2, E3, E4, E5, E6, E7, E8.

The built-in Status field remains GitHub-managed. The provisioner does not guess priority or set Issue statuses; the project manager assigns them during planning.

## References

- [GitHub: Using the API to manage Projects](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/using-the-api-to-manage-projects)
- [GitHub GraphQL Projects reference](https://docs.github.com/en/graphql/reference/projects)
