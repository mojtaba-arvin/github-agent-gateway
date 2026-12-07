# Gateway owner provisioning

This document covers credentials held by the Gateway only. Never configure a Gateway credential in `commands`, Bootstrap, or any target repository.

## Existing Gateway Environment

In `mojtaba-arvin/github-agent-gateway`, use the protected Environment named `github-admin`.

| Name | Type | Purpose |
|---|---|---|
| `GATEWAY_APP_ID` | Environment variable | Existing GitHub App numeric ID |
| `GATEWAY_APP_PRIVATE_KEY` | Environment secret | Signs the App JWT; never exposed to target repositories |
| `GATEWAY_PROJECTS_TOKEN` | Environment secret | Narrow `project`-scope classic PAT exception for personal user-owned Projects v2 only |

The App private key must never be pasted into ChatGPT, Issues/comments, workflow inputs, command arguments, files, artifacts, or logs. GitHub does not reveal a saved secret value; verify only its configured name and Environment.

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

These commands verify only the Gateway Environment configuration; they do not reveal secret values:

```bash
gh variable list --repo mojtaba-arvin/github-agent-gateway --env github-admin
gh secret list --repo mojtaba-arvin/github-agent-gateway --env github-admin
```

If the App ID or private key must be initially configured, use the existing protected Environment:

```bash
gh variable set GATEWAY_APP_ID \
  --repo mojtaba-arvin/github-agent-gateway \
  --env github-admin \
  --body 6081322

gh secret set GATEWAY_APP_PRIVATE_KEY \
  --repo mojtaba-arvin/github-agent-gateway \
  --env github-admin \
  < /path/to/github-app-private-key.pem
```

The PEM is read from the file and sent to GitHub; do not put it in a shell argument or print it. Use a trusted local path and protect the file.

## Personal Projects v2 exception

The current private user-owned Projects v2 board is owned by a personal account. The installed GitHub App was tested and denied the personal `createProjectV2` operation; the App grant does not include a usable personal Projects permission for this operation. The existing `GATEWAY_PROJECTS_TOKEN` classic PAT is restricted to the `project` scope and held only in this Gateway Environment for this specific personal Projects workflow.

Do not expand this PAT with repository scopes. Do not use it for REST repository operations or generic GraphQL execution. Organization-owned Projects may have a different GitHub App permission model and must be tested separately.

## What the owner needs to do next

No new token or target-side secret is requested at this stage. First complete Issue #132's ingress proof and #137's permission catalog. If implementation demonstrates a missing App permission, the exact App setting and installation-approval steps will be provided then. A target repository must never be asked to add a Gateway secret as a workaround.
