# Gateway batch branch cleanup

This is the canonical GH-005 bulk-retirement path for a reviewed set of branches in one target repository. It replaces N independent `rest.refs.delete` Issue → Preview → queue lease → Apply lifecycles with one owner-authorized batch record and one dedicated Gateway workflow run. The single-ref Inbox operation remains backward compatible.

The batch is bounded to 100 unique branch refs. A batch is not atomic: each ref is independently preflighted, mutation is issued in bounded GraphQL chunks of 10, and every candidate receives a read-after-write outcome. A partial batch is an explicit terminal result; do not blindly replay it.

## Authorization

Create a closed owner-authored issue in the Gateway repository whose body starts with `gateway-authorization:v1` and contains:

- `target_repository`, `default_branch`, and the exact `expected_default_branch_sha`;
- `non_atomic_sha_preflight_acknowledged: true`;
- a unique `refs` entry for every branch, including exact head SHA, disposition, and substantive lifecycle evidence;
- `confirm_no_linked_issue_work: true` for every entry;
- for `DISCARD`, `confirm_unique_content_discard: true`;
- for an explicitly retained open issue that is only an investigation record, `linked_issue_number` on that entry.

The target must be public, owned by the same account as the Gateway repository, and have the Gateway App installed on it. The public Gateway Inbox checks target visibility before minting the App token and rechecks it during execution. Private repositories must use a private Gateway deployment/inbox; their identifiers and payloads must never be placed in this public authorization Issue. The workflow validates the closed Issue, owner identity, full body digest, target owner and authorization schema before minting a short-lived App token scoped only to the named target repository. The token grants only Contents:write, Administration:read, Pull requests:read, Issues:read, and Actions:read. The workflow's GITHUB_TOKEN is used only to read/comment on the Gateway authorization Issue.

The owner command is one separate Gateway `workflow.dispatch` request, authored by the trusted owner in the Gateway Issue Inbox. It targets `.github/workflows/gateway-branch-cleanup-batch.yml` on `main` and supplies `authorization_issue_number` plus the exact `authorization_sha256`. The request also binds the dispatcher-injected `gateway_request_id`, `source_issue_number`, `actor_id`, and `actor_login`; the workflow verifies the Gateway App run actor and the trusted human actor before minting the target token.

One owner-authored `workflow.dispatch` request creates one queue admission and one workflow run for the whole batch. The workflow uses `workflow_dispatch`, not `issue_comment`; ordinary comments do not start cleanup jobs. No per-ref child Issues or per-ref Apply dispatches are created.

## Shared inventory and per-ref safety

The workflow inventories the target repository once for:
The merged-PR proof lookup is repository-bound: every exact commit is read with `Repository.object(expression: <sha>)` beneath the `repository(owner, name)` root. Each query carries at most three `associatedPullRequests` connections, requests at most 17 nodes per page, and reads `pageInfo`; every additional page is fetched with its exact cursor. A missing object, malformed page, repeated/missing cursor, or the 10-page-per-commit bound is exhausted rejects the preflight before any ref mutation. The query never uses an unbound query-root `object` field. The request budget includes every initial proof chunk and every pagination follow-up.

- exact default branch and candidate ref IDs/SHAs (GraphQL aliases, independent of branch enumeration order or the first 100 refs);
- branch metadata and protection state;
- active branch-target rulesets and their ref-name include/exclude conditions;
- open PR head/base references;
- open Issue references;
- active Actions runs;
- exact merged-PR evidence for DELETE candidates.

Each candidate is validated independently against that shared snapshot. An incomplete shared inventory or changed default-branch name/SHA aborts the entire batch before mutation. A candidate with a stale/missing SHA, protected branch, matching active ruleset, open PR/Issue dependency, active workflow, or missing exact merged-PR proof (for DELETE) is rejected individually; unrelated safe candidates may proceed. DISCARD remains an explicit owner decision and is never inferred from missing proof.

All accepted refs are re-read immediately before mutation, including the default branch and exact ref node IDs/SHAs. The workflow sends GraphQL `deleteRef` aliases in chunks of at most 10, continues independent chunks after a structured/transport mutation failure, then performs one exact-ref postflight inventory. The result comment records each ref as `deleted_verified`, `still_present`, or `rejected_preflight`, along with its expected and observed SHA/reason. A mutation error does not override a successful absence read-back.

GitHub does not provide an atomic compare-and-delete for refs. The exact-SHA checks are mandatory preconditions, not a server-side lease; this limitation is acknowledged once in the authorization record.

## Request-count and performance model

For an all-DELETE batch of N refs, the base ref-specific GraphQL request count is:

`3 + ceil(N / 3) + ceil(N / 10) + P`

The three shared requests are initial exact-ref inventory, immediate pre-mutation revalidation, and postflight read-back. Proof lookup uses at most three commit connections per query with 50 associated PRs per page; `P` is the number of additional proof-pagination queries after the first page (at most nine follow-ups per commit). Delete mutations remain chunked at 10 refs. With no extra proof pages, the base counts are 5, 8, 25, and 47 for 1, 10, 50, and 100 refs respectively. Branch/PR/Issue/Actions/ruleset inventories are shared per batch, not repeated per ref. This is a deterministic request-count model, not a measured latency claim; production p50/p95 timing must be collected from equivalent completed runs before setting an SLO.

## Compatibility

- Single-ref `rest.refs.delete` remains unchanged and continues through the normal Issue Inbox.
- The batch workflow is the explicit GH-005 batch execution mode; do not create one child request per ref when this mode is available.
- Batches never cross target repositories. Submit one authorization record/workflow run per target repository.
