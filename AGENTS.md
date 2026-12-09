# Agent guidance

## Primary user documentation

- Read `docs/agent/agent-guide.md` before submitting any Gateway request.
- Read `docs/operator/fork-setup.md` for fork-local operator configuration.
- Read `docs/product/capabilities.md` and the machine-readable contract before claiming an operation is supported.
- Read the target repository's own `AGENTS.md` and local policy before consequential operations.

## Repository contribution contract

- Read `docs/contributing/branch-naming-policy.md`, `docs/contributing/commit-message-policy.md`, and `.github/REPOSITORY-GOVERNANCE.md` before creating branches, commits, or pull requests.
- Every human-authored task branch must be linked to a real open Issue and match the canonical pattern. Validate it with `python3 scripts/check_branch_name.py <branch>`.
- Validate each commit message with `python3 scripts/check_commit_message.py --message 'type(scope): summary'`.
- Open a pull request against `main`; include `Closes #NUMBER` in its body.
- Do not rewrite shared/merged history, force-push, bypass rulesets, weaken checks, or fabricate review/CI evidence.
- Keep documentation and code in English.

## Gateway security invariants

- Gateway is Personal-first: a Personal account and Personal-owned target repositories are sufficient for essential repository-scoped capabilities; no Organization is required.
- Organization ownership is optional. GH-018 is an Organization-only Projects capability and requires an Organization-owned Project, a target repository owned by that same Organization, and the approved Organization Projects App grant. Do not let GH-018 constrain ordinary repository operations.
- Gateway repository owner, GitHub App owner, and target repository owner are independent. Never infer the target owner from the Gateway owner.
- Moving the Gateway repository must not require moving Personal-owned target repositories or changing their ownership/configuration. Treat App installation, Actions settings/secrets, Environments, and Issue Inbox checks as operator-side transfer acceptance.
- Consumer transfer compatibility must preserve the configured Gateway instance locator through a stable repository-ID resolver or verified GitHub redirect. Transfer transparency is not live-verified until an end-to-end acceptance test proves it.

- Each fork operator owns and configures their own GitHub App, App ID, private key, and trusted actor allowlist.
- `GATEWAY_APP_ID` is stored only as a repository Actions variable in the Gateway fork; `GATEWAY_APP_PRIVATE_KEY` is stored only as a repository Actions secret in that same fork. Never require Gateway credentials in target repositories.
- Gateway mints short-lived installation tokens scoped to one exact target repository and minimum endpoint permissions. Never expose them to agents, target workflows, Issues, artifacts, or logs.
- The target repository owns product policy, workflow policy, branch protections, rulesets, and deployment controls. Gateway must not hardcode a target's business rules.
- Gateway validates the request envelope, authenticated actor, target identity, App installation, endpoint permission, payload safety, replay state, and result integrity.
- The public upstream Gateway is strictly public-target-only: it determines its own repository visibility at runtime and rejects private or unverified targets before minting an App token. A private Gateway fork is independently controlled and may use private targets under its own policy; the public upstream must never be configured to allow private targets.
- **Mandatory agent preflight — before creating any Gateway request Issue:** require the explicit operator instance configuration from `schemas/gateway-instance-config-v1.schema.json` (repository locator, numeric repository ID, operator App ID, immutable SHA, expected visibility, and Skill version). Run the read-only `gateway.instance_cli` discovery or the qualified `gateway.protocol_cli` adapter; both verify the Gateway by repository ID, the configured locator's resolved identity, pinned source/Skill, target visibility, exact target ID, App installation identity, and operation-specific minimum permissions. Never create an Inbox Issue when discovery is missing or returns any `GATEWAY_*` failure. Independently verify the visibility of both the exact Gateway repository and exact target repository using authenticated GitHub repository metadata. If the Gateway is public, create a request only when the target is positively verified `public`. If the target is `private`, `internal`, inaccessible, or its visibility cannot be verified, do not create or comment on any Issue in the public Gateway; use an authorized direct GitHub integration or the operator's private Gateway fork. Never use the public upstream as a fallback. Do not rely on post-creation screening/redaction to prevent disclosure: a public Issue is visible immediately. This check is a client/agent responsibility as well as a server-side defense-in-depth rule.
- Never expose arbitrary external URLs, hosts, shell commands, unrestricted GraphQL, or unrestricted network execution.
- Do not route privileged API requests through repository-local task-runner workflows or retired target-local administrative templates. The current Issue Inbox contract is the only supported path for privileged Gateway API execution.

## Request transport

- Use the direct GitHub integration when it supports the operation and the connected identity is authorized.
- Otherwise use the Gateway fork's Issue Inbox as described in `docs/agent/agent-guide.md`.
- A request Issue title starts with `[Gateway Request]`; its body starts with `gateway-request:v1` and matches `schemas/gateway-request-v1.schema.json` plus the operation registry.
- Create exactly one Issue per request and use a unique request_id.
- Never include actor identity, URLs, hosts, headers, credentials, tokens, private keys, or secret workflow inputs in the request body.
- Read `gateway-preview:v1` and `gateway-result:v1` comments. Preview/dispatch is not success; verify target state or exact workflow conclusion.
- No blanket Environment approval is required by the Issue Inbox. Do not add a target-side secret as a workaround.

## Provider boundaries

- Shared protocol, schemas, permission registry, and execution engine remain provider-neutral.
- Provider-specific discovery and prompt instructions live under `docs/integrations/<provider>/`.
- Do not claim that reading documentation or AGENTS.md creates an API connection. Use an authenticated supported connector or the documented CLI adapter.
