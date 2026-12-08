# GitHub Agent Gateway

A GitHub-native execution layer for AI agents working across repositories where the owner's Gateway GitHub App is installed.

## Architecture invariant

**A consuming repository must not need a Gateway PAT, App private key, installation token, repository secret, Environment secret, or manually maintained credential.** The only prerequisite on a target repository is that the Gateway GitHub App is installed with the required approved permissions and that GitHub Actions/reusable-workflow access is enabled where the selected execution path requires it.

The App private key (`GATEWAY_APP_PRIVATE_KEY`) is stored only as a repository-level Actions secret in `mojtaba-arvin/github-agent-gateway`; `GATEWAY_APP_ID` is a repository Actions variable. The Issue Inbox apply workflow does not require an Environment or Required Reviewer. All Gateway App credentials remain here. Gateway creates short-lived installation tokens internally, narrows them to the exact target repository and minimum endpoint permissions, and never forwards them to target workflows, agents, artifacts, Issues, or logs.

The target repository owns its own product policy. Gateway owns protocol validation, destination verification, GitHub authentication, permission scoping, API execution, audit, and result reporting. Gateway must not duplicate project-specific policy such as which workflow a repository is allowed to run.

## Important GitHub Actions constraint

A reusable workflow called with `workflow_call` runs in the caller repository's GitHub context. Its `github` context and built-in token belong to the caller. Permissions cannot be elevated through nested reusable workflows, and secrets must be passed by the caller; a secret stored in this Gateway repository's Environment does not automatically flow to a caller's reusable workflow.

Consequently, a reusable workflow alone cannot both:
1. be called from repository `x` with no target-side secret; and
2. use this Gateway repository's private App key to mint a privileged installation token.

This is a platform constraint, not a missing YAML option. The selected no-external-runtime ingress is a Gateway-owned Issue Inbox: ChatGPT submits a versioned request using its existing GitHub Connector; a Gateway-owned Actions workflow validates it and invokes the App-backed executor. Do not work around the credential boundary by asking target repositories to store the App key, JWT, installation token, or PAT. Do not claim successful target operations until exact-head CI and a live post-merge smoke test verify the end-to-end path.

## Execution paths and current status

1. **Connector-direct GitHub operations:** use the connected GitHub integration for operations it supports.
2. **Legacy target-local workflows:** existing task-v1 and repository-operation templates run in the target repository using its built-in `GITHUB_TOKEN`. They do not use the Gateway App identity and are transitional compatibility paths, not the desired central privileged architecture. Do not add target secrets to them.
3. **Gateway App control plane:** the Gateway-owned Issue Inbox validates authenticated requests and uses the repository-level App credentials to execute the registered cross-repository REST/GraphQL operations.
4. **Gateway Issue Inbox:** permission-resolved generic REST and repository-bound generic GraphQL read operations execute centrally through the Gateway GitHub App. The supported surface is defined by `gateway/api_contract.py` and `docs/gateway/github-app-capabilities.json`; live App permissions and exact-head CI remain prerequisites.

For the client-neutral request/result contract, see [Gateway Protocol v1](docs/protocol/gateway-protocol-v1.md) and its [request schema](schemas/gateway-protocol-v1.schema.json) and [result schema](schemas/gateway-protocol-result-v1.schema.json). For the authoritative permission and API contract source map, see [GitHub App permissions](docs/gateway/github-app-permissions.md). For ChatGPT-specific Connector inventory, see [ChatGPT integration specifications](docs/integrations/chatgpt/README.md). The provider-neutral [Developer Agent requirements](docs/agent-capabilities/developer-agent-capabilities.json) and [Gateway GitHub App capability contract](docs/gateway/github-app-capabilities.json) live in separate directories.

## Roadmap

The Gateway implementation scope is the 16-capability GitHub App contract in [Gateway capability contracts](docs/gateway/github-app-capabilities.json). Environment inspection and all Actions Secrets/Variables management are intentionally excluded from the Issue Inbox. Issues #132–#137 record the historical ingress, protocol, REST/GraphQL, permission-catalog, and migration workstream. Current implementation status is maintained in the Gateway capability contract, pull requests, tests, and live evidence.

## Policy boundary

- Target repository policy decides whether a requested operation is acceptable for that repository.
- Gateway validates request syntax/schema, authenticated actor, target identity, App installation, endpoint permission requirements, payload safety, and idempotency/replay rules.
- Gateway does not maintain per-target workflow-name allowlists or project-specific business rules.
- GitHub's actual App installation grant, repository access, endpoint permissions, branch protection, rulesets, and environment controls remain authoritative.
- Gateway is GitHub-only. No arbitrary external URL, host, shell command, or credential is accepted.

## Credentials and setup

The Gateway App credentials belong only in this repository at repository scope:
- `GATEWAY_APP_ID`: repository Actions variable.
- `GATEWAY_APP_PRIVATE_KEY`: repository Actions secret.

The Issue Inbox does not expose any Actions Secrets or Variables management operation. The separate `GATEWAY_PROJECTS_TOKEN`, if still needed for the legacy personal Projects v2 workflow, remains isolated in the legacy `github-admin` Environment; that Environment is not used by the Issue Inbox App executor.

The existing `GATEWAY_PROJECTS_TOKEN` is a separate, narrowly scoped `project` classic PAT exception for personal user-owned Projects v2 where the installed App cannot create the personal Project. It is not a general repository API credential and remains isolated to the legacy `github-admin` Environment used only by that Projects workflow.

No new token or permission should be configured in target repositories. The exact additional Gateway App permissions, if any, will be derived from the official endpoint catalog in #137 and reported to the owner as a step-by-step setup only after the implementation identifies a real requirement. Do not request every possible permission without an endpoint/use-case justification.

## Projects v2 owner workflow\n\nThe current personal Projects v2 provisioning path remains a separate fixed workflow with a project-only credential exception. See [the owner quick start](docs/projects-v2.md#owner-quick-start-create-a-project-from-issues).\n\n## Development

Python 3.12+; standard library only:

```bash
python3 -m unittest discover -s tests -v
```

All repository code and documentation are English. Changes enter `main` through a PR and must follow the branch/commit policies.
