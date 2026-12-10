---
name: branch-lifecycle
description: Inventory and manage Git branches using verified PR, workflow, and checkpoint evidence; use when creating, reusing, closing, or cleaning up branches.
---

# Branch Lifecycle

## Trigger

Load for repository adoption, multi-step implementation, branch creation/reuse, PR completion, branch cleanup, or any task where the relationship between remote branches and active work matters.

Do not load merely to rename a branch or inspect one known ref when no lifecycle decision is involved.

## Authority

- The target repository's `AGENTS.md`, branch naming policy, contribution rules, and GitHub protections are authoritative.
- This Skill defines lifecycle evidence and safe operating procedure. It does not impose a numeric limit on branches, PRs, or concurrent work.
- Never infer permission to delete or rewrite a branch from its age, naming, merge status, or apparent inactivity.
- Never force-push, rewrite shared history, bypass protections, or write directly to a protected default branch.

## Inventory: build a reconciled view, not a guessed list

1. Read repository metadata and the exact default-branch SHA.
2. Enumerate remote branch refs completely. Follow every pagination cursor/page until the API reports no next page. Record the query, page/cursor, returned count, and completion state.
3. Independently enumerate all open PRs across all pages. Record each PR number, state, head repository, head ref, head SHA, base ref/SHA, draft state, and update time.
4. For every open PR head, directly resolve `refs/heads/<head-ref>` in its head repository. Do not infer branch absence from a branch-list response. A PR can retain head-ref metadata even when its branch ref has been deleted; report these as distinct facts.
5. Enumerate relevant active workflow runs across all pages and correlate by repository, head ref, head SHA, PR number, and terminal state. A historical workflow run is not active work.
6. Inspect documented pre-PR checkpoints, linked Issues, and explicit in-progress work records when the repository uses them.
7. Reconcile the datasets by exact repository/ref/SHA. Preserve source evidence and identify discrepancies.

### Completeness and failure behavior

- A list is complete only when pagination is exhausted and the API's terminal page/cursor is observed.
- An empty or short first page is not proof that no additional refs exist.
- A failed, permission-denied, rate-limited, truncated, or partially paginated query is `INCOMPLETE`, not an empty result.
- If a known PR references a branch omitted from the branch listing, directly resolve the ref and investigate pagination, head-repository mismatch, and branch deletion before classifying it.
- Do not block new work merely because inventory is incomplete or many branches exist. Continue only with the evidence needed for the specific operation; clearly disclose any unresolved inventory uncertainty.
- Never claim a branch is absent unless the exact ref lookup in the correct head repository confirms absence.

## Lifecycle classification

Classify each non-default branch independently:

- **Active:** supported by a current open PR head, non-terminal workflow, or explicit current checkpoint. Record the exact evidence and SHA.
- **Historical:** all relevant PR/workflow/checkpoint lookups completed and no current activity remains. A merged/closed PR or terminal workflow is evidence, not automatic deletion authorization.
- **Unresolved:** available evidence is contradictory or insufficient. State exactly which lookup is missing or inconsistent.

A branch may have multiple activity reasons. Do not classify by name prefix, age, raw branch count, or a single incomplete list response.

## Create and reuse

1. Read the target naming convention and choose a unique, descriptive name consistent with it.
2. Before creating a ref, check the exact branch name and any linked PR/Issue for existing work.
3. Reuse an existing branch only when its base/parent, current SHA, intended task, and changed content are verified as the same work. Do not overwrite divergent work.
4. Create from the exact observed base SHA. Re-read the default branch immediately before creation; if it moved, refresh the plan.
5. Keep unrelated work on other branches untouched. Branch count is not an admission control.

## Close and clean up

- Close or merge PRs only under explicit user intent and the target's merge procedure.
- Delete a branch only when cleanup is explicitly authorized, the exact ref and expected SHA are verified, it is not the default/protected branch, no open PR or active workflow depends on it, and target policy permits deletion.
- Re-read the ref immediately before deletion and verify absence afterward. If the SHA changed, stop.
- Prefer GitHub's automatic deletion after a merged PR when configured; do not manually delete an unmerged or advanced branch.
- Never delete branches as a side effect of Bootstrap adoption or routine inventory.

## Required report

Report:
- default branch and exact observed SHA;
- branch-list pagination completion and any errors;
- open PR heads and direct-ref verification;
- active workflow evidence;
- each branch's Active/Historical/Unresolved classification with evidence;
- the exact branch selected/reused and its base SHA;
- any cleanup action separately authorized and verified.

Distinguish `REF_PRESENT`, `REF_ABSENT`, and `REF_LOOKUP_FAILED`. Distinguish a complete inventory from an incomplete one. Do not convert missing evidence into a policy violation or a numeric-capacity blocker.

## Consumer customization

Check `agent-customizations/skills/branch-lifecycle.md`; if present, load it under the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). It may add repository-specific inventory sources, branch naming context, and cleanup safeguards, but it may not impose a shared numeric branch limit or weaken explicit authorization and exact-SHA checks.


## Executable reconciliation contract

The Skill separates three responsibilities:

1. **Branch Inventory** collects all remote branch refs and records pagination completion, page errors, truncation, repository identity, ref, and SHA.
2. **PR Inventory and Reconciliation** independently collects open PR metadata and direct head-ref lookups in each PR's head repository. The pure reconciler at `scripts/github-repository-bootstrap/branch_reconciliation.py` consumes those observations; it does not call GitHub or mutate refs.
3. **Branch Lifecycle** consumes reconciled evidence and classifies work as Active, Historical, or Unresolved. It owns create/reuse/cleanup decisions, not GitHub data collection.

The input contract is `schemas/branch-inventory-reconciliation-v1.schema.json`. Run the deterministic pure function `reconcile_inventory(snapshot)` after collecting both inventories and direct-ref observations. Match only exact `(head_repository, head_ref)` pairs and compare exact SHAs.

Reconciliation states are:
- `MATCHED`: branch inventory and direct ref agree with the PR head.
- `PR_HEAD_RESOLVED`: branch-list entry is absent, but direct lookup in the head repository resolves the exact PR head SHA.
- `UNRESOLVED`: direct lookup is missing, failed, or authoritatively not-found; only explicit not-found is reported as `REF_ABSENT`.
- `STALE`: observed SHA values disagree.
- `INVENTORY_INCOMPLETE`: either paginated inventory is incomplete; absence cannot be inferred.

These are reconciliation states, not lifecycle states or cleanup authorization. Preserve observations and reasons. Inventory collection remains external; this repository does not claim to include a live GitHub API collector.
