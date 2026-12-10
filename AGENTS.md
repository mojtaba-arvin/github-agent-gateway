# Agent guidance

## Mandatory capability and routing preflight

Before any consequential Gateway action, read:
- [Canonical Gateway capabilities and routing contract](.github/agent-capabilities.md).
- [Agent operating guide](docs/agent/agent-guide.md).
- [Operator fork setup](docs/operator/fork-setup.md) when instance configuration is relevant.
- [Live capability catalog](docs/product/capabilities.md) and the machine-readable operation contract.
- The target repository's own `AGENTS.md`, policies, and governance.

For an existing consumer, resolve the configured Gateway only from `.github/agent-gateway.json`; verify `.github/agent-gateway-skill.json` against that exact immutable source SHA and version. Never infer or default the Gateway repository, use a floating source ref, or submit a request before the mandatory instance, target-identity, visibility, App-installation, actor, and operation-permission checks in the canonical routing contract pass.

Use direct GitHub integration for routine collaboration when supported. Use the central Gateway Issue Inbox for explicitly requested or registered privileged operations. Use target-local task-v1 only for its fixed `inspect`, `test`, and `build` tasks with `contents: read`; never for privileged mutations. A dispatch or preview is not success: verify the correlated terminal result and target read-back.

## Security invariants

- Gateway repository owner, GitHub App owner, and target repository owner are independent. Never infer the target owner from the Gateway owner.
- `GATEWAY_APP_ID` is a repository Actions variable and `GATEWAY_APP_PRIVATE_KEY` is a repository Actions secret only in the operator's Gateway fork. Never place either credential in a target repository. Installation tokens are short-lived, least-privilege, and never exposed to agents, targets, Issues, artifacts, or logs. All ordinary operations use exact target-repository scope; GH-023 alone uses a protected, metadata:read-only installation-wide token to enumerate the verified personal owner's installation inventory, then filters before publishing any result.
- The public Gateway accepts only positively verified public targets. Never disclose private, internal, or unknown target identifiers or metadata to a public Inbox.
- Target repositories own their policies, workflows, branch protections, rulesets, and deployment controls. Never bypass or weaken them.
- Never expose arbitrary URLs/hosts, shell commands, unrestricted GraphQL, or unrestricted network execution.
- Preserve consumer customizations; reconcile known drift explicitly and fail closed on unknown or semantic conflicts.

## Contribution contract

- Read `docs/contributing/branch-naming-policy.md`, `docs/contributing/commit-message-policy.md`, and `.github/REPOSITORY-GOVERNANCE.md` before contributing.
- Link every human-authored branch to a real open Issue; validate branch and commit messages with the repository scripts.
- Open a PR against `main` with `Closes #NUMBER`. Do not force-push, rewrite shared history, bypass rulesets, weaken checks, or fabricate evidence.
- Keep code and documentation in English.
Bootstrap Agent Skills: `.agents/skills/README.md`.
