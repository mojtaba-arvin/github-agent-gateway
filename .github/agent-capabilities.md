# GitHub Agent Gateway capabilities

This repository implements the self-hosted GitHub Agent Gateway. The current public execution surface is the Gateway Issue Inbox, backed by GitHub Actions and the operation registry in `gateway/api_contract.py`.

## Current execution model

- Request transport: one Issue in the operator's Gateway fork, using the `gateway-request:v1` marker and `schemas/gateway-request-v1.schema.json`.
- Authentication: actor identity is derived from the GitHub Issue event and checked against the fork-local trusted actor allowlist.
- Target authorization: the Gateway verifies the exact target repository is included in the operator's GitHub App installation.
- Credential handling: a short-lived installation token is minted for one target repository and the minimum permissions required by the registered operation.
- Execution: only registered REST and bounded GraphQL operations are accepted; no arbitrary URL, host, shell command, or unrestricted GraphQL is exposed.
- Results: the request Issue receives a sanitized result and exact workflow correlation. A preview or dispatch is not operation success.

## Capability source of truth

- Human-readable status: `docs/product/capabilities.md`.
- Machine-readable capability contract: `docs/reference/gateway/github-app-capabilities.json`.
- Exact API and parameter registry: `gateway/api_contract.py`.
- Endpoint-level status and official API references: `docs/reference/gateway/github-api-endpoint-catalog.json`.

A capability is not generally available merely because code exists. Check its evidence status, required App permission, target installation scope, and owner/organization scope before claiming support.

## Security boundary

- The operator owns the GitHub App, App ID, private key, and trusted actor allowlist.
- Target repositories never receive the Gateway private key, JWT, installation token, or project PAT.
- Repository operations use repository-scoped installation tokens; organization-owned Projects v2 additionally requires an explicit Organization Projects permission grant.
- GitHub repository rules, branch protections, organization policies, and target-owned workflow controls remain authoritative.
- Missing permissions are denied; Gateway never retries by broadening permissions.

## Verification

Run the repository test suite with Python 3.12+:

```bash
python3 -m unittest discover -s tests -v
```

Live acceptance evidence is recorded in the machine-readable capability contract. Evidence from the upstream operator's App does not configure or verify a new fork.


## Bootstrap adoption (GH-021)

- **Operation:** `bootstrap.adoption` over Gateway Protocol v1.
- **Pinned source:** the canonical Bootstrap implementation is checked out from the fixed public repository at immutable commit `1e96ad8c35b0b2118efc94eb9807df369c942e17`; callers cannot select another revision.
- **Preview parameters:** exactly `contract_version=1`, `operation=preview`, `source_commit=1e96ad8c35b0b2118efc94eb9807df369c942e17`, and `profile=standard-agent`; read-only with `contents:read`.
- **Apply parameters:** the same contract/source/profile fields with `operation=apply`, plus the exact Preview `destination_base_sha`, Bootstrap's `composite_plan_digest` as `plan_digest`, and a unique `idempotency_key`. The protected workflow requests `contents:write`, `workflows:write`, `issues:write`, and `pull_requests:write` for the exact target; token minting fails if the installation does not grant the requested subset.
- **App identity:** `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY` are consumed only by the protected GitHub App token action, which creates the short-lived JWT and target-scoped Installation Token. GH-022 verifies the App ID, installation ID, exact target repository ID/scope, and `contents:read` minimum before Bootstrap Preview/Apply.
- **Child execution:** Gateway reads the three `bootstrap_child_files` from the exact Gateway commit pinned by Bootstrap, validates the manifest/tree/modes and source digests, builds the Gateway `BOOTSTRAP_CHILD v1` plan, then adapts it to the pinned Bootstrap adoption input schema. The child is read-only and declares all execution flags false.
- **Target writes:** Bootstrap's canonical engine creates the tracking Issue, adoption commit/ref/branch, and PR. All Bootstrap GitHub CLI calls are required to use `GH_TOKEN == GH_APP_TOKEN`; the workflow token is used only for Gateway Inbox/audit work and Gateway-source reads. The result carries the real child validation and Bootstrap composite digest; no `NOT_RUN` fallback is accepted.
- **Safety:** actor comes from the authenticated Gateway Issue event; Apply is serialized per target, replay-checked, stale-base guarded, PR-only, and read-back verified. Private keys, JWTs, and Installation Tokens never enter destination files, result payloads, logs, or artifacts.
- **Acceptance:** exact-head CI and live App-backed Preview/Apply against a non-template destination remain required before claiming end-to-end acceptance.


## Gateway instance qualification (GH-022)

- **Operation:** `gateway.instance.qualify` over Gateway Protocol v1.
- **Parameters:** the complete operator-selected `instance_config` object and an explicit `required_permissions` map. No tokens, private keys, installation IDs, or arbitrary URLs are accepted.
- **Read boundary:** the Gateway workflow token reads the selected Gateway repository by numeric ID, verifies the explicit locator resolves to the same ID, and reads the pinned commit, `VERSION`, and canonical Skill. The exact-target App token reads target metadata and its repository scope through `GET /installation/repositories`; App ID and installation ID are taken from the protected token-mint action outputs. Successful token creation with the requested permission subset is the grant evidence. Do not call JWT-only `GET /installation` with an installation token.
- **Result:** structured `GATEWAY_INSTANCE_QUALIFIED` or stable `GATEWAY_*` failure code/stage. A failed qualification is never converted to success.
- **Safety:** GET-only; no Issue, branch, commit, PR, workflow dispatch, or merge. Existing public-Inbox visibility preflight remains authoritative and rejects private/internal/unknown targets.
- **Acceptance:** live App-backed qualification verified against `mojtaba-arvin/github-repository-bootstrap` on Gateway main SHA `4a29ccc77d1ad29a9abbfc05d7724689924f3400`; target ID `1486049318`, App ID `6081322`, Installation ID `189590100`, `contents:read`, and attestation digest `b5c5d54d571279976db345b17a8b8b8420e9ef7dc3588a2bd5f311b3b1ed5f8c` were recorded in [Issue #869](https://github.com/mojtaba-arvin/github-agent-gateway/issues/869) and [Apply run](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48322766577). GH-021 integration acceptance remains pending exact-head checks and live App-backed Preview/Apply.
