# GitHub Projects v2 operations

## Purpose

The Projects v2 capability provisions a private, user-owned planning board populated with a bounded set of Issues from an allowlisted repository. It is separate from task-v1 and from the repository administration control plane.

The executor accepts a fixed, typed request. It does not accept GraphQL documents, API paths, mutation names, arbitrary fields, or shell commands.

## Authentication architecture

Projects v2 GraphQL accepts either a classic PAT with `project` scope or a GitHub App installation access token. This implementation reuses the existing Gateway GitHub App:

- App ID: `6081322`
- App ID variable: `GATEWAY_APP_ID` in the Gateway repository's protected `github-admin` Environment.
- Private key: `GATEWAY_APP_PRIVATE_KEY` in that same Environment.
- Token: minted at runtime by the pinned `actions/create-github-app-token` action; it expires after one hour.
- Token repository scope: only `mojtaba-arvin/github-repository-bootstrap`.
- Token permissions: inherit the App's already-granted installation permissions because Projects v2 authorization is separate from repository Issues permissions. The token must not set an explicit `permissions` subset: doing so can strip the App's Projects authorization. It is still restricted to the single Bootstrap repository, so repository reach remains narrow while the App's granted permissions are preserved.
- The Project itself is user-owned and is deliberately not linked to the repository; therefore the executor does not request Contents permission.
- No PAT, `GATEWAY_PROJECTS_TOKEN`, or long-lived Projects credential is required in the target repository.

The App private key remains only in the Gateway's protected Environment. The installation token is exposed only to the protected Apply job, is not persisted, and is never written to an Issue, artifact, or log. GitHub documents that installation access tokens work with GraphQL and expire after one hour. Some GraphQL mutations may require additional permissions; the executor tests the exact operations and fails closed on authorization errors.

## Security model

1. A trusted owner posts a fixed `gateway-project-v2-remote:v1` request as a comment on Gateway Issue #109.
2. The workflow accepts only the owner numeric actor ID, that exact issue, the exact allowlisted Bootstrap repository, and the canonical request ID/title/Issue list for this initial migration.
3. The workflow pauses at the Gateway repository's protected `github-admin` Environment before minting the App installation token.
4. After approval, it creates a fresh installation token scoped to the Bootstrap repository and Issues:read.
5. The executor re-fetches every requested target Issue, rejecting pull requests and closed Issues.
6. Only fixed GraphQL queries/mutations are executed. The project is created private, with a durable request/digest marker. A matching partial project can be resumed; an unrelated title collision is never adopted.
7. The executor adds missing Issues, creates Priority and Workstream fields when absent, and verifies all nine Issue numbers and field options by reading them back.
8. The installation token is not emitted in workflow output. The Project URL, digest, and read-back evidence appear in the workflow summary.

## Request format

Post this as a comment on [Gateway Issue #109](https://github.com/mojtaba-arvin/github-agent-gateway/issues/109), not in the Bootstrap repository. The protected Gateway workflow uses the App credentials already held in the Gateway Environment and performs the operation against Bootstrap:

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

- Unit tests cover strict target/request validation, duplicate/invalid Issue numbers, GraphQL authorization failure, item creation, field creation, and read-back.
- The real App installation-token run is required before declaring the feature operational.
- The target repository's local Projects v2 workflow remains disabled and must not be used; it is superseded by this Gateway-hosted execution path.

## References

- [GitHub: Using the API to manage Projects](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/using-the-api-to-manage-projects)
- [GitHub: Authenticating as a GitHub App installation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation)
