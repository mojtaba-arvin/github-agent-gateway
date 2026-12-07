# Agent guidance

## Repository contribution contract

- Read `docs/branch-naming-policy.md`, `docs/commit-message-policy.md`, and `.github/REPOSITORY-GOVERNANCE.md` before creating branches, commits, or pull requests.
- Every human-authored task branch must be linked to a real open Issue and match the canonical pattern. Validate it with `python3 scripts/check_branch_name.py <branch>`.
- Validate each commit message with `python3 scripts/check_commit_message.py --file <message-file>`.
- Open a pull request against `main`; include `Closes #NUMBER` in its body.
- Do not rewrite shared/merged history, force-push, bypass rulesets, weaken checks, or fabricate review/CI evidence.
- Keep documentation and code in English.

## Gateway architecture — mandatory invariants

- A consuming repository needs only the Gateway GitHub App installed. Never require a Gateway PAT, App private key, App JWT, installation token, or any other Gateway credential in a target repository's secrets, variables, Environments, files, workflows, issues, or artifacts.
- The Gateway App private key (`GATEWAY_APP_PRIVATE_KEY`) is stored only as a repository-level Actions secret in `mojtaba-arvin/github-agent-gateway`. `GATEWAY_APP_ID` is a repository Actions variable. The Issue Inbox apply workflow has no mandatory Environment or Required Reviewer.
- Gateway mints short-lived installation tokens internally, scoped to the exact target repository and the minimum permissions required by the GitHub endpoint. Never forward these tokens to target workflows, agents, artifacts, Issues, or logs.
- The separate `GATEWAY_PROJECTS_TOKEN`, if retained, is a personal Projects v2 exception only; it is not a general repository credential and remains isolated to the legacy `github-admin` Environment for that workflow. This Environment does not gate Issue Inbox App execution.
- Target repositories own project/product policy. Gateway must not hardcode a target's permitted workflow names, business operations, or domain policy.
- Gateway validates protocol/schema, authenticated actor, target repository identity, App installation membership, GitHub endpoint permissions, request safety, replay/idempotency, and response integrity. GitHub's permission system remains authoritative.
- Never expose arbitrary external URLs, hostnames, shell commands, credentials, or unrestricted network execution.
- Keep task-v1 read-only and separate from privileged API execution.

## Reusable workflow limitation

GitHub reusable workflows execute with the caller's GitHub context and built-in token. Caller permissions cannot be elevated by a called workflow. Secrets must be passed by the caller; this Gateway repository's Environment secrets do not automatically become available to a caller. Therefore `workflow_call` alone cannot provide central Gateway App authentication to a target with zero target-side secrets. Do not violate the credential-custody invariant to work around this limitation. Track the Issue Inbox implementation and exact-head acceptance in the current linked PR/Issue; do not treat the historical Issue #132 as an unresolved architecture gate.

## Transitional implementations

- Existing task-v1, label-create, and repository-operations templates are compatibility paths using the target repository's built-in `GITHUB_TOKEN`; they are not the future central App-backed execution architecture.
- Do not expand their per-target operation allowlists or introduce new target secrets.
- Migrate and deprecate them only through Issue #136 after consumer inventory and real replacement evidence.
- Existing Projects v2 fixed workflow and its project-only PAT exception remain separate until explicitly refactored.

See `docs/architecture.md`, `docs/security-and-operations.md`, `docs/control-plane-architecture.md`, and `docs/control-plane-provisioning.md`.

## ChatGPT Connector integration boundary

- ChatGPT-specific capability inventories and agent instructions live under `docs/integrations/chatgpt/`.
- The Gateway request protocol and GitHub App execution core must remain chatbot-neutral; future providers use separate integration directories and the same core.
- For ChatGPT Free, use only the existing GitHub Connector to submit/read Gateway Issues. Do not require Custom GPT Actions, MCP, custom Apps, extra ChatGPT connections, or an external runtime.
- The supported ingress is a Gateway-owned Issue Inbox processed by GitHub Actions. Never imply that reading this file itself grants the agent a callable API.

## ChatGPT Free GitHub Connector Inbox

- Use the live GitHub Connector directly whenever it supports the requested operation and the connected identity is authorized.
- For a missing Connector operation or a concrete central GitHub App identity/audit/idempotency requirement, use the Gateway-owned Issue Inbox described in `docs/gateway-api-execution.md` and `docs/integrations/chatgpt/README.md`.
- ChatGPT-specific capability inventories and request instructions live under `docs/integrations/chatgpt/`; keep the Gateway request protocol and execution core provider-neutral.
- A request Issue title must start with `[Gateway Request]`; its body must start with `gateway-request:v1` and match `schemas/gateway-request-v1.schema.json` plus the operation-specific registry in `gateway/api_contract.py`.
- Create exactly one Issue per request. Use a unique request_id. Do not send caller-supplied actor identity, URL, host, method, headers, credentials, or GraphQL documents.
- Never put secret values, tokens, passwords, private keys, credentials, or secret workflow inputs in Issue bodies/comments. Issue content is persistent. Secret create/rotate is deliberately not exposed by the Issue transport.
- Read `gateway-preview:v1` and `gateway-result:v1` comments. Preview/accepted is not success. No blanket Environment approval is required for Issue Inbox execution. Verify the target resource or exact workflow run before reporting completion.
- The Gateway App private key remains only in the Gateway repository's repository-level Actions secret. No target repository receives Gateway secrets or tokens.
