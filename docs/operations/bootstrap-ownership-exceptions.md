# Bootstrap ownership exceptions

This document records the reviewed ownership decision for Gateway-specific extensions that share names with Bootstrap-distributed files.

## Decision

The following paths are `owner-managed` in this repository's `bootstrap-manifest.json`:

- `.agents/skills/branch-lifecycle/SKILL.md`
- `.agents/skills/branch-lifecycle/references/branch-disposition-playbook.md`
- `docs/architecture/template-maintenance.md`

These files contain Gateway-specific operational contracts that are not generic Bootstrap template content:

- Complete branch and PR inventory reconciliation, direct-ref observations, and Gateway-specific evidence states.
- GH-005 exact-SHA deletion semantics, batch authorization, active-workflow and linked-Issue preflight, and terminal result verification.
- GH-021 Preview/Apply orchestration, existing-adoption PR identity binding, Gateway token scopes, and non-force PR-branch advancement.

The content is retained in place. It is not discarded, archived, or overwritten to make a Template Update Preview appear ready. The ownership change is recorded in the machine-readable manifest so later Bootstrap updates preserve these paths as destination-owned.

## Compatibility constraints

The Gateway-owned copies continue to follow the shared lifecycle invariants:

- No default archive or provenance tag.
- Archive only when the user explicitly requires preservation and ordinary records are insufficient.
- Use DELETE when no unique material needs preservation.
- Use DISCARD only with explicit authorization and confirmation of unique-content loss.
- Never delete a branch with an open PR, linked active work, or an active workflow.
- Use Gateway GH-005 with exact branch and default-branch SHA preconditions and verify ref absence.
- Keep Bootstrap Preview read-only and Apply bound to the exact READY plan, destination base, and idempotency key.

The three files must be reviewed against the current Bootstrap policy whenever either component changes. A future reclassification to `bootstrap-managed` requires a new compatibility review and a clean, lossless reconciliation.

## Bootstrap source self-adoption

The Bootstrap source repository is never passed through the generic consumer Template Update adapter. It is handled only by GH-021 Preview/Apply.

After GH-021 merges, the consumer-rollout classifier may record the source repository as `no_change` only after a read-only verification proves all of the following on its default branch:

- `bootstrap-manifest.json` records `template_provenance.used=true` and `status=SELF_ADOPTED`.
- The source repository, pinned source commit, and release tag match the current rollout pin.
- `candidate_commit` and `destination_base_sha` are valid and equal.
- GitHub compare confirms the pinned source commit is an ancestor of the candidate, and the candidate is an ancestor of the current default branch (`behind_by=0` for both comparisons).

A missing manifest, mismatched pin, candidate outside the default-branch history, or any API read failure remains `SELF_ADOPTION_REQUIRES_GH021` / deferred. This check is read-only and never authorizes the generic consumer updater to mutate the source repository.

## Verification

The manifest contract test asserts that each exception is `owner-managed` and has no Bootstrap source digest or source path. The original file contents remain intact; no default-branch content rewrite is part of this ownership-only change.
