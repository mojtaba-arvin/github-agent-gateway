# GitHub Agent Gateway

A GitHub-native execution layer for AI agents working across repositories where the owner's Gateway GitHub App is installed.

## Architecture invariant

**A consuming repository must not need a Gateway PAT, App private key, installation token, repository secret, Environment secret, or manually maintained credential.** The only prerequisite on a target repository is that the Gateway GitHub App is installed with the required approved permissions and that GitHub Actions/reusable-workflow access is enabled where the selected execution path requires it.

The App private key (`gateway_app_private_key` / `GATEWAY_APP_PRIVATE_KEY`) is stored only in `mojtaba-arvin/github-agent-gateway`, in this repository's protected `github-admin` Environment. All Gateway App credentials remain here. Gateway creates short-lived installation tokens internally, narrows them to the exact target repository and minimum endpoint permissions, and never forwards them to target workflows, agents, artifacts, Issues, or logs.

The target repository owns its own product policy. Gateway owns protocol validation, destination verification, GitHub authentication, permission scoping, API execution, audit, and result reporting. Gateway must not duplicate project-specific policy such as which workflow a repository is allowed to run.

## Important GitHub Actions constraint

A reusable workflow called with `workflow_call` runs in the caller repository's GitHub context. Its `github` context and built-in token belong to the caller. Permissions cannot be elevated through nested reusable workflows, and secrets must be passed by the caller; a secret stored in this Gateway repository's Environment does not automatically flow to a caller's reusable workflow.

Consequently, a reusable workflow alone cannot both:
1. be called from repository `x` with no target-side secret; and
2. use this Gateway repository's private App key to mint a privileged installation token.

This is a platform constraint, not a missing YAML option. Issue [#132](https://github.com/mojtaba-arvin/github-agent-gateway/issues/132) is the architecture gate for proving a GitHub-native ingress that preserves the credential boundary. Do not work around it by asking target repositories to store the App key, JWT, installation token, or PAT. Until the ingress is proven, do not claim that generic privileged cross-repository execution is available.

## Execution paths and current status

1. **Connector-direct GitHub operations:** use the connected GitHub integration for operations it supports.
2. **Legacy target-local workflows:** existing task-v1 and repository-operation templates run in the target repository using its built-in `GITHUB_TOKEN`. They do not use the Gateway App identity and are transitional compatibility paths, not the desired central privileged architecture. Do not add target secrets to them.
3. **Gateway App control plane:** existing protected Gateway workflows use the App credentials stored in this repository's `github-admin` Environment for their currently implemented fixed operations. They are not yet a general cross-repository REST/GraphQL execution service.
4. **Generic REST/GraphQL execution:** planned in [#133](https://github.com/mojtaba-arvin/github-agent-gateway/issues/133) and [#134](https://github.com/mojtaba-arvin/github-agent-gateway/issues/134), dependent on the ingress decision in #132.

For the current connector capability inventory and unsupported operations, see [ChatGPT GitHub Connector capabilities](docs/chatgpt-github-connector-capabilities.md).

For the exact current connector/Codex capability boundary and unsupported operations, see [ChatGPT GitHub Connector capabilities](docs/chatgpt-github-connector-capabilities.md).

## Roadmap

- [#132 — Credential-free target contract and Gateway ingress](https://github.com/mojtaba-arvin/github-agent-gateway/issues/132)
- [#133 — Generic GitHub REST execution](https://github.com/mojtaba-arvin/github-agent-gateway/issues/133)
- [#134 — Generic GitHub GraphQL execution](https://github.com/mojtaba-arvin/github-agent-gateway/issues/134)
- [#135 — Policy-neutral request protocol, audit, replay, and result contract](https://github.com/mojtaba-arvin/github-agent-gateway/issues/135)
- [#136 — Reusable client/wrappers and migration from legacy templates](https://github.com/mojtaba-arvin/github-agent-gateway/issues/136)
- [#137 — GitHub capability and App permission catalog](https://github.com/mojtaba-arvin/github-agent-gateway/issues/137)

## Policy boundary

- Target repository policy decides whether a requested operation is acceptable for that repository.
- Gateway validates request syntax/schema, authenticated actor, target identity, App installation, endpoint permission requirements, payload safety, and idempotency/replay rules.
- Gateway does not maintain per-target workflow-name allowlists or project-specific business rules.
- GitHub's actual App installation grant, repository access, endpoint permissions, branch protection, rulesets, and environment controls remain authoritative.
- Gateway is GitHub-only. No arbitrary external URL, host, shell command, or credential is accepted.

## Credentials and setup

The existing Gateway App credentials belong only in this repository's protected `github-admin` Environment:
- `GATEWAY_APP_ID`: Environment variable.
- `GATEWAY_APP_PRIVATE_KEY`: Environment secret.

The existing `GATEWAY_PROJECTS_TOKEN` is a separate, narrowly scoped `project` classic PAT exception for personal user-owned Projects v2 where the installed App cannot create the personal Project. It is not a general repository API credential and must remain in the Gateway Environment only.

No new token or permission should be configured in target repositories. The exact additional Gateway App permissions, if any, will be derived from the official endpoint catalog in #137 and reported to the owner as a step-by-step setup only after the implementation identifies a real requirement. Do not request every possible permission without an endpoint/use-case justification.

## Projects v2 owner workflow\n\nThe current personal Projects v2 provisioning path remains a separate fixed workflow with a project-only credential exception. See [the owner quick start](docs/projects-v2.md#owner-quick-start-create-a-project-from-issues).\n\n## Development

Python 3.12+; standard library only:

```bash
python3 -m unittest discover -s tests -v
```

All repository code and documentation are English. Changes enter `main` through a PR and must follow the branch/commit policies.
