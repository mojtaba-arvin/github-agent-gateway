# Python/PyPI release capability

> **Audience:** Maintainers operating the separate, explicitly opted-in release path. This is not part of the standard read-only task runner or ordinary repository API capabilities.

Marker: `agent-release:v1`

The JSON payload contains exactly:
- `schema_version`: integer `1`;
- `request_id`: unique 8–128 character request identifier;
- `ref`: full lowercase 40-character commit SHA;
- `profile`: exactly `python-pypi`.

The request cannot select a repository, package name, version, tag, command, Make target, script path, workflow, URL, API endpoint, token scope, or environment variable. Repository identity comes from workflow context. Package name/version/tag are derived from static `[project]` metadata in `pyproject.toml`; the tag is always `v{version}`. The changelog must contain an exact version heading and `uv.lock` must be present.

The preview digest binds repository, protected default branch, exact current default-branch HEAD, package/version/tag, changelog, lockfile, and protected PyPI publish-workflow digests, registry state, exact-source release qualification evidence, request ID, and policy version. The release workflow dispatches the fixed `release-qualification.yml` on the default branch. That workflow runs the full unit/integration/adversarial, compatibility, package, website, agent-tooling, OpenAPI, and release-metadata matrix and emits one aggregate `PR gate` check. The release preview waits for the request-correlated run and requires its exact SHA, run ID, workflow ID, check-run ID, and all source-fingerprinted quality artifacts. Apply revalidates the same qualification evidence after approval. Registry state must be explicitly `not_published`.

The release executor uses a separate single-repository GitHub App with Contents:write, not the metadata App or ordinary Gateway token. It creates only the exact annotated tag; the repository's existing protected tag-push workflow performs build, Trusted Publishing/OIDC, GitHub Release creation, and publication read-back. The `release-approval` Environment must have an independent required reviewer, Prevent self-review, and a deployment branch policy limited to the protected default branch. If tag protection rejects the App, stop; never add a bypass actor or weaken the ruleset.

## Approval and availability

The Python/PyPI release template remains opt-in and requires its own `release-approval` Environment and separate Release App. Do not install it until target-specific approval, tag protection, and publication read-back are verified.

The Gateway now contains the Python/PyPI release parser, validator, registry preflight, digest builder, CLI, exact-head qualification workflow, and gated tag/publish workflow templates. The release capability is code-ready but not automatically active in target repositories. Bootstrap installation, the target's `release-approval` Environment, separate Release App permissions, protected tag ruleset compatibility, and end-to-end publication read-back must be verified per repository. Track rollout in [#79](https://github.com/mojtaba-arvin/github-agent-gateway/issues/79).

Repository metadata updates are provided by GH-012 and are not part of this legacy workflow document. Do not install an unreviewed release workflow, add bypass actors, or weaken repository protections.
