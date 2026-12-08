# Target repository installation

> **This legacy manual procedure is superseded.** Use the canonical [GitHub Agent Gateway lifecycle skill](../../../skills/github-agent-gateway/SKILL.md) for all new installs, upgrades, audits, repairs, and acceptance verification.

The Gateway repository now owns the complete target installation bundle under `templates/`, including the policy template, read-only workflow, capability contract, and fixed inspect/test/build scripts. The bundle is validated by Gateway CI and pinned to an immutable Gateway commit during installation.

For operator setup and central API configuration, see:
- [Fork and operator setup](../../operator/fork-setup.md)
- [Gateway User guide](../../operator/user-guide.md)
- [Troubleshooting](../../operator/troubleshooting.md)

Do not use the historical example SHA or copy the old instructions below. Do not install target-local privileged workflows, App credentials, PATs, or write-capable task permissions.
