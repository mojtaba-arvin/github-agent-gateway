# Gateway-owned target installation assets

This directory is the canonical, versioned install bundle for the repository-local read-only task-v1 integration. The agent lifecycle and installation instructions are owned by [the Gateway skill](../skills/github-agent-gateway/SKILL.md).

## Bundle

| Source | Target path | Purpose |
|---|---|---|
| `target-agent-policy.json` | `.github/agent-policy.json` | Fail-closed policy template; installer fills an immutable Gateway SHA and explicitly authorized numeric actor IDs |
| `target-agent-task.yml` | `.github/workflows/agent-task.yml` | Read-only task validation/execution workflow |
| `agent-capabilities.md` | `.github/agent-capabilities.md` | Target capability and security contract |
| `agent-tasks/inspect.sh` | `.github/agent-tasks/inspect.sh` | Fixed read-only inventory |
| `agent-tasks/test.sh` | `.github/agent-tasks/test.sh` | Fixed generic test entry-point detection |
| `agent-tasks/build.sh` | `.github/agent-tasks/build.sh` | Fixed generic build entry-point detection |

The machine-readable mapping is [target-installation-manifest.json](target-installation-manifest.json). Gateway CI verifies that every manifest entry exists, the policy mirrors its example, the target workflow matches the reviewed canonical workflow, the allowlist is exactly `inspect/test/build`, and the target job has `contents: read` only.

## Installation invariants

- Pin `gateway_ref` to a full 40-character SHA of a reviewed, merged Gateway commit. Never use `main`, a branch, or a floating tag.
- Populate `trusted_actor_ids` only with explicitly authorized numeric GitHub actor IDs for the target. The source template is intentionally empty and fails closed.
- Do not change the standard task allowlist or task scripts per project.
- Do not copy any Gateway App credential, PAT, Environment secret, or installation token to a target.
- Do not add target-local privileged workflows. Privileged GitHub API operations use the central Gateway Issue Inbox and its registered operation permissions.
- Apply changes through a target feature branch and normal PR governance; preserve target-owned files and stronger controls.

## Optional release bundle

The Python/PyPI release workflows are also Gateway-owned templates, but they are **not** part of the standard task-v1 installation. They are listed separately under `optional_capabilities` in the manifest and may be installed only after explicit user authorization and the independent release-approval, protected-tag, and single-repository Release App prerequisites have been verified. Follow [the maintainer release guide](../docs/maintainers/python-pypi-release.md) and the release section of the canonical skill. Template presence is not release acceptance.
