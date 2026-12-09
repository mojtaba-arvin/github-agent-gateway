# Gateway-owned target installation assets

This directory is the canonical, versioned install bundle for the repository-local read-only task-v1 integration. The agent lifecycle and installation instructions are owned by [the Gateway skill](../skills/github-agent-gateway/SKILL.md).

## Bundle

| Source | Target path | Purpose |
|---|---|---|
| `target-agent-policy.json` | `.github/agent-policy.json` | Fail-closed policy template; installer fills explicitly authorized numeric actor IDs |
| `target-agent-skill.json` | `.github/agent-gateway-skill.json` | Small consumer lock for the canonical remote Skill; installer fills the immutable SHA and source version from the Gateway component config |
| `target-agent-task.yml` | `.github/workflows/agent-task.yml` | Read-only task validation/execution workflow |
| `agent-capabilities.md` | `.github/agent-capabilities.md` | Target capability and security contract |
| `agent-tasks/inspect.sh` | `.github/agent-tasks/inspect.sh` | Fixed read-only inventory |
| `agent-tasks/test.sh` | `.github/agent-tasks/test.sh` | Fixed generic test entry-point detection |
| `agent-tasks/build.sh` | `.github/agent-tasks/build.sh` | Fixed generic build entry-point detection |

The machine-readable mapping is [target-installation-manifest.json](target-installation-manifest.json). The Skill itself is not copied into consumer repositories: the lock resolves the configured Gateway repository from `.github/agent-gateway.json` and pins `skills/github-agent-gateway/SKILL.md` to the same exact SHA as `.github/agent-gateway.json` `gateway_ref`. Gateway CI verifies that every manifest entry exists, the policy mirrors its example, the target workflow matches the reviewed canonical workflow, the allowlist is exactly `inspect/test/build`, and the target job has `contents: read` only.

## Installation invariants

- Pin `gateway_ref` and `.github/agent-gateway-skill.json` `source.ref` to the same full 40-character SHA of a reviewed, merged Gateway commit in `.github/agent-gateway.json`. Set the lock `version` to `VERSION` at that commit. Never use `main`, a branch, or a floating tag.
- The lock points to the configured Gateway repository; it does not duplicate or infer the repository owner. If `.github/agent-gateway.json` is unset, skill-source resolution is unconfigured and must fail closed rather than defaulting to the upstream repository.
- Consumers update explicitly through the Skill `UPGRADE` mode. New installations create the lock immediately; older installations migrate from the Gateway config pin and configured Gateway locator during the same upgrade PR. The agent qualifies the candidate source, reconciles managed files, updates both pins in one target PR, and preserves local changes. `AUDIT` is read-only. No target-side scheduled writer or cross-repository updater is installed.
- Populate `trusted_actor_ids` only with explicitly authorized numeric GitHub actor IDs for the target. The source template is intentionally empty and fails closed.
- Do not change the standard task allowlist or task scripts per project.
- Do not copy any Gateway App credential, PAT, Environment secret, or installation token to a target.
- Do not add target-local privileged workflows. Privileged GitHub API operations use the central Gateway Issue Inbox and its registered operation permissions.
- Apply changes through a target feature branch and normal PR governance; preserve target-owned files and stronger controls.

## Optional release bundle

The Python/PyPI release workflows are also Gateway-owned templates, but they are **not** part of the standard task-v1 installation. They are listed separately under `optional_capabilities` in the manifest and may be installed only after explicit user authorization and the independent release-approval, protected-tag, and single-repository Release App prerequisites have been verified. Follow [the maintainer release guide](../docs/maintainers/python-pypi-release.md) and the release section of the canonical skill. Template presence is not release acceptance.


## Central Gateway routing for installed consumers

The standard install also includes `target-agent-gateway.json` at `.github/agent-gateway.json`. The operator must set `gateway_repository` to the exact Gateway fork's `OWNER/REPOSITORY`; the template defaults to `null` and intentionally never guesses or defaults to the upstream repository. If it remains unset, later agents must stop before an Inbox write and ask for the configured locator.

The installed `.github/agent-capabilities.md` contains a self-contained operation-routing procedure. It explicitly says that a missing direct Connector action for a privileged operation is the trigger to evaluate the central Gateway, not a reason to stop or improvise a direct API/CLI mutation. Root `AGENTS.md` must contain only a concise, mandatory pointer to `.github/agent-capabilities.md`, `.github/agent-gateway.json`, and `.github/agent-gateway-skill.json`. The full routing procedure remains in `.github/agent-capabilities.md`; do not duplicate it in `AGENTS.md`. See the [canonical Skill](../skills/github-agent-gateway/SKILL.md).
