# Fork and operator setup

This guide configures an independent Gateway instance. Every value belongs to the person or organization operating the fork. Do not reuse the upstream project's App ID, private key, actor ID, installation, or secrets.

## Ownership and Personal-first operation

A Personal GitHub account is sufficient to operate Gateway and manage Personal-owned target repositories. Organization ownership is optional; use it only when you need Organization team/governance features or GH-018.

The Gateway repository owner, GitHub App owner, and target repository owner are separate identity surfaces. The App must be installable on and explicitly authorized for each target. Do not assume the Gateway owner grants access to targets.

Moving the Gateway repository is an operator-side deployment change. Re-verify the Gateway App installation, Actions variables/secrets, Environments, workflow permissions, actor policy, and Issue Inbox after transfer. Do not move Personal-owned target repositories just because the Gateway repository moved.

The CLI adapter currently accepts an owner/name Gateway locator. Transfer transparency requires either a stable repository-ID resolver or verified GitHub redirect compatibility for the existing locator. This has not yet been live-verified; do not claim clients need no configuration change until an end-to-end transfer acceptance test proves it.

## 1. Fork the repository

1. Fork this repository into the GitHub account or organization that will own the Gateway.
2. Keep the default branch named `main`, unless you deliberately update the workflow references and documentation.
3. Enable GitHub Actions for the fork.
4. Review `.github/control-plane-policy.json`. Set `owner` to the account or organization that owns the fork, set `trusted_actor_ids` to the numeric GitHub user IDs allowed to submit privileged requests, and keep `target_visibility_policy` as `auto` unless you deliberately want a stricter `public-only` policy.
5. Keep only actor IDs you intentionally trust. An allowlisted actor can request every operation enabled by the Gateway and the App's installation grant; this is an administrative trust decision.

Obtain your numeric user ID with an authenticated GitHub CLI session:

```bash
gh auth status
gh api user --jq .id
```

Commit the fork-local policy change to the fork's default branch. The other fields in `.github/control-plane-policy.json` support optional legacy/template workflows; they are not required for the central Issue Inbox. Review or disable those legacy workflows rather than copying upstream seed-repository settings into your fork.

## 2. Create your own GitHub App

In the account or organization that owns the Gateway fork:

1. Open **Settings → Developer settings → GitHub Apps → New GitHub App**.
2. Choose a unique name and a homepage URL that you control.
3. Disable webhook delivery if the App creation form offers a webhook toggle. The Issue Inbox is driven by GitHub Actions in the Gateway repository; it does not need an App webhook endpoint.
4. Configure repository permissions for the capability groups you intend to use. Start with the smallest set; do not grant every permission simply because it appears in the catalog.
5. Generate and securely download a private key. Store the PEM in a password manager or another protected location.
6. Install the App on the Gateway fork itself; the Issue Inbox mints a Gateway-repository control-plane token for Issue, queue, and cleanup operations. Also install the App on the repositories that will be targets. If you choose selected repositories, add each target explicitly.

### Permission selection

The full endpoint-level map and official GitHub references are in [GitHub App permissions](../reference/gateway/github-app-permissions.md). This is a feature summary, not a request for blanket grants:

| Feature | GitHub App permission |
|---|---|
| All repository operations | Metadata: read |
| Workflow dispatch | Actions: write; Contents: read |
| GH-025: fixed NEW_WORK_PAUSED process flag | Actions: read for get; Actions: write for high-risk set |
| Workflow run lookup / cancellation | Actions: read / write |
| Labels, Issues, milestones | Issues: read / write |
| Tags, Releases, approved Contents and ref operations | Contents: read / write |
| Check-run diagnostics | Checks: read |
| Deployment visibility | Deployments: read |
| Environment metadata inspection | Actions: read |
| Guarded deletion of unused Environments | Administration: write; Contents: read and Deployments: read for reference/deployment preflight |
| Repository ruleset inspection | Administration: read |
| Repository metadata description/Topics update and ruleset mutation | Administration: write |
| Inline PR review comments | Pull requests: write |
| GH-018: Organization-owned Projects v2 | Organization-level Projects: read / write, plus the required repository read permission; install/authorize the App for the Organization |

A feature may need more than one permission. GH-005 branch deletion, for example, needs Contents: write, Administration: read, and Pull requests: read. GH-025 is limited to the fixed non-secret NEW_WORK_PAUSED boolean; it does not expose general Actions variable or secret management. GH-018 uses an organization-level Projects permission and is limited to organization-owned Projects; it is not the personal Projects workflow. Configure and approve that organization permission only if you intend to use GH-018. GH-018 is not available for personal user-owned Projects. The separate maintainer-only Personal Projects provisioner uses a different user-authorized PAT flow and is not part of a normal Gateway fork.

After changing App permissions, approve the updated permissions on the App installation. The installation grant is the actual ceiling; Gateway cannot elevate it. The Gateway Inbox fails closed if the Gateway-repository installation or any required control-plane permission is missing; it does not fall back to the Actions `GITHUB_TOKEN`.

## 3. Configure the Gateway fork credentials

The App credentials belong in the Gateway fork only:

- Repository Actions variable: `GATEWAY_APP_ID` — your App's numeric ID.
- Repository Actions secret: `GATEWAY_APP_PRIVATE_KEY` — the PEM private key you generated.

Using GitHub CLI, set the fork name and App values in your own terminal. Replace the placeholders; do not paste a private key into a command argument.

