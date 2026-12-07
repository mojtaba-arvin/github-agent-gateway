# ChatGPT integration specifications

This directory contains the ChatGPT-specific integration contract and capability inventories for the GitHub Agent Gateway.

The Gateway execution core is chatbot-neutral. These documents describe how ChatGPT's GitHub Connector discovers and routes operations to that core. Future integrations for other AI chatbots belong in separate provider-specific directories; they should reuse the same Gateway protocol and execution engine rather than copy provider assumptions into the core.

## Documents

- [GitHub Connector capability inventory](github-connector-capabilities.json) — observed ChatGPT GitHub Connector operations and routing semantics.
- [Chat-Driven Developer Agent capability proposal](chat-driven-developer-agent-capabilities.json) — capabilities beyond the observed Connector surface, including execution-environment and orchestration gaps.
- [Gateway + GitHub App capability implementation contract](gateway-github-app-capabilities.json) — the 18 GitHub operations assigned to the Gateway's central GitHub App execution layer.

## Scope and status

The Connector inventory is a dated observation of one ChatGPT session, not a guarantee of tool availability in every account or session. Recheck live tools, connected identity, repository selection, and permissions before each task.

The two proposal/backlog documents describe requirements, not proof of implementation. The implementation contract must be kept synchronized with actual code, tests, permissions, and end-to-end evidence. A capability is not implemented merely because its API route or schema exists; require tests and the acceptance evidence specified by the contract.

## Provider-neutral boundary

- ChatGPT-specific discovery, prompt instructions, and Connector routing stay here.
- Shared request protocol, GitHub App authentication, permission registry, execution, audit, idempotency, and result lifecycle stay in the Gateway core.
- A future chatbot integration must not introduce a second copy of the GitHub API executor or require target repositories to store Gateway credentials.

## ChatGPT Free request routing

1. Read the target repository's AGENTS.md and determine whether the live GitHub Connector can perform the requested operation directly. Prefer the Connector when it supports the operation and the connected identity is authorized.
2. If the operation is missing from the Connector or needs the central Gateway GitHub App identity, read the Gateway root AGENTS.md and [Gateway API execution contract](../../gateway-api-execution.md).
3. Create one Issue in mojtaba-arvin/github-agent-gateway with title `[Gateway Request] <operation> — <owner/repository>` and a body beginning with `gateway-request:v1`, followed by the exact JSON request envelope. Use only operation names and parameters registered in `gateway/api_contract.py`.
4. Do not include secrets, tokens, passwords, private keys, credentials, or secret workflow inputs in the Issue. Issue bodies are persistent GitHub content. Secret creation/rotation is intentionally unavailable through this transport.
5. Read the Gateway Issue comments. `gateway-preview:v1` with `submitted_to_gateway_apply` means the apply workflow was dispatched, not that the operation executed. The protected `github-admin` Environment must have at least one required reviewer. GitHub pauses the apply job for approval when configured; the workflow fails closed if the reviewer rule is absent.
6. After approval, read the `gateway-result:v1` comment. Verify the operation status and any returned Run ID/URL. For workflow dispatch, verify the target run's actual conclusion before reporting success.

The authenticated GitHub Issue author is checked against the Gateway allowlist. Do not spoof an actor field; the request schema has no actor field. The Gateway derives actor identity from the GitHub event.

### Workflow dispatch example

A workflow dispatch request must include a request-ID input name. The target workflow must declare that input under `workflow_dispatch` and include it in `run-name`, for example `run-name: maintenance / ${{ inputs.gateway_request_id }}`. This is required to correlate the exact run; Gateway refuses dispatch when the correlation contract is absent.

The live smoke test verified Connector-to-Issue submission, actor/schema validation, workflow dispatch, and preview-comment publication. The apply job correctly failed closed because `github-admin` currently has no required-reviewer rule. Configure at least one reviewer in repository Settings → Environments → github-admin before using App-backed operations.
