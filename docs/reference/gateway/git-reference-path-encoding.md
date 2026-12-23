# Git reference path encoding

GitHub's Git References endpoints route hierarchical reference names as nested URL path segments. A ref such as `refs/tags/archive/feature/example` must be requested as:

```text
/repos/OWNER/REPOSITORY/git/ref/tags/archive/feature/example
```

Do not percent-encode the slash separators in the complete ref name (for example, do not send `archive%2Ffeature%2Fexample`). Some GitHub routing paths do not resolve encoded slashes, which can make a successful mutation appear absent during immediate read-after-write verification.

Gateway must escape each ref-name segment independently: preserve `/` as the separator and percent-encode reserved characters within each segment. Use the same canonical construction for singular `GET /git/ref/{namespace}/{ref}` and plural `DELETE /git/refs/{namespace}/{ref}` paths. Keep the original, unescaped full ref name in JSON request bodies and compare it exactly with GitHub's returned `ref`.

This path-encoding rule does not relax ref validation, expected-SHA checks, annotated-tag object verification, deletion safety checks, or repository-scoped App permissions. A failed read-back must never trigger replay of a mutation that may already have succeeded; reconcile by inspecting the canonical path and exact object identity.
