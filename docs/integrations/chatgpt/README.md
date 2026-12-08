# ChatGPT integration notes

This directory contains ChatGPT-specific routing guidance. The Gateway protocol and execution core remain provider-neutral.

## What Gateway adds

Use the connected GitHub integration directly when it supports the requested operation and the connected identity is authorized. Gateway is useful when that integration does not expose the required operation, or when the task needs the operator's separate GitHub App identity, permission boundary, and audit/result path.

Do not describe Gateway as a native ChatGPT tool or MCP server. Its current transport is a GitHub Issue Inbox backed by workflows in the operator's Gateway fork.

## Using Gateway from ChatGPT

1. Confirm that the current ChatGPT session has an authenticated GitHub connection that can create and read Issues in the user's own Gateway fork. Do not assume a connection, repository selection, or write permission is available.
2. Use the direct GitHub integration if it supports the requested operation.
3. If the operation is missing from the direct integration or needs the Gateway App identity, identify the user's configured Gateway fork. Never assume that the upstream author's repository is the correct Inbox.
4. Create one request Issue in that Gateway fork using the exact `gateway-request:v1` envelope and a unique request ID.
5. Read both preview and result comments. Preview dispatch is not operation success; verify the returned result and target state.

If the connected GitHub integration cannot create Issues, the agent cannot submit a Gateway request through that connection. Use another authenticated client path, such as the documented CLI adapter, rather than implying the Gateway can be invoked directly from the chat.

## Connector availability

The observed Connector capability inventory is a dated observation, not a guarantee of tool availability in every ChatGPT account or session. Recheck live tools, connected identity, repository selection, and permissions before each task.

## Issue authoring

- Gateway repository: the operator's own `owner/repository` fork.
- Title: `[Gateway Request] <operation> — <target-owner/target-repository>`.
- Body: marker `gateway-request:v1`, newline, then raw JSON (not a fenced block).
- The Issue author must be in that Gateway fork's `.github/control-plane-policy.json` `trusted_actor_ids`.
- Use only registered operations and exact parameters from `gateway/api_contract.py`.
- Never include secrets, tokens, passwords, private keys, credentials, or secret workflow inputs.

The Gateway derives the actor from GitHub's authenticated Issue event. The request envelope has no actor field. No file or prompt grants access by itself; the agent needs an authenticated GitHub integration with the necessary Issue access or the documented CLI adapter.

## Workflow dispatch correlation

For `workflow.dispatch`, the target workflow must declare the requested correlation input under `workflow_dispatch` and include it in `run-name`. Verify the exact correlated target run and its terminal conclusion before reporting success.

## Source documents

- [Provider-neutral agent guide](../../agent/agent-guide.md)
- [User guide](../../operator/user-guide.md)
- [Gateway Protocol v1](../../agent/protocol/gateway-protocol-v1.md)
- [Connector capability inventory](github-connector-capabilities.json)
- [Developer Agent capability requirements](../../reference/agent-capabilities/developer-agent-capabilities.json)

## Independent developer Execution Runtime

DEV-004 through DEV-007 (multi-file patch/diff, project-aware checks, debugging, and dependency/toolchain bootstrap) belong to a separately deployed Execution Runtime, not Gateway. Gateway remains the GitHub Issue Inbox, authorization, GitHub API and audit/orchestration boundary; it must not become a shell runner or code-execution host.

The Runtime handoff and result schemas are documented in [the Runtime integration contract](../../product/execution-runtime-integration.md). They are contract definitions only: do not claim a Runtime endpoint, OCI image, or ChatGPT-native Gateway tool is available until a separately deployed implementation passes the documented security and acceptance gates.

For asynchronous requests, correlate every preview/result by the exact request_id. Dispatch or a queued/running result is not success. Poll until a terminal state, then verify the exact repository, base/head SHA, check outcomes, artifact digests, and target GitHub state. Cancellation is not complete until the task reports cancelled or another terminal outcome.
