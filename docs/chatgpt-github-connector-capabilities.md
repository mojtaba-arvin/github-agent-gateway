# ChatGPT GitHub Connector: capability reference

**Observed:** 2026-12-07  
**Scope:** the GitHub tools exposed to the current ChatGPT session (mcp__GitHub__*). This is a live tool-surface inventory, not a promise that every ChatGPT or Codex surface exposes the same actions.

## Product-surface distinction

- **ChatGPT GitHub app in standard chat:** OpenAI documents this connection as read-only repository access for search and analysis. Code edits and pushes are directed to Codex. See [Connecting GitHub to ChatGPT](https://help.openai.com/en/articles/11145903-connecting-github-to-chatgpt).
- **Codex:** can work on repository code in its coding environment. Exact GitHub actions depend on the Codex surface, connected app, permissions, and enabled tools. Do not assume the mcp__GitHub__* inventory below is available inside every Codex task.
- **This session's GitHub tool surface:** exposes the read and write operations listed below. GitHub installation grants and repository permissions still apply.

## Available operations

### Repository identity and discovery
- List accessible repositories, installations, installed accounts, organizations, and memberships.
- Read repository metadata and a collaborator's permission.
- Read the authenticated user's profile/login.
- Search repositories and installed repositories.

### Search
- Search code/files, branches, commits, issues, and pull requests.
- List recent accessible issues and the authenticated user's recent PRs in a repository.

### Read repository and Git data
- Read files, directories, blobs, commits, commit comparisons, branches, tags, releases, Git data, labels, rulesets, branch-protection data, and other explicitly approved repository resources through fetch (GET only).
- Fetch issue details/comments; PR metadata, diffs/patches, changed filenames, comments, reviews, and review threads.
- Read workflow runs, jobs, job steps/logs, artifacts, commit statuses/checks, and workflow definitions.
- Download workflow artifact ZIPs and user-uploaded PR/issue media.

### Write issues and discussions
- Create/update Issues; add/remove assignees and existing labels.
- Add/update comments; lock/unlock conversations.
- Add/remove reactions.

### Write pull requests and reviews
- Create/update PRs; merge PRs; enable auto-merge.
- Convert PRs to draft or mark ready.
- Request/remove reviewers; submit/dismiss reviews.
- Reply to/update inline review comments; resolve/unresolve review threads.
- Apply labels to PRs.

### Write files and Git objects
- Create/update/delete repository files.
- Create branches, blobs, trees, and commits.
- Move an existing branch ref to a commit with update_ref (expected-SHA guard supported).

### GitHub Actions
- Read workflow definitions, runs, jobs, steps, logs, and artifacts.
- Re-run failed jobs or one workflow job.
- Download workflow artifacts.

## Important boundaries (not exposed as first-class actions)

The current tool inventory does **not** expose:
- Arbitrary authenticated REST requests or arbitrary GraphQL query/mutation execution.
- A generic GraphQL tool. Some specific operations use GraphQL internally, but only through dedicated fixed-purpose tools.
- Workflow dispatch (workflow_dispatch), workflow enable/disable, or arbitrary workflow creation.
- Branch/ref deletion. search_branches reads/searches branches; update_ref moves an existing ref; neither deletes a branch.
- Creation of repository-level label definitions. Adding/removing an existing Issue/PR label is supported; creating the label itself is different.
- Creation/deletion of Git tags or GitHub Releases.
- Repository settings, ruleset, branch-protection, Environment, Actions secret, or variable mutation.
- General access to user/organization administration or secret-management endpoint families.

delete_file deletes a **file**, not a branch. Reading releases/tags/rulesets through fetch does not imply the corresponding write operation is available.

## fetch contract

The generic fetch tool:
- Accepts only explicitly approved GitHub repository/resource URLs.
- Performs **GET/read** operations only.
- Supports documented repository resources and their approved collections/subresources.
- Rejects unlisted endpoints, non-public-GitHub hosts, sensitive endpoint families, binary/oversized responses, and non-UTF-8 content.
- Does not provide a generic REST method/body interface or a GraphQL endpoint.

Use a purpose-built write tool when one exists. Do not infer write capability from a successful fetch.

## Permission and availability rules

- Every operation remains subject to the connected GitHub App/user's installation scope, repository selection, granted permissions, and GitHub rules.
- Tool presence does not prove that the current identity can execute it on a particular repository.
- Product surface, workspace configuration, and enabled actions can change the exposed tool set.
- Treat this file as a dated snapshot. Recheck the live tool catalog and GitHub permission grant before designing a new Gateway operation.

## Gateway routing rule

1. Use the connected GitHub tool directly when it exposes the required operation and the current identity is authorized.
2. Use Gateway only when the required operation is absent from the connector or specifically requires the Gateway App identity.
3. Do not route a supported connector operation through Gateway merely to make it appear centralized.
4. Do not build a workaround until both capability surfaces have been checked.

## Official references

- [Connecting GitHub to ChatGPT](https://help.openai.com/en/articles/11145903-connecting-github-to-chatgpt)
- [GitHub app in ChatGPT](https://chatgpt.com/plugins/github)
