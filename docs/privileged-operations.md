# Privileged metadata and release capability contracts

The public Gateway's ordinary task-v1 remains exactly `inspect`, `test`, and `build`. It is read-only, secret-free, and never receives a write-capable credential.

This document describes the separate request-validation foundation. It does **not** claim that privileged execution is available. The metadata and release request validators and JSON Schemas are proposal parsers/digest builders only; no App token is minted and no GitHub write is performed by this package.

## Metadata administration

Marker: `agent-metadata:v1`

The JSON payload contains only:
- `schema_version`: integer `1`;
- `request_id`: unique 8–128 character request identifier;
- optional `description`: a string up to 350 characters, or explicit `null` to clear;
- optional `topics`: replacement array of at most 20 unique lowercase topics; an empty array explicitly clears topics.

Omitted fields mean no change. At least one of description or topics must be present. Unknown or duplicate keys, control characters, invalid topics, excessive lengths/counts, and malformed bodies are rejected.

The server resolves the repository from the workflow event context. A request cannot choose a repository, URL, endpoint, HTTP method, shell command, or credential. The preview digest binds the repository, request ID, exact before-state, exact after-state, and policy version.

The eventual executor may expose only:
1. `PATCH /repos/{owner}/{repo}` with the description field, when explicitly present;
2. `PUT /repos/{owner}/{repo}/topics` with the topics field, when explicitly present.

It must read before-state, display a digest-bound preview, wait for independent approval in a dedicated protected Environment, re-read and compare before-state, mint a single-repository App token scoped to Administration:write only, perform only the fixed operation(s), revoke the token, and read back exact values. The App credential must exist only as an Environment secret and never be visible to Agent-controlled code.

## Python/PyPI release

Marker: `agent-release:v1`

The JSON payload contains exactly:
- `schema_version`: integer `1`;
- `request_id`: unique 8–128 character request identifier;
- `ref`: full lowercase 40-character commit SHA;
- `profile`: exactly `python-pypi`.

The request cannot select a repository, package name, version, tag, command, Make target, script path, workflow, URL, API endpoint, token scope, or environment variable. Repository identity comes from workflow context. Package name/version/tag are derived from static `[project]` metadata in `pyproject.toml`; the tag is always `v{version}`. The changelog must contain an exact version heading and `uv.lock` must be present.

The preview digest binds repository, protected default branch, exact current default-branch HEAD, package/version/tag, changelog, lockfile, and protected PyPI publish-workflow digests, registry state, source-matched PR-gate evidence, request ID, and policy version. The current validator requires the requested SHA to equal the current default-branch HEAD and requires a successful quality run with matching SHA and run/workflow IDs. Registry state must be explicitly `not_published`.

The eventual executor must use a separate single-repository GitHub App with Contents:write, not the metadata App or ordinary Gateway token. It creates only the exact annotated tag; the repository's existing protected tag-push workflow performs build, Trusted Publishing/OIDC, GitHub Release creation, and publication read-back. If tag protection rejects the App, stop; never add a bypass actor or weaken the ruleset.

## Approval and availability

Both future executors require:
- a dedicated GitHub Actions Environment with required reviewers, Prevent self-review, and deployment branches restricted to the protected default branch;
- at least one owner-controlled reviewer identity unavailable to the Agent's connected identity;
- a digest-bound preview and revalidation after approval;
- credentials available only after the Environment gate;
- no bypass actors, no arbitrary API or shell interface, adversarial negative tests, audit and exact read-back.

The metadata request schema, validator, preview/read-back CLI, and gated fixed-operation workflow template exist, but are not yet wired to the central control-plane workflow. The new seed-repository control plane is separate and does not make metadata writes available. The release request schema, validator, Python/PyPI facts and registry preflight, digest builder, and gated tag/publish workflow template now exist, but the template is not installed and its Environment/Release-App/tag-ruleset configuration is not verified. Therefore the operational states remain:
- `METADATA_ADMIN_NOT_IMPLEMENTED`
- `RELEASE_NOT_IMPLEMENTED`

Do not install an unreviewed workflow, create Environment secrets, grant additional App permissions, or claim either capability is available based on these schemas or validators alone. The owner must separately configure and verify the Environment reviewer policy and App installation before any apply workflow can be enabled.
