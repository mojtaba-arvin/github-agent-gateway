# GitHub Agent Gateway

A small, public, GitHub-native task validator and workflow template for repository-local AI-assisted engineering.

**Credential custody rule:** the existing Gateway GitHub App private key (`GATEWAY_APP_PRIVATE_KEY`) is stored and used only in this repository's protected `github-admin` Environment. Never copy it, its JWT, or an installation token into a target repository, `commands`, a task job, issue/comment, artifact, or log. Target repositories remain credential-free; privileged App operations execute inside this Gateway.

**No private control repository is required at runtime.** The Gateway separates three paths: connector-direct API work, a read-only repository-local task runner, and a protected GitHub App control-plane workflow for a small allowlist of privileged operations. No arbitrary API proxy, shell endpoint, general-purpose token broker, external runner, MCP server, or permanent worker is provided.

## Enable it in your repository

**The short version:** use the connected GitHub integration for supported Issues, comments, files, branches, commits, and PRs. Use task-v1 only for repository-local inspect/test/build. Use the separate protected control-plane workflow for explicitly allowlisted administrative operations the connector cannot perform; it uses the owner's GitHub App only after Environment approval.

### Prerequisites

- GitHub Actions and Issues are enabled in the target repository.
- You can open a PR and the default branch is protected.
- You have a fixed, reviewed script for each enabled task type.
- You know the numeric GitHub user IDs allowed to trigger tasks.

If Actions are disabled, repository execution is unavailable. Do not use another repository as a runner relay.

### 1. Add the policy and workflow

From the root of your checked-out target repository, create a feature branch and run:

```bash
GATEWAY_SHA=031b5c726ae111369a7f9fbd03f9dc7f37600fbf
ACTOR_ID="$(gh api user --jq .id)"

mkdir -p .github/workflows
curl -fsSL "https://raw.githubusercontent.com/mojtaba-arvin/github-agent-gateway/${GATEWAY_SHA}/templates/target-agent-task.yml" \
  -o .github/workflows/agent-task.yml

cat > .github/agent-policy.json <<EOF
{
  "schema_version": 1,
  "gateway_ref": "${GATEWAY_SHA}",
  "trusted_actor_ids": [${ACTOR_ID}],
  "enabled_task_types": ["test"]
}
EOF
```

This example trusts the currently authenticated `gh` user and enables only `test`. Add other verified numeric user IDs to `trusted_actor_ids` as needed. Never accept actor IDs from a task request.

### 2. Add your fixed test script

Create `.github/agent-tasks/test.sh`. For a Python project using standard-library `unittest`, for example:

```bash
#!/usr/bin/env bash
set -euo pipefail
python3 -m unittest discover -s tests -v
```

Replace the example command with your repository's real deterministic test command. Do not enable a task type without its script. Scripts must not need production secrets; requests cannot provide arbitrary commands.

### 3. Review and merge

Commit the policy, workflow, and script on your feature branch. Review them as executable code and merge through your normal branch protection. Execution happens in **your repository's own GitHub Actions runner**, not in this gateway repository.

### 4. Submit the first test

After merge, run this from the target repository:

```bash
TARGET_REPO="$(gh repo view --json nameWithOwner --jq .nameWithOwner)"
DEFAULT_BRANCH="$(gh repo view --json defaultBranchRef --jq .defaultBranchRef.name)"
TARGET_SHA="$(gh api "repos/${TARGET_REPO}/commits/${DEFAULT_BRANCH}" --jq .sha)"
REQUEST_ID="test-$(date -u +%Y%m%dT%H%M%SZ)"
cat > /tmp/agent-task-request.txt <<EOF
agent-task:v1
{
  "schema_version": 1,
  "request_id": "${REQUEST_ID}",
  "task_type": "test",
  "ref": "${TARGET_SHA}"
}
EOF
gh issue create --title "Agent task: ${REQUEST_ID}" --body-file /tmp/agent-task-request.txt
```

The issue creator must be in `trusted_actor_ids`. The issue body must contain only that envelope—no Markdown fences or extra prose.

### 5. Verify the run

Open **Actions → Agent task** in the target repository. Confirm validation and execution succeeded, the checked-out SHA equals `TARGET_SHA`, the request ID matches, and the script output is correct.

For the full security model, manual setup, troubleshooting, upgrades, and removal, continue with the [detailed Quick start](docs/quick-start.md) and [Target repository setup guide](docs/target-repository-setup.md).

## Start here

- New to the project? Follow the [Quick start](docs/quick-start.md).
- Installing into a target repository? Follow the [Target repository setup guide](docs/target-repository-setup.md).
- Need the security model? Read [Security and operations](docs/security-and-operations.md).
- Something is not working? See [Troubleshooting](docs/troubleshooting.md).
- Removing it? Follow [Removal](docs/removal.md).
- Configuring the privileged App workflow? Follow [Control-plane provisioning](docs/control-plane-provisioning.md).

