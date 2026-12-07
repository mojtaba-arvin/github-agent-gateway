# Control-plane owner provisioning

The privileged control-plane workflows run only after the existing `github-admin` Environment in `mojtaba-arvin/github-agent-gateway` is configured and its owner approval gate is satisfied. The existing Gateway App private key (`GATEWAY_APP_PRIVATE_KEY`) is stored and consumed only in this Gateway repository's protected Environment. Never configure it in `commands` or a target repository, or paste it into ChatGPT, Issues/comments, workflow inputs, command arguments, or repository files.

## Existing GitHub App

Use the owner's existing GitHub App. Do not create another App merely for this workflow.

Verify that it is installed on the following repositories:
- mojtaba-arvin/github-agent-gateway
- mojtaba-arvin/commands
- newly created repositories (installation selection must include all repositories, or the new repository must be added before the workflow can continue)

Required App repository permissions:
- Administration: Read and write
- Contents: Read and write

The workflow creates narrowly scoped installation tokens at runtime:
- Gateway seed operation: Administration:write + Contents:read on github-agent-gateway.
- Private payload checkout: Contents:read on commands.
- New template population: Administration:write + Contents:write on github-project-template.

The App must already have these permissions approved on its installation. The workflow never prints or persists the private key or installation tokens.

The App's **Repository permissions → Administration** setting must be **Read and write**, and the existing installation must have accepted that permission update. This is an App-level permission, separate from the workflow's `GITHUB_TOKEN` permission list. If installation-token creation fails with HTTP 422 and `The permissions requested are not granted to this installation`, verify the App permission and approve the pending installation-permission update before retrying.

One-time setup in GitHub: **Settings → Developer settings → GitHub Apps → select the App whose ID is configured as `GATEWAY_APP_ID` → Permissions & events → Repository permissions → Administration: Read and write → Save changes**. Then follow GitHub's prompt to approve the permission update for the existing installation. Do not create a replacement App or rotate the private key solely for this permission change. Keep the existing repository selection; the workflow still mints tokens scoped to `github-agent-gateway` only.

### Why the ordinary `GITHUB_TOKEN` cannot update repository metadata

GitHub's Actions `GITHUB_TOKEN` permission model does not expose an `administration` permission. Adding `administration: write` under a workflow or job `permissions:` block is not a supported way to grant it. The built-in token therefore cannot authorize the repository metadata endpoints used here:

- `PATCH /repos/{owner}/{repo}` to change the repository description;
- `PUT /repos/{owner}/{repo}/topics` to replace repository topics.

Both endpoints require the GitHub App's repository-level **Administration: write** permission. This is why the workflow keeps its ordinary `GITHUB_TOKEN` read-limited for request validation, dispatch, and audit, then—only after the protected Environment gate—mints a short-lived installation token with `permission-administration: write`. That token is restricted to the single `github-agent-gateway` repository. The App's installation permission is the authority; the job's `GITHUB_TOKEN` permissions are not elevated.

## Configure the GitHub Environment

In mojtaba-arvin/github-agent-gateway:

1. Open Settings → Environments → New environment.
2. Name it exactly github-admin.
3. Add a required reviewer: the owner account (numeric user ID 6056661).
4. Enable Prevent self-review.
5. Restrict deployment branches to a custom branch policy containing only main.
6. Add Environment variable GATEWAY_APP_ID with the numeric ID of the existing GitHub App.
7. Add Environment secret GATEWAY_APP_PRIVATE_KEY with the App's private key PEM.
8. Save the Environment.

The workflow checks the Environment's required reviewer, Prevent self-review, exact main-only branch policy, and App installation ID before minting any write-capable token. If any check fails, it stops before the write token is created.

For a terminal-based setup, run these from a trusted Mac/Linux shell. The PEM is read from the local file and is sent directly to GitHub's Environment-secret API; never print it or put it in a command argument:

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

Verify the non-secret variable and secret name (GitHub does not reveal secret values):

```bash
gh variable list --repo mojtaba-arvin/github-agent-gateway --env github-admin
gh secret list --repo mojtaba-arvin/github-agent-gateway --env github-admin
```

These are **repository Environment** settings in `mojtaba-arvin/github-agent-gateway` only. For a personal-account owner such as `mojtaba-arvin`, do not use `gh secret set --org`; the account is not an Organization. The metadata workflow reuses these exact `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY` names inside this Gateway Environment. Do not create a second `metadata-admin` Environment, duplicate the private key, or copy it to a target repository.

## Submit a repository metadata update

The currently enabled metadata executor is intentionally limited to `mojtaba-arvin/github-agent-gateway`; another repository name is rejected. Create a new Issue with a complete `agent-admin:v1` request. The following copyable example updates both the About description and Topics. Generate a fresh request ID for each distinct operation:

```bash
REQUEST_ID="metadata-$(date -u +%Y%m%d%H%M%S)"
cat > /tmp/metadata-request.txt <<EOF
agent-admin:v1
{
  "schema_version": 1,
  "request_id": "${REQUEST_ID}",
  "operation": "repository.update_metadata",
  "repository": "mojtaba-arvin/github-agent-gateway",
  "description": "A GitHub-native gateway for policy-controlled AI-assisted repository operations, with validated task execution and a protected GitHub App control plane for narrowly scoped administrative actions.",
  "topics": [
    "ai-agents",
    "agent-workflows",
    "chatgpt",
    "developer-experience",
    "genai",
    "gateway",
    "github-actions",
    "github-automation",
    "repository-automation",
    "task-validation",
    "workflow-templates"
  ]
}
EOF

gh issue create \
  --repo mojtaba-arvin/github-agent-gateway \
  --title "Update Gateway repository description and topics" \
  --body-file /tmp/metadata-request.txt
```

The `Gateway control-plane preview` workflow validates the owner actor and request, reads the current metadata, and publishes a digest-bound preview before dispatching apply as `github-actions[bot]`. Inspect the **Gateway privileged control-plane apply** run and approve its deployment in the protected `github-admin` Environment. After approval, apply re-fetches the source request, verifies the digest and before-state, performs only the requested fixed metadata writes, reads the exact values back, attempts and verifies rollback on failure, and posts a sanitized audit comment. A completed request ID cannot be replayed.

The App private key never belongs in the Issue body or terminal arguments. The ordinary `GITHUB_TOKEN` is not elevated; the short-lived App installation token is minted only after the Environment approval. Supporting metadata updates on additional repositories requires a separately reviewed executor change, not a caller-selected target.


## Run the one-time seed request

After the control-plane workflow PR is merged and the Environment is configured, create a non-PR Issue in github-agent-gateway with this exact body:

    agent-admin:v1
    {"schema_version":1,"request_id":"seed-20261206-000001","operation":"repository.publish_template_seed"}

The preview workflow validates the owner actor and request, then dispatches the apply workflow using GITHUB_TOKEN. The apply workflow must appear as initiated by github-actions[bot]; it pauses at the github-admin Environment for owner approval.

Approve only after reviewing the workflow run summary. The executor creates github-project-template as a public MIT Template Repository, copies only the allowlisted clean template payload from the pinned private commands commit, verifies all managed file hashes and repository metadata, and restores the Gateway's original is_template setting.

If the bot dispatch actor is not github-actions[bot], the apply job is skipped before accessing Environment secrets. If App permissions or repository installation scope are insufficient, the workflow fails closed with the exact failing step.

## Recovery

If a run fails after the target repository is created, do not rerun the same request blindly. Inspect the target repository and the run logs. The executor refuses to overwrite an existing target. If Gateway remains marked as a template after an interrupted run, restore its original setting only after confirming the target creation state.
