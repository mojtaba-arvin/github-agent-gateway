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
