# GitHub Agent Gateway

A small, public, GitHub-native task validator and workflow template for repository-local AI-assisted engineering.

**No private control repository is required.** No central inbox, scheduler, GitHub App key, installation token, PAT, token broker, external runner, MCP server, API gateway, hosted service, or permanent worker is part of this design.

## Start here

- New to the project? Follow the [Quick start](docs/quick-start.md).
- Installing into a target repository? Follow the [Target repository setup guide](docs/target-repository-setup.md).
- Need the security model? Read [Security and operations](docs/security-and-operations.md).
- Something is not working? See [Troubleshooting](docs/troubleshooting.md).
- Removing it? Follow [Removal](docs/removal.md).

## What it does

There are two distinct ways to work with GitHub:

1. **GitHub API operations:** ChatGPT uses its connected GitHub integration directly for supported operations such as reading/updating Issues, comments, files, branches, commits, and pull requests. These operations do not require Actions.
2. **Repository execution:** when a task needs Git checkout, shell, build, or tests, an opted-in target repository can run a typed task through its own GitHub Actions workflow. The workflow validates the authenticated actor and request using this public gateway, then invokes one fixed script owned by that target repository.

The target repository owns its policy, workflow, scripts, request Issues/comments, Actions runs, and logs. The gateway is a public library/template, not a central runtime.

## What it does not do

- It does not expose additional tools directly inside ChatGPT. The connected GitHub integration still determines which API operations ChatGPT can call.
- It does not execute target code from the gateway repository's Actions.
- It does not route work through the private `mojtaba-arvin/commands` repository.
- It does not provide a global queue, priority scheduler, preemption, distributed locks, automatic recovery, or exactly-once delivery.
- It does not bypass branch protection, rulesets, required checks, repository permissions, or disabled Actions.
- It does not accept arbitrary shell commands, URLs, workflow names, API endpoints, or secrets in task requests.
- It does not provide privileged metadata administration, tag creation, GitHub Releases, or package publication. Those capabilities require separate protected executors and are not implemented by task-v1.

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
  cli.py
templates/
  target-agent-task.yml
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
