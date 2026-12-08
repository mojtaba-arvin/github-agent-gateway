# Privileged metadata and release capability contracts

> **Audience:** Maintainers investigating older fixed-operation workflows. **Status:** Legacy/separate execution paths; do not use this as the contract for new Gateway API capabilities. The current API is defined by [Protocol v1](../../agent/protocol/gateway-protocol-v1.md), [Capability catalog](../../product/capabilities.md), and the executable registry.

The public Gateway's ordinary task-v1 remains exactly `inspect`, `test`, and `build`. It is read-only, secret-free, and never receives a write-capable credential.

This document describes legacy fixed-operation workflows, not the generic Gateway Issue Inbox. It separates the ordinary read-only task runner from three opt-in operation families. Metadata requests use the fixed Gateway control-plane executor. Workflow dispatch and exact-branch deletion use the target repository's opt-in repository-operations workflow. Python/PyPI release uses a separate qualification workflow and protected release executor. None of these permissions are added to task-v1.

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

Both writes require the GitHub App's repository-level `Administration: write` permission. The Actions `GITHUB_TOKEN` permission model does not offer an `administration` permission, so adding `administration: write` to workflow `permissions:` cannot grant this access. The protected job instead mints a short-lived GitHub App installation token scoped to this one repository with `permission-administration: write` (and `permission-metadata: read` for the metadata read path). This legacy metadata job retains its `github-admin` Environment approval gate and uses the existing Environment-scoped App key (`gateway_app_private_key` / `GATEWAY_APP_PRIVATE_KEY`) during migration. The Issue Inbox instead uses the Gateway repository-level App secret and never depends on this Environment. The executor verifies the exact result, attempts rollback on a write/read-back failure, verifies rollback, and posts a sanitized audit comment.

## Python/PyPI release

Marker: `agent-release:v1`

The JSON payload contains exactly:
- `schema_version`: integer `1`;
- `request_id`: unique 8–128 character request identifier;
- `ref`: full lowercase 40-character commit SHA;
- `profile`: exactly `python-pypi`.

The request cannot select a repository, package name, version, tag, command, Make target, script path, workflow, URL, API endpoint, token scope, or environment variable. Repository identity comes from workflow context. Package name/version/tag are derived from static `[project]` metadata in `pyproject.toml`; the tag is always `v{version}`. The changelog must contain an exact version heading and `uv.lock` must be present.

The preview digest binds repository, protected default branch, exact current default-branch HEAD, package/version/tag, changelog, lockfile, and protected PyPI publish-workflow digests, registry state, exact-source release qualification evidence, request ID, and policy version. The release workflow dispatches the fixed `release-qualification.yml` on the default branch. That workflow runs the full unit/integration/adversarial, compatibility, package, website, agent-tooling, OpenAPI, and release-metadata matrix and emits one aggregate `PR gate` check. The release preview waits for the request-correlated run and requires its exact SHA, run ID, workflow ID, check-run ID, and all source-fingerprinted quality artifacts. Apply revalidates the same qualification evidence after approval. Registry state must be explicitly `not_published`.

The release executor uses a separate single-repository GitHub App with Contents:write, not the metadata App or ordinary Gateway token. It creates only the exact annotated tag; the repository's existing protected tag-push workflow performs build, Trusted Publishing/OIDC, GitHub Release creation, and publication read-back. The `release-approval` Environment must have an independent required reviewer, Prevent self-review, and a deployment branch policy limited to the protected default branch. If tag protection rejects the App, stop; never add a bypass actor or weaken the ruleset.


## Target-repository workflow dispatch and branch deletion

These capabilities are implemented as the opt-in `templates/repository-operations.yml` workflow, `gateway/repository_ops.py` contracts, and `schemas/repository-operations-policy-v1.schema.json`.

- Workflow dispatch accepts only a workflow path present in the protected target policy, only the protected default branch, and only declared string inputs that pass configured length/regex rules. One required input is reserved for the request ID and must appear in the target workflow's `run-name` so the exact run can be read back. The job receives only `Actions: write`; task-v1 remains read-only.
- Branch deletion accepts one branch name and full expected SHA. It rejects the default/protected branch, stale SHA, invalid refs, and any branch referenced by an open PR head or base. The apply job re-fetches state after approval, serializes Gateway deletion requests per branch, deletes only the exact branch ref, and verifies absence.
- Branch deletion requires the target's `github-admin` Environment to expose at least one independent required reviewer, Prevent self-review, and a deployment branch policy restricted to the protected default branch. The workflow verifies those controls before deletion; a missing or misconfigured Environment fails closed.
- The connected GitHub integration remains the direct path for Issue labels. No privileged Gateway label executor is added.
- GitHub's delete-ref REST endpoint has no atomic compare-and-delete SHA precondition. A fresh SHA check immediately before deletion and per-branch concurrency reduce risk, but an external push can race between the final read and DELETE. Keep `branch_deletion.enabled=false` where that residual API limitation is unacceptable.

The templates are opt-in and are not installed into every target by default. A successful dispatch API response is not a successful target workflow; the request-correlated target run must be read back. A successful branch delete requires exact-ref absence read-back.

## Approval and availability

The legacy metadata executor requires the existing `github-admin` GitHub Actions Environment, its configured approval controls, and the Gateway App's `Administration: write` installation permission. It retains its Environment-scoped App credential during migration. This legacy gate is separate from the generic Issue Inbox, which uses repository-level App credentials and has no Environment reviewer requirement. Never copy the private key into a target repository or expose it to task-v1, agent-controlled code, or `commands`. A previous attempt stopped before App-token creation because the App ID was not exposed; the owner has since reported that Environment values are configured, but current access and permission scope must be verified by a new controlled run before metadata execution is marked available. No general administrator API is introduced.

The Gateway now contains the Python/PyPI release parser, validator, registry preflight, digest builder, CLI, exact-head qualification workflow, and gated tag/publish workflow templates. The release capability is code-ready but not automatically active in target repositories. Bootstrap installation, the target's `release-approval` Environment, separate Release App permissions, protected tag ruleset compatibility, and end-to-end publication read-back must be verified per repository. Track rollout in [#79](https://github.com/mojtaba-arvin/github-agent-gateway/issues/79).

Do not claim metadata execution is configured merely because the workflow is merged: a successful end-to-end run still requires a real Environment approval and exact Description/Topics read-back. Do not install an unreviewed release workflow, add bypass actors, or weaken repository protections.
