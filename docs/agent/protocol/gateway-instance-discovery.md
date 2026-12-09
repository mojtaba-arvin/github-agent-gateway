# Gateway Instance Discovery and Bootstrap Handshake

## Ownership and trust boundary

The operator selects a Gateway instance. The target repository does not select one by guessing its owner, using an upstream default, or consulting an untrusted public Inbox. The operator configuration is supplied to Bootstrap out of band and is not a credential.

The versioned input contract is [gateway-instance-config-v1.schema.json](../../../schemas/gateway-instance-config-v1.schema.json); [the example](../../../examples/gateway-operator-config.json) is deliberately unconfigured. Its null values are safe placeholders, not defaults. An operator must explicitly supply:

- `gateway_repository`: selected owner/name locator used for operator visibility and troubleshooting.
- `gateway_repository_id`: numeric immutable GitHub repository identity. Discovery resolves by ID and verifies the returned identity.
- `gateway_app_id`: numeric ID of the operator-owned GitHub App. The target installation's live `app_id` must match.
- `gateway_ref`: full lowercase 40-character commit SHA.
- `gateway_visibility`: expected `public`, `private`, or `internal`; live metadata remains authoritative.
- `gateway_skill_version`: expected semantic version read from `VERSION` at the pinned SHA.

Do not store App credentials, tokens, private keys, or installation tokens in this input or in the target repository.

## Qualification order

The live, GET-only discovery adapter is `gateway.instance.discover_gateway_instance`; the pure qualification contract is `gateway.instance.qualify_gateway_instance`. Its evidence must come from authenticated GitHub API reads, not from operator-supplied assertions. The adapter resolves the Gateway by `/repositories/{id}`, reads the pinned commit, `VERSION`, and canonical Skill file, then verifies target metadata, the installation token's installation/repository scope, and an explicit minimum-permission map. It never creates an Inbox Issue.

Run it with `python -m gateway.instance_cli --config operator-gateway.json --target-repository OWNER/REPOSITORY --required-permissions-json '{"contents":"read"}'`. Set `GH_TOKEN` (or `GATEWAY_DISCOVERY_TOKEN`) when the selected Gateway is private, and provide the short-lived target-scoped App installation token through `GH_APP_TOKEN` (or `GATEWAY_TARGET_APP_TOKEN`). Also provide `GATEWAY_APP_ID` and `GATEWAY_INSTALLATION_ID` from the protected token-mint action outputs. These are process environment inputs only; never place tokens or installation IDs in the config or target files. The numeric App ID in the operator config is non-secret identity metadata. The command returns a structured JSON status and performs GET requests only. A successful discovery result is a qualification input to Bootstrap, not permission to create a PR.

1. Reject missing or malformed operator configuration as `GATEWAY_INSTANCE_UNCONFIGURED`.
2. Resolve the repository by the configured numeric ID, then resolve the explicit owner/name locator and require it to return or redirect to that same numeric ID. Missing repository evidence returns `GATEWAY_INSTANCE_NOT_FOUND`; a different ID or unverified locator redirect returns `GATEWAY_IDENTITY_MISMATCH`.
3. Accept a rename/transfer only when GitHub resolves the configured locator to the same immutable repository ID. Use the live canonical `full_name` in results; never silently resolve to a different repository. This verifies the redirect in the current request and does not replace the disposable transfer acceptance owned by #562.
4. Compare live visibility with the operator's expected visibility. A public Gateway may serve only a positively verified public target. Unknown, private, or internal targets are rejected before request metadata is submitted to a public Inbox.
5. Verify the exact commit SHA and independently compare the Skill `VERSION` value at that ref with `gateway_skill_version`.
6. Compare the protected token-mint action's App ID output with `gateway_app_id` and require its positive `installation-id` output. Verify the exact target repository ID appears in `GET /installation/repositories` using the single-repository installation token. The token action is given only the explicit minimum permission map; successful token creation is the evidence that this requested subset is grantable. Do not call JWT-only `GET /installation` with an installation token. Missing evidence is not success.

The result uses stable status codes: `GATEWAY_INSTANCE_UNCONFIGURED`, `GATEWAY_INSTANCE_NOT_FOUND`, `GATEWAY_IDENTITY_MISMATCH`, `GATEWAY_VISIBILITY_NOT_ALLOWED`, `GATEWAY_REF_NOT_VERIFIED`, `GATEWAY_SKILL_VERSION_MISMATCH`, `GATEWAY_INSTALLATION_NOT_VERIFIED`, and `GATEWAY_PERMISSION_INSUFFICIENT`. Callers must preserve the code and stage; do not collapse them into a generic routing error.

## Bootstrap child contract

When invoked as `BOOTSTRAP_CHILD`, Gateway returns a qualification result and deterministic Gateway-owned file plan. The child result is plan-only: it must not create an Issue, branch, commit, PR, workflow run, or merge. File entries carry exact contents and SHA-256 digests.

Bootstrap combines the Gateway plan with its own managed files, performs the single combined Preview and conflict check, and owns the one adoption branch/PR, merge, and read-back. The target stores only the generated non-secret locator/identity/version locks. It never stores credentials.

## Failure remediation

| Status | Operator action |
|---|---|
| `GATEWAY_INSTANCE_UNCONFIGURED` | Select the intended Gateway and provide every required field explicitly. |
| `GATEWAY_INSTANCE_NOT_FOUND` | Confirm the selected repository exists and is visible to the authenticated discovery identity. |
| `GATEWAY_IDENTITY_MISMATCH` | Stop; resolve the configured ID and investigate the mismatch. Never substitute a similarly named repository. |
| `GATEWAY_VISIBILITY_NOT_ALLOWED` | Use an authorized private Gateway for private/internal targets, or select a verified public target. |
| `GATEWAY_REF_NOT_VERIFIED` | Pin a reviewed, merged commit SHA and verify it exists in the selected instance. |
| `GATEWAY_SKILL_VERSION_MISMATCH` | Align the Skill lock with the `VERSION` file at the pinned SHA. |
| `GATEWAY_INSTALLATION_NOT_VERIFIED` | Install the operator-owned GitHub App on the exact target repository and repeat discovery. |
| `GATEWAY_PERMISSION_INSUFFICIENT` | Grant only the specific minimum permission required by the requested capability; do not broaden permissions automatically. |

## Related work

- [#562 — transfer-stable Gateway repository identity](https://github.com/mojtaba-arvin/github-agent-gateway/issues/562) owns stable repository-ID resolution and disposable transfer acceptance.
- [#617 — connector-missing operation routing](https://github.com/mojtaba-arvin/github-agent-gateway/issues/617) is closed; this issue does not duplicate it.
- [#559 — private Gateway Inbox support](https://github.com/mojtaba-arvin/github-agent-gateway/issues/559) remains separate. This contract does not make a public Inbox suitable for private targets.
- [#725 — Gateway Instance Discovery and Bootstrap Handshake](https://github.com/mojtaba-arvin/github-agent-gateway/issues/725) tracks implementation and end-to-end integration.
