# ChatGPT integration notes

This directory contains ChatGPT-specific routing guidance. The Gateway protocol and execution core remain provider-neutral.

## What Gateway adds

Use the connected GitHub integration directly when it supports the requested operation and the connected identity is authorized. Gateway is useful when that integration does not expose the required operation, or when the task needs the operator's separate GitHub App identity, permission boundary, and audit/result path.

Do not describe Gateway as a native ChatGPT tool or MCP server. Its current transport is a GitHub Issue Inbox backed by workflows in the operator's Gateway fork.

## Using Gateway from ChatGPT

1. Confirm that the current ChatGPT session has an authenticated GitHub connection and the required repository access. Do not assume a connection, repository selection, or write permission is available.
2. Use the direct GitHub integration if it supports the requested operation.
3. If Gateway is needed, identify the user's configured Gateway fork. Never assume that the upstream author's repository is the correct Inbox.
4. **Before creating any Issue**, use the authenticated GitHub integration/API to fetch metadata for both the exact Gateway repository and exact target repository. Check their actual `visibility` values; do not infer visibility from accessibility or names.
5. Apply this hard gate: a public Gateway may receive requests only for targets positively verified as `public`. If the target is private, internal, inaccessible, or its visibility is unknown—or if Gateway visibility is unknown—do not create an Issue, comment, placeholder, or dispatch in the public Gateway. Use a private Gateway fork for private targets, or use the direct integration if it supports the operation. Never fall back to the public upstream.
6. Only after the preflight passes, create one request Issue in the verified Gateway fork using the exact `gateway-request:v1` envelope and a unique request ID.
7. Read both preview and result comments. Preview dispatch is not operation success; verify the returned result and target state.

A public Issue is visible immediately when created. The Gateway's later visibility screening and cleanup are defense-in-depth only and do not make it safe to submit private metadata. The agent—not a post-creation workflow—must prevent that first disclosure.

If the connected GitHub integration cannot create Issues, the agent cannot submit a Gateway request through that connection. Use another authenticated client path, such as the documented CLI adapter, rather than implying the Gateway can be invoked directly from the chat.

## Connector availability

The observed Connector capability inventory is a dated observation, not a guarantee of tool availability in every ChatGPT account or session. Recheck live tools, connected identity, repository selection, and permissions before each task.

## Issue authoring

- Gateway repository: the operator's own `owner/repository` fork.
- Title: `[Gateway Request] <operation> — <target-owner/target-repository>`; this reserved transport prefix is exempt from the human-authored [Issue title policy](../../contributing/issue-title-policy.md).
- Body: marker `gateway-request:v1`, newline, then raw JSON (not a fenced block).
- The Issue author must be in that Gateway fork's `.github/control-plane-policy.json` `trusted_actor_ids`.
- Use only registered operations and exact parameters from `gateway/api_contract.py`.
- Never include secrets, tokens, passwords, private keys, credentials, or secret workflow inputs.

The Gateway derives the actor from GitHub's authenticated Issue event. The request envelope has no actor field. No file or prompt grants access by itself; the agent needs an authenticated GitHub integration with the necessary Issue access or the documented CLI adapter.

## Workflow dispatch correlation

For `workflow.dispatch`, the target workflow must declare the requested correlation input under `workflow_dispatch` and include it in `run-name`. Verify the exact correlated target run and its terminal conclusion before reporting success.

## Execution and CI

Follow the [Execution and CI capacity decision](../../product/execution-capacity-decision.md).

- The agent's existing edit/test/fix loop and the target repository's GitHub Actions checks remain the canonical development workflow.
- Use the connected GitHub integration directly for supported GitHub operations; use Gateway only when it adds concrete API, identity, authorization, audit, or orchestration value.
- Do not provision or recommend a separate Developer Execution Runtime repository or service under the current decision.
- GitHub Codespaces and personal workstation/laptop runners are explicitly excluded from the capacity plan.
- External CI providers and Router are optional, disabled by default, and not prerequisites for using this repository. A user must not need a Cloudflare, CircleCI, or other provider account to use the default Gateway.
- A future single Gateway-level setting may route Gateway-originated operational requests through an optional Router. It must leave the current Actions-based path unchanged when disabled and automatically fall back to that path when Router/Provider is unavailable.
- A Gateway setting alone cannot redirect push/PR CI events in 100 existing repositories. Repository-native CI migration requires one-time enrollment of event triggers or a one-time workflow integration change; this must be automatable, reversible, and preserve existing required-check semantics.
- CircleCI's documented GitHub App pipeline model supports a central config source, a separate checkout source, multiple repository event triggers, and API-triggered pipeline runs. This is a feasible candidate architecture, not yet a live-verified 100-repository solution.
- No provider is approved yet; no paid infrastructure, automatic billing, paid overage, trial credit, Codespaces, or workstation runner may be assumed.

## Source documents

- [Execution and CI capacity decision](../../product/execution-capacity-decision.md)
- [Provider-neutral agent guide](../../agent/agent-guide.md)
- [User guide](../../operator/user-guide.md)
- [Gateway Protocol v1](../../agent/protocol/gateway-protocol-v1.md)
- [Connector capability inventory](github-connector-capabilities.json)
- [Developer Agent capability requirements](../../reference/agent-capabilities/developer-agent-capabilities.json)


## Missing direct Connector operations — use the installed Gateway route

A missing direct Connector action does not mean the requested GitHub operation is impossible. In a Gateway-enabled consumer, classify the requested operation semantically before treating the Connector's available action list as a limit. For privileged repository administration (including branch/ref deletion), read the consumer's `.github/agent-gateway.json` and follow the complete **Required operation routing** procedure in `.github/agent-capabilities.md`. The operator-configured Gateway Issue Inbox is used even when the direct Connector does not expose a matching mutation action, provided the exact operation is registered and privacy/authorization preflight passes.

Never guess the Gateway fork or silently use the upstream repository. If `gateway_repository` is unset, ask for the exact configured `OWNER/REPOSITORY` before any Inbox write. A public Gateway may receive only positively verified public targets; private/internal/unknown targets require an authorized private Gateway or must fail closed. Create one request Issue, poll its correlated terminal result, and verify target read-back. The Issue Inbox is reached through the authenticated GitHub integration; it is not a native ChatGPT tool or MCP endpoint.
