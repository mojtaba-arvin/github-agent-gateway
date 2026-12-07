# Gateway owner provisioning

This document covers credentials held by the Gateway only. Never configure a Gateway credential in `commands`, Bootstrap, or any target repository.

## Gateway repository credentials

The Issue Inbox App executor uses repository-level configuration in `mojtaba-arvin/github-agent-gateway`; it does not depend on a GitHub Environment or Required Reviewer.

| Name | Type | Purpose |
|---|---|---|
| `GATEWAY_APP_ID` | Repository Actions variable | Existing GitHub App numeric ID |
| `GATEWAY_APP_PRIVATE_KEY` | Repository Actions secret | Signs the App JWT; never exposed to target repositories |

The separate `GATEWAY_PROJECTS_TOKEN`, if still needed by the legacy personal Projects v2 workflow, remains isolated to the legacy `github-admin` Environment and is not part of Issue Inbox execution. The Issue Inbox does not use that Environment. Legacy fixed administrative/Projects workflows may still consume the Environment-scoped App key during migration; keep that value synchronized with the repository-level secret until those workflows are migrated.

The App private key must never be pasted into ChatGPT, Issues/comments, workflow inputs, command arguments, files, artifacts, or logs. GitHub does not reveal a saved secret value; verify only its configured name and repository/Environment scope.

## Existing App grant

The last recorded live inspection of the Gateway App installation reported these permissions:

- Actions: write
- Administration: write
- Artifact metadata: read
- Checks: read
- Contents: write
- Discussions: write
- Issues: write
- Metadata: read
- Pull requests: write
- Statuses: read
- Workflows: write

This is historical verified evidence, not a guarantee of the current App registration or every target installation. Before enabling a capability, verify the live App registration permission and that the installation accepted the permission update and includes the exact target repository.

Do not request every GitHub permission by default. Issue #137 will produce the endpoint-to-permission catalog. Add only permissions required by approved capability scope. Installation tokens must be narrowed to one target repository and the smallest required permission set; GitHub will reject permissions not granted to the App installation.

## Installation coverage

The Gateway App must be installed on every repository that should be a valid target. If installation selection is restricted to selected repositories, add each new repository through GitHub App installation settings. A token cannot access a repository that the installation does not include.

The request executor must verify installation coverage at runtime. Do not rely solely on an old inventory or on the fact that the App is installed on the Gateway repository.

## Terminal verification

These commands verify repository-level Gateway App configuration; they do not reveal secret values:

```bash
gh variable list --repo mojtaba-arvin/github-agent-gateway
gh secret list --repo mojtaba-arvin/github-agent-gateway
```

If the App ID or private key must be initially configured, configure them at repository scope:

```bash
gh variable set GATEWAY_APP_ID \
  --repo mojtaba-arvin/github-agent-gateway \
  --body 6081322

gh secret set GATEWAY_APP_PRIVATE_KEY \
  --repo mojtaba-arvin/github-agent-gateway \
  < /path/to/github-app-private-key.pem
```

The PEM is read from the file and sent to GitHub; do not put it in a shell argument or print it. Use a trusted local path and protect the file. If the key currently exists only as an Environment secret, GitHub will not return its value; re-upload the original PEM file as the repository secret. Do not copy secret values through Issues or chat.

## Personal Projects v2 exception

The current private user-owned Projects v2 board is owned by a personal account. The installed GitHub App was tested and denied the personal `createProjectV2` operation; the App grant does not include a usable personal Projects permission for this operation. The existing `GATEWAY_PROJECTS_TOKEN` classic PAT is restricted to the `project` scope and held only in the legacy `github-admin` Environment for this specific personal Projects workflow.

Do not expand this PAT with repository scopes. Do not use it for REST repository operations or generic GraphQL execution. Organization-owned Projects may have a different GitHub App permission model and must be tested separately.

## What the owner needs to do next

No new token or target-side secret is requested. Verify the live GitHub App grant and installation scope against the enabled Gateway capability before adding permissions. A target repository must never be asked to add a Gateway secret as a workaround.
