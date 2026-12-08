# ChatGPT integration notes

This directory contains ChatGPT-specific routing guidance. The Gateway protocol and execution core remain provider-neutral.

## Before using Gateway

1. Read the target repository's `AGENTS.md` and local policy.
2. Use the connected GitHub integration directly when it supports the operation and the connected identity is authorized.
3. If the operation is unavailable directly or needs the Gateway App identity, read the [provider-neutral agent guide](../../agent-guide.md).
4. Identify the user's configured Gateway fork. Never assume that the upstream author's repository is the correct Inbox.
5. Create one request Issue in that Gateway fork using the exact `gateway-request:v1` envelope and a unique request ID.
6. Read both preview and result comments. Preview dispatch is not operation success; verify the returned result and target state.

## Connector availability

The observed Connector capability inventory is a dated observation, not a guarantee of tool availability in every ChatGPT account or session. Recheck live tools, connected identity, repository selection, and permissions before each task.

## Issue authoring

- Gateway repository: the operator's own `owner/repository` fork.
- Title: `[Gateway Request] <operation> — <target-owner/target-repository>`.
- Body: marker `gateway-request:v1`, newline, then raw JSON (not a fenced block).
- The Issue author must be in that Gateway fork's `.github/control-plane-policy.json` `trusted_actor_ids`.
- Use only registered operations and exact parameters from `gateway/api_contract.py`.
- Never include secrets, tokens, passwords, private keys, credentials, or secret workflow inputs.

The Gateway derives the actor from GitHub's authenticated Issue event. The request envelope has no actor field. No file or prompt grants access by itself; the agent needs an authenticated GitHub Connector or the documented CLI adapter.

## Workflow dispatch correlation

For `workflow.dispatch`, the target workflow must declare the requested correlation input under `workflow_dispatch` and include it in `run-name`. Verify the exact correlated target run and its terminal conclusion before reporting success.

## Source documents

- [Provider-neutral agent guide](../../agent-guide.md)
- [User guide](../../user-guide.md)
- [Gateway Protocol v1](../../protocol/gateway-protocol-v1.md)
- [Connector capability inventory](github-connector-capabilities.json)
- [Developer Agent capability requirements](../../agent-capabilities/developer-agent-capabilities.json)
