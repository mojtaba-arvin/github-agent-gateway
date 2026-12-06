#!/usr/bin/env bash
set -Eeuo pipefail
repo="mojtaba-arvin/github-agent-gateway"
merge_sha="2d14c99280178b6e37e43b39b655e79e1ec1341d"
declare -A refs=(
  ["chore/issue-1-establish-repository-governance"]="b03845613ac5556c5f570eb081ebcdb8dff31f57:2"
  ["chore/issue-1-enforce-repository-policies"]="01053d33bf80d7607d8f181c3ecec5c3e1745a0e:3"
  ["feat/issue-11-gateway-branch-cleanup-task"]="d47b62392c2b28dbe1f4eac1b8a7372505bf4c79:11"
)
fail() { echo "REFUSING CLEANUP: $*" >&2; exit 1; }
[[ "${GH_REPO:-}" == "$repo" && -n "${GH_TOKEN:-}" ]] || fail "wrong repository or missing token"
gh auth status >/dev/null
[[ "$(gh api "repos/$repo" --jq .default_branch)" == main ]] || fail "default branch changed"
pr4="$(gh api "repos/$repo/pulls/4")"
python3 - "$merge_sha" "$pr4" <<'PY'
import json,sys
p=json.loads(sys.argv[2])
assert p.get("merged_at") and p.get("merge_commit_sha")==sys.argv[1], "replacement PR #4 merge evidence changed"
PY
status="$(gh api "repos/$repo/compare/$merge_sha...main" --jq .status)"
[[ "$status" == ahead || "$status" == identical ]] || fail "replacement commit is not in main"
for branch in "${!refs[@]}"; do
  IFS=: read -r sha prnum <<< "${refs[$branch]}"
  if b="$(gh api "repos/$repo/branches/$branch" 2>/dev/null)"; then
    python3 - "$b" "$sha" <<'PY'
import json,sys
b=json.loads(sys.argv[1])
assert b["commit"]["sha"]==sys.argv[2] and b["protected"] is False, "branch SHA/protection changed"
PY
  else
    b=""
  fi
  p="$(gh api "repos/$repo/pulls/$prnum")"
  python3 - "$p" "$sha" "$branch" <<'PY'
import json,sys
p=json.loads(sys.argv[1])
assert p["state"]=="closed" and p.get("merged_at") is None, "old PR is not closed-unmerged"
assert p["head"]["sha"]==sys.argv[2] and p["head"]["ref"]==sys.argv[3], "old PR head changed"
PY
  [[ "$(gh pr list --repo "$repo" --state open --head "mojtaba-arvin:$branch" --json number --jq length)" == 0 ]] || fail "open PR references $branch"
  if [[ -z "$b" ]]; then
    echo "ALREADY ABSENT (historical PR/head verified): $branch"
  fi
done
for branch in "${!refs[@]}"; do
  if gh api "repos/$repo/branches/$branch" >/dev/null 2>&1; then
    echo "Deleting $branch"
    gh api --method DELETE "repos/$repo/git/refs/heads/$branch"
  else
    echo "Skipping already-absent ref: $branch"
  fi
done
for branch in "${!refs[@]}"; do
  gh api "repos/$repo/git/ref/heads/$branch" >/dev/null 2>&1 && fail "$branch still exists"
  echo "VERIFIED ABSENT: $branch"
done
