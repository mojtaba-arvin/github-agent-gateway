# Agent guidance

## Repository contribution contract

- Read docs/branch-naming-policy.md, docs/commit-message-policy.md, and .github/REPOSITORY-GOVERNANCE.md before creating branches, commits, or pull requests.
- Every human-authored task branch must be linked to a real open Issue in this repository and match the canonical pattern in docs/branch-naming-policy.md. Validate it with python3 scripts/check_branch_name.py <branch> before creating/pushing it.
- Validate each commit message with python3 scripts/check_commit_message.py --file <message-file>. Install the local hook with python3 scripts/install_git_hooks.py.
- Open a pull request against main; include Closes #NUMBER in its body. The PR workflow validates the branch name, PR title, every PR commit subject, and policy tests.
- Do not rewrite shared or merged history, force-push, bypass rulesets, weaken checks, or fabricate review/CI evidence.
- Keep documentation and code in English.

## Gateway architecture

- This public repository contains the read-only task-v1 validator and a separate, narrowly scoped privileged control-plane workflow. The control plane is not a general command inbox or arbitrary API proxy.
- Do not use the private `commands` repository or any other private repository for inbox, scheduling, credentials, or execution.
- ChatGPT should use its connected GitHub integration directly for supported API operations.
- Fixed privileged operations unavailable through the connector may use the Gateway control-plane workflow only after its owner App, Environment reviewer, and exact operation executor are verified.
- Tasks requiring Git checkout, shell, build, or tests run only in the target repository's own GitHub Actions workflow, when Actions are enabled there.
- Target repositories own their own protected actor policy, task scripts, audit records, and Actions runs.
- The task envelope accepts only a fixed task type and immutable commit SHA. Never accept arbitrary shell, URL, workflow, token, or API endpoint input.
- Task-v1 workflows use read-only target-repository `GITHUB_TOKEN`; never request or pass central App keys, installation tokens, or PATs to task scripts. The existing Gateway App private key (`GATEWAY_APP_PRIVATE_KEY`) must be configured and consumed only in this repository's protected `github-admin` Environment. Never put it in target-repository secrets/variables/files/workflows, `commands`, issue/comments, workflow inputs, artifacts, or logs. The separate control-plane workflow mints and uses short-lived, least-privilege installation tokens inside this Gateway after owner approval; it never forwards those tokens to target repositories. A target-repository Environment is not an alternate storage location for Gateway credentials.
- Public Issues/comments are untrusted input. Authorization must compare the authenticated numeric `github.actor_id` to policy on the protected default branch.
- Do not use `pull_request_target`, execute untrusted code with secrets, or weaken repository policy.

See docs/architecture.md, docs/target-repository-setup.md, docs/projects-v2.md, and .github/agent-capabilities.md.

- Projects v2 is a separate protected workflow, not part of task-v1. Keep the request schema fixed and the GraphQL documents hard-coded. Never expose the Projects credential to preview jobs, ordinary tasks, target repositories, or pull-request code. For a personal user-owned Project, the existing App-only path is insufficient without Projects permission; any `project`-scope PAT exception belongs only in this Gateway's protected Environment.