## What it does

There are two distinct ways to work with GitHub:

1. **Connector-direct API operations:** ChatGPT uses its connected GitHub integration for supported Issues, comments, applying/removing existing labels on Issues and pull requests, files, branches, commits, and pull requests. The integration does not expose creation of repository label definitions; use the fixed Gateway `label.create` operation for that distinct action. The integration does not expose Projects v2 board creation/management in this workflow. That distinct operation uses the fixed `gateway-project-v2-remote:v1` comment contract on Gateway Issue #109 through this repository's protected `github-admin` Environment. The current deployment is allowlisted to one target repository and trusted actor; it is not a general-purpose public endpoint. Follow the [Projects v2 owner quick start](docs/projects-v2.md#owner-quick-start-create-a-project-from-issues).
2. **Repository execution (task-v1):** when a task needs Git checkout, shell, build, or tests, an opted-in target repository runs a typed task through its own read-only GitHub Actions workflow. It invokes one fixed script owned by that target repository.
3. **Privileged control plane:** a separate workflow in this Gateway handles only fixed administrative operations unavailable through the connector. It uses the owner's installed GitHub App, digest-bound requests, protected Environment approval, one-repository scoped tokens, and read-back. It never accepts arbitrary endpoints or commands.

The target repository owns its policy, workflow, scripts, request Issues/comments, Actions runs, and logs. The gateway is a public library/template, not a central runtime.

## What it does not do

- It does not expose additional tools directly inside ChatGPT. The connected GitHub integration still determines which API operations ChatGPT can call.
- It does not execute target code from the gateway repository's Actions.
- It does not route work through the private `mojtaba-arvin/commands` repository.
- It does not provide a global queue, priority scheduler, preemption, distributed locks, automatic recovery, or exactly-once delivery.
- It does not bypass branch protection, rulesets, required checks, repository permissions, or disabled Actions.
- It does not accept arbitrary shell commands, URLs, workflow names, API endpoints, or secrets in task requests.
- The control plane is not a general administrator API. The implemented fixed operations include the one-time clean template-repository seed, repository Description/Topics update (restricted to this Gateway repository), and the opt-in target-repository operations documented in `docs/repository-operations.md`. For repositories that need only label creation, use `templates/label-create.yml` rather than the general operations template. Label creation is limited to one new label per request; it never updates or deletes existing labels. See [Label creation](docs/repository-operations.md#label-only-installation-profile) for its exact permissions, request contract, and setup. General template-based repository creation, release execution, rulesets, and branch-protection changes remain unavailable unless separately implemented and verified.

## Prerequisites

For direct API work, only a connected GitHub integration with the required repository permission is needed.

For repository execution:
- GitHub Actions must be enabled in the target repository.
- The target repository must have Issues enabled and permit the authorized actor to create an Issue or comment.
- The target default branch must protect the policy and workflow through its normal PR governance.
- Python 3 must be available on the GitHub-hosted runner (the workflow uses the standard library only).
- The repository must contain fixed scripts for every enabled task type.
- The numeric GitHub user ID of each trusted requester must be known and explicitly allowlisted.

If Actions are disabled in a target repository, direct connector API operations may still work, but Git/shell/build/test execution through this gateway is unavailable. There is no private-repository workaround.

## Current task contract

Only three task types are supported: `test`, `build`, and `inspect`.

A request is the complete body of an Issue or Issue comment:

```text
agent-task:v1
{
  "schema_version": 1,
  "request_id": "task-20261206-000001",
  "task_type": "test",
  "ref": "0123456789abcdef0123456789abcdef01234567"
}
```

The actor is authenticated from GitHub's event context (`github.actor_id`) and compared with `.github/agent-policy.json`. The request's `ref` must be a full lowercase commit SHA in the same target repository. The task script is loaded from that exact commit, so the commit must contain the selected `.github/agent-tasks/<task-type>.sh` file.

See the [command contract](docs/command-contract.md) for exact validation rules.

## Repository layout

```text
.github/
  agent-policy.example.json
  agent-capabilities.md
schemas/
  task-v1.schema.json
gateway/
  task.py
  control_plane.py
  cli.py
templates/
  target-agent-task.yml
.github/workflows/
  control-plane-preview.yml
  control-plane-apply.yml
docs/
  quick-start.md
  target-repository-setup.md
  security-and-operations.md
  troubleshooting.md
  removal.md
tests/
```

## Development and validation

Python 3.12+; standard library only:

```bash
python3 -m unittest discover -s tests -v
python3 -m gateway.cli --help
```

The gateway repository's own Actions CI tests only this repository's validator and policy. Real task execution occurs only in a target repository that has opted in.

## License

MIT.
