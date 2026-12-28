# Agent-native private GHCR package bootstrap

This is a fixed-purpose operational workflow for agent-native issue #1192. It is not a general Gateway Packages API.

## Scope

The workflow may publish only non-sensitive scratch tags to these two hardcoded packages:

- \`ghcr.io/mojtaba-arvin/agent-native-m3-evaluator-hidden-preflight-v2\`
- \`ghcr.io/mojtaba-arvin/agent-native-m3-evaluator-evidence-hidden-preflight-v2\`

It uses the existing Gateway GitHub App installation token, scoped to the \`agent-native\` repository with \`contents:read\` and \`packages:write\`. It does not use a PAT, OAuth token, repository secret supplied by the owner, or a generic package target input. It never changes package visibility.

## Dispatch

Use the protected Gateway \`workflow.dispatch\` operation to invoke \`.github/workflows/gateway-agent-native-ghcr-bootstrap.yml\` in this repository on \`main\`.

Required inputs are injected by Gateway:

- \`gateway_request_id\`: \`agent-native-ghcr-bootstrap-<unique-id>\`
- \`gateway_source_issue_number\`: the Gateway request issue number
- \`gateway_requester_id\`: trusted owner ID \`6056661\`
- \`gateway_requester_login\`: trusted owner login \`mojtaba-arvin\`
- \`gateway_target_issue_number\`: fixed value \`1192\`

The workflow rejects dispatches not authored by the trusted Gateway App on behalf of the repository owner, from a non-main ref, or targeting any issue other than #1192.

## Fail-closed behavior

1. Mint the existing Gateway App installation token with only the required repository and package permissions. If the App does not have \`packages:write\`, stop before any registry mutation.
2. Push only a non-sensitive marker image with the source-repository OCI label to each fixed package.
3. Log out and force a fresh anonymous pull. Any successful anonymous pull fails the workflow.
4. Re-authenticate with the scoped installation token and verify a digest-pinned pull succeeds.
5. Upload only the redacted package names, immutable digests, and privacy-check outcomes as a summary artifact. Never log or persist the token.

The workflow does not mutate package visibility. Newly created packages must pass the anonymous-pull-denied check; otherwise the run fails and the packages are not used by agent-native #1192. No PAT fallback is permitted. If token minting or publishing is denied, record the missing App permission as an external blocker rather than asking for a PAT.

## Follow-up

After both package digests are recorded, rerun the agent-native #1192 hidden-oracle preflight. Its job-scoped \`GITHUB_TOKEN\` should then publish the evaluator image and encrypted evidence to the repository-linked packages. The target workflow must still verify anonymous pull denial and exact digest read-back before generating or persisting any private evidence.
