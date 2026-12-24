# Bootstrap consumer rollout policy

The scheduled consumer rollout remains the reconciliation path for repositories enrolled by a valid Bootstrap manifest. Enrollment is not expanded by a separate owner confirmation step: the configured GitHub App installation and the manifest contract define the eligible set.

## Legacy schema-v1 adoption

Schema-v1 manifests are migration candidates, but they do not carry the full schema-v2 destination policy. Their safe default is:

- Updates remain enabled for the registered migration channel.
- Required checks and exact Preview/Apply binding remain mandatory.
- Native PR auto-merge is **disabled by default** (`auto_merge: never`).
- A valid explicit destination `update_policy` may opt in to auto-merge.

Malformed explicit policies fail closed and exclude the repository from lifecycle processing. Schema-v2 manifests continue to use the normal `DEFAULT_UPDATE_POLICY` and their explicit opt-out controls.

This distinction prevents legacy migration PRs from merging automatically merely because an old manifest lacks the newer policy object. The scheduled reconciler, read-only Preview, exact Apply binding, independent PR/Issue read-back, and Gateway-mediated branch cleanup remain unchanged.