```bash
GATEWAY_REPO="YOUR_GITHUB_OWNER/github-agent-gateway"
GATEWAY_APP_ID="YOUR_GITHUB_APP_ID"
APP_PRIVATE_KEY_FILE="/secure/path/to/your-app-private-key.pem"

gh auth status
gh variable set GATEWAY_APP_ID --repo "$GATEWAY_REPO" --body "$GATEWAY_APP_ID"
gh secret set GATEWAY_APP_PRIVATE_KEY --repo "$GATEWAY_REPO" < "$APP_PRIVATE_KEY_FILE"
gh variable list --repo "$GATEWAY_REPO"
gh secret list --repo "$GATEWAY_REPO"
```

The final two commands verify names and scope only; GitHub does not reveal saved secret values. Never put the PEM, JWT, or installation token in a target repository, Issue, workflow input, artifact, agent prompt, or log.

### Optional dedicated release App profile

Use this profile only when one target needs privileged release operations that should not be granted to the central all-repository Gateway App. The current protected workflow selects it only when the exact target matches `GATEWAY_RELEASE_TARGET_REPOSITORY` and the operation is one of `workflow.dispatch`, `rest.environments.create`, `rest.environments.update`, `rest.rulesets.create`, or `rest.rulesets.update`. No request field can select an App.

Create a second GitHub App under the account that owns the Gateway. Disable webhooks and subscribe to no events. Install it on the single target repository only. For the PrefetchGuard release setup, the intended target is `mojtaba-arvin/prefetchguard`.

Grant only these repository permissions:

| Permission | Access | Reason |
|---|---|---|
| Metadata | Read-only | Required repository identity |
| Actions | Read and write | Environment policy read-back and workflow dispatch |
| Administration | Read and write | Environment create/update and repository ruleset mutation |
| Contents | Read-only | Workflow/repository preflight for dispatch |

Do not grant Contents: write, Secrets, Variables, Deployments, Pull requests, Issues, or Organization permissions for this profile. The workflow mints a one-repository installation token and requests only the operation-specific subset from the contract.

Configure these values in the **Gateway repository** (not the target repository):

- Actions variable `GATEWAY_RELEASE_APP_ID`: the new App's numeric App ID.
- Actions secret `GATEWAY_RELEASE_APP_PRIVATE_KEY`: the PEM private key for that App.
- Actions variable `GATEWAY_RELEASE_TARGET_REPOSITORY`: exact owner/repository, for example `mojtaba-arvin/prefetchguard`.

The profile is fail-closed: when the exact target/operation selects this profile but the App ID or private key is missing, the workflow fails and does not fall back to the central App. If the target does not match or the operation is not in the allowlist, the central App path remains unchanged. The App private key stays only in the Gateway repository; never add it to PrefetchGuard or any other consumer repository.

No target repository needs a Gateway PAT, private key, installation token, Actions secret, or Environment secret.

## 4. Check Actions settings

In the Gateway fork:

- Confirm Actions are enabled.
- Confirm the repository is allowed to run the actions referenced by its workflows (for example checkout, setup-python, and create-github-app-token). If your organization restricts Actions, allow the exact referenced actions and versions.
- Keep the workflows' explicit job-level permissions. Do not grant broad write permissions to the workflow token as a workaround.
- Keep the default branch and workflow paths consistent with the checked-in files.

The Issue Inbox does not require a GitHub Environment, a Required Reviewer, or an approval secret to mint the App token. Authorization is enforced by the trusted actor policy, operation registry, App installation, and GitHub's own permissions and repository protections.

## 5. Public and private target policy

The Gateway determines the visibility of the Gateway repository itself at runtime. A public Gateway accepts only targets verified as public, regardless of the policy value; it cannot be configured to operate on private targets. A private fork with `target_visibility_policy: auto` may use private targets because it is an independently controlled installation with its own App and credentials. Set `public-only` if you want your private fork to manage public targets only.

Do not submit private repository identifiers to the public upstream Issue Inbox. GitHub makes a public Issue visible immediately on creation; the automated screen and cleanup are defense-in-depth, not a way to make public Issue transport private.

## 6. Install the App on target repositories

For each repository that should be managed:

1. Install your App on that exact repository.
2. Confirm the installation selection includes it.
3. Grant only the permissions required by the operations you intend to expose.
4. Keep target-owned branch protection, rulesets, environment approvals, and product policy in place.

Do not install the upstream author's App unless you explicitly intend to use that independent service. Your fork must use your own App and credentials.

## 7. Run a first safe request

After the fork's workflows and App configuration are ready, submit a metadata read request as described in the [User guide](user-guide.md). Start with `rest.repository.metadata.get` against a target repository where your App is installed.

Confirm all of the following:

- The request Issue was opened in your Gateway fork.
- The actor is allowed by your fork-local `trusted_actor_ids`.
- A `gateway-preview:v1` comment appears.
- The Apply workflow runs in your fork.
- A `gateway-result:v1` comment reports `status: ok`.
- The returned repository identity is the intended target.

A preview or workflow dispatch alone is not acceptance. Do not move to writes until the read path is verified.

## 8. Upgrade and backup

This section is the canonical upgrade procedure for every Gateway fork. Do not follow older repository-local task-runner or target-local administrative templates as an installation or upgrade path.

- Keep your fork's App ID, private key, and actor allowlist independent from upstream.
- When syncing upstream changes, inspect workflow changes, permission changes, schema changes, and `gateway/api_contract.py` before merging.
- Re-run the first-request smoke test after changes to authentication, workflows, schemas, actor authorization, or permission mapping.
- Back up the App private key securely outside Git. If it is lost, rotate it through GitHub App settings and update the fork's Actions secret.
- Re-check the installed App permission grant after changing the capability set.

## What a fork does not inherit

A fork does not inherit the upstream owner's App registration, installation, repository secrets, trusted actor IDs, organization membership, external service configuration, or operational evidence. Each operator must configure and verify their own instance. Some capability groups are code-implemented but not yet independently live-verified; see the [capability status](../product/capabilities.md).
