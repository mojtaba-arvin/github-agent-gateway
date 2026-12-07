# ChatGPT GitHub Connector: capability reference

**Observed:** 2026-12-07  
**Scope:** the mcp__GitHub__* tools exposed to this ChatGPT session. This is a dated live inventory, not a guarantee that every ChatGPT or Codex surface exposes the same actions.

## Product-surface distinction

- **ChatGPT GitHub app in standard chat:** OpenAI documents repository access as read-only search and analysis; code edits/pushes are handled through Codex. [Official guide](https://help.openai.com/en/articles/11145903-connecting-github-to-chatgpt).
- **Codex:** can work on repository code in its coding environment. Exact GitHub tools depend on the Codex surface, connected app, permissions, and enabled actions. Do not assume this session's full tool inventory is available in every Codex task.
- **This session:** exposes the read/write tool families below. GitHub installation grants, repository selection, and user permissions still apply.

## Available operations

### Repository identity and discovery
- list_repositories, list_repositories_by_affiliation, list_repositories_by_installation
- list_installations, list_installed_accounts, search_installed_repositories_streaming, search_installed_repositories_v2
- get_repo, get_repo_collaborator_permission
- get_profile, get_user_login, list_user_orgs, list_user_org_memberships

### Search
- search (code/files), search_repositories, search_branches, search_commits
- search_issues, search_prs, list_recent_issues, get_users_recent_prs_in_repo

### Read repository, issues, PRs, and Git data
- fetch (approved GET-only GitHub resources), fetch_file, fetch_blob, fetch_commit, compare_commits
- fetch_issue, fetch_issue_comments, fetch_pr, fetch_pr_comments, fetch_pr_patch, fetch_pr_file_patch, get_pr_info, get_pr_diff, list_pr_changed_filenames
- list_pull_request_reviews, list_pull_request_review_threads
- Read issue/PR/review-comment reactions: get_issue_comment_reactions, get_pr_reactions, get_pr_review_comment_reactions
- Read CI: fetch_commit_workflow_runs, fetch_workflow_run_jobs, fetch_workflow_job_steps, fetch_workflow_job_logs, fetch_workflow_run_artifacts, get_commit_combined_status
- Download content: download_workflow_artifact, download_user_content

### Write issues and discussions
- create_issue, update_issue
- add_issue_assignees, remove_issue_assignees
- add_issue_labels, remove_issue_label (apply/remove existing labels)
- add_comment_to_issue, update_issue_comment
- lock_issue_conversation, unlock_issue_conversation
- add_reaction_to_issue_comment, remove_reaction_from_issue_comment

### Write pull requests and reviews
- create_pull_request, update_pull_request, merge_pull_request, enable_auto_merge
- convert_pull_request_to_draft, mark_pull_request_ready_for_review
- request_pull_request_reviewers, remove_pull_request_reviewers
- add_review_to_pr, dismiss_pull_request_review
- reply_to_review_comment, update_review_comment
- resolve_review_thread, unresolve_review_thread
- label_pr, add_reaction_to_pr, remove_reaction_from_pr, add_reaction_to_pr_review_comment, remove_reaction_from_pr_review_comment

### Write files and Git objects
- create_file, update_file, delete_file
- create_branch, create_blob, create_tree, create_commit, update_ref (moves an existing ref; expected-SHA guard supported)

### GitHub Actions
- Read workflow definitions, runs, jobs, steps, logs, artifacts, and statuses through the read tools above.
- rerun_failed_workflow_run_jobs, rerun_workflow_job
- download_workflow_artifact

## Not exposed as first-class actions

The current inventory does **not** expose:
- Arbitrary authenticated REST requests or arbitrary GraphQL query/mutation execution.
- A generic GraphQL tool. Some fixed-purpose tools use GraphQL internally; this does not permit custom queries.
- workflow_dispatch, workflow enable/disable, or arbitrary workflow creation.
- Branch/ref deletion. search_branches is read/search; update_ref moves an existing ref but does not delete it.
- Creation of repository-level label definitions. Applying/removing existing Issue/PR labels is supported; creating a label definition is not.
- Creation/deletion of Git tags or GitHub Releases.
- Mutation of repository settings, rulesets, branch protection, Environments, Actions secrets, or variables.
- General user/organization administration or secret-management endpoint access.

delete_file deletes a **file**, not a branch. Reading tags, releases, rulesets, or branch protection through fetch does not imply write support.

## Generic fetch contract

- Only explicitly approved GitHub resource URLs; **GET/read only**.
- Supports approved repository resources and their collections/subresources.
- Rejects unlisted endpoints, non-public-GitHub hosts, sensitive endpoint families, binary/oversized responses, and non-UTF-8 content.
- No arbitrary HTTP method/body, arbitrary REST endpoint, or GraphQL request.

Use a purpose-built write tool when available. Never infer write capability from a successful fetch.

## Availability and permission rules

- Every operation remains subject to the connected identity's installation scope, selected repositories, granted App permissions, user permissions, and GitHub rules.
- Tool presence does not prove authorization on a particular repository.
- Product surface, workspace configuration, and enabled actions can change the exposed tool set.
- Recheck the live tool catalog and GitHub permission grant before designing a new Gateway operation.

## Gateway routing rule

Use the connected GitHub tool when it exposes the required operation and the current identity is authorized. Use Gateway only when the operation is absent from the connector or specifically requires the Gateway App identity. Do not centralize or duplicate an operation without a concrete capability or identity benefit.

## Official references

- [Connecting GitHub to ChatGPT](https://help.openai.com/en/articles/11145903-connecting-github-to-chatgpt)
- [GitHub app in ChatGPT](https://chatgpt.com/plugins/github)
