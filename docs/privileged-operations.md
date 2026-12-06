# Privileged metadata and release capability contracts

The public Gateway's ordinary task-v1 remains exactly `inspect`, `test`, and `build`. It is read-only, secret-free, and never receives a write-capable credential.

This document separates the operational metadata executor from the still-unimplemented release proposal. Metadata requests are validated by the Gateway and applied only by the protected `control-plane-apply.yml` workflow after the `github-admin` Environment gate. The ordinary task-v1 runner remains read-only and never receives the App credential.

## Metadata administration

Marker: `agent-admin:v1`; operation: `repository.update_metadata`.

The complete Issue body or Issue comment contains one strict JSON object with:
- `schema_version`: integer `1`;
- `request_id`: unique 8–128 character request identifier;
- `operation`: exactly `repository.update_metadata`;
- `repository`: an `owner/name` string, currently restricted by the executor to `mojtaba-arvin/github-agent-gateway`;
- optional `description`: a string up to 350 characters, or explicit `null` to clear;
- optional `topics`: replacement array of at most 20 unique lowercase kebab-case topics; an empty array explicitly clears topics.

At least one of `description` or `topics` must be present. Omitted fields mean no change. Unknown or duplicate keys, control characters, invalid topics, excessive lengths/counts, and malformed bodies are rejected. The request cannot select a URL, endpoint, HTTP method, shell command, token scope, App ID, or private key.

The preview reads the existing description and topics and binds the repository, event ID, actor ID, request ID, exact before/after state, and policy version into a digest. Apply re-fetches the source Issue/comment and re-reads current state after the Environment gate; any changed request or before-state fails closed.

The executor exposes only these fixed writes:
1. `PATCH /repos/{owner}/{repo}` with the description field, when explicitly present;
2. `PUT /repos/{owner}/{repo}/topics` with the topics field, when explicitly present.

Both writes require the GitHub App's repository-level `Administration: write` permission. The Actions `GITHUB_TOKEN` permission model does not offer an `administration` permission, so adding `administration: write` to workflow `permissions:` cannot grant this access. The protected job instead mints a short-lived GitHub App installation token scoped to this one repository with `permission-administration: write` (and `permission-metadata: read` for the metadata read path). The App private key is available only through the protected `github-admin` Environment secret. The executor verifies the exact result, attempts rollback on a write/read-back failure, verifies rollback, and posts a sanitized audit comment.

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

The metadata executor requires the existing `github-admin` GitHub Actions Environment with the owner as required reviewer, Prevent self-review enabled, and deployment branches restricted to `main`. The App ID and private key are read from `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY` in that Environment. Metadata apply is implemented in the Gateway control-plane workflow and is available only after those settings and the App's `Administration: write` installation permission are configured and verified. The last recorded seed apply stopped before App-token creation because `GATEWAY_APP_ID` was missing from the Environment; do not claim end-to-end activation until that blocker is resolved. No second Environment or general administrator API is introduced.

The Python/PyPI release request parser, validator, registry preflight, digest builder, CLI, and gated tag/publish workflow template already exist in this repository. They are not yet integrated into an operational target-repository Bootstrap path; the dedicated `release-approval` Environment, Release App permissions, protected tag ruleset compatibility, and end-to-end publication read-back remain unverified. Its operational state remains `RELEASE_NOT_IMPLEMENTED`. Track implementation in [#79](https://github.com/mojtaba-arvin/github-agent-gateway/issues/79).

Do not claim metadata execution is configured merely because the workflow is merged: a successful end-to-end run still requires a real Environment approval and exact Description/Topics read-back. Do not install an unreviewed release workflow, add bypass actors, or weaken repository protections.
