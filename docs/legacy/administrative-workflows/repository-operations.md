# Repository operations — legacy compatibility paths

> **Audience:** Maintainers auditing old target-local workflow templates. **Status:** Transitional compatibility material only. Do not use these templates for new capabilities; follow the current [Architecture](../../product/architecture.md) and [Fork setup](../../operator/fork-setup.md).

> **Status: transitional.** This document describes the existing target-local templates. They are not the desired central Gateway App architecture and must not be used as the design for new privileged capabilities.

The long-term contract is documented in [architecture](../../product/architecture.md), [current Gateway architecture](../../product/architecture.md), and Issues #132–#137. A target repository must need only the Gateway GitHub App installed; it must not store a Gateway PAT, App key, JWT, installation token, or other Gateway secret.

## Existing templates

- `templates/label-create.yml`: creates one repository label using the target repository's built-in `GITHUB_TOKEN` with narrow `Issues: write` and `Contents: read` permissions.
- `templates/repository-operations.yml`: contains legacy target-local workflow dispatch, label creation, and guarded branch deletion paths using the target repository's own `GITHUB_TOKEN` and target-local policy.

These templates do not authenticate as the Gateway GitHub App. Their effective authority is the target repository's own Actions token permissions. The target-local policy allowlist in these templates is not the policy model for the future Gateway API engine.

The `repository-operations.yml` template checks out the target repository at the event SHA with `persist-credentials: false`, then reads the full immutable `gateway_ref` from that target's `.github/agent-policy.json` and checks out the Gateway validator at exactly that SHA. It does not rely on a static Gateway SHA baked into the template and does not perform an anonymous clone of the target repository, so private target repositories can use the template without storing extra credentials. Update `gateway_ref` through a reviewed target-repository change when adopting a new Gateway contract revision. The revision is read from the exact target commit being processed, so later changes to the consumer's default branch cannot silently alter an in-flight request's validator version.

## Current request distinctions

- Applying/removing an existing Issue or PR label is connector-direct when the connected GitHub integration supports it.
- Creating a repository-level label definition is a different API operation; the label template is a legacy fallback.
- Workflow dispatch and branch deletion are separate GitHub APIs and must be governed by the target repository's policy and GitHub protection controls.
- A successful workflow-dispatch request only means GitHub accepted the dispatch; it does not prove that the target workflow succeeded.

## Migration rule

Do not expand the legacy templates with new operation-specific policy or target secrets. Issue #136 owns:
1. Inventorying consumers of the templates.
2. Providing the replacement credential-free Gateway client/ingress.
3. Migrating consumers through reviewed PRs.
4. Verifying exact target repository and API read-back.
5. Removing obsolete template paths and contradictory docs only after migration evidence.

Until then, keep existing consumers functioning and do not claim the generic REST/GraphQL engine is live.
