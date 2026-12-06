#!/usr/bin/env bash
set -Eeuo pipefail

readonly repo="mojtaba-arvin/github-agent-gateway"
readonly owner_id="6056661"
readonly issue_number="67"
readonly marker="gateway-branch-cleanup:v1"

fail() { echo "REFUSING BRANCH CLEANUP: $*" >&2; exit 1; }
[[ "${GH_REPO:-}" == "$repo" && -n "${GH_TOKEN:-}" ]] || fail "wrong repository or missing token"
[[ "${GITHUB_REF:-}" == "refs/heads/main" ]] || fail "workflow must execute from main"
[[ "${GITHUB_ACTOR_ID:-}" == "$owner_id" ]] || fail "only the repository owner may trigger cleanup"
[[ "${GITHUB_SHA:-}" == "$(gh api "repos/$repo/commits/main" --jq .sha)" ]] || fail "workflow is not running against current main"

issue="$(gh api "repos/$repo/issues/$issue_number")"
python3 - "$issue" <<'PY'
import json,sys
item=json.loads(sys.argv[1])
assert item.get("state")=="closed" and item.get("state_reason")=="completed", "cleanup issue must be closed as completed by the merged implementation PR"
assert item.get("title")=="chore: clean up superseded closed-PR branches", "cleanup issue title mismatch"
assert item.get("closed_by",{}).get("id")==6056661, "cleanup issue was not closed by the owner"
assert "pull_request" not in item, "cleanup source must be an Issue, not a PR"
PY
implementation_pr="$(gh api "repos/$repo/pulls/68")"
python3 - "$implementation_pr" <<'PY'
import json,sys
p=json.loads(sys.argv[1])
assert p.get("state")=="closed" and p.get("merged_at"), "guarded cleanup implementation PR #68 is not merged"
assert "Closes #67" in (p.get("body") or ""), "implementation PR does not close the expected cleanup issue"
PY

comment="$(gh api "repos/$repo/issues/comments/$GITHUB_COMMENT_ID")"
python3 - "$comment" "$owner_id" "$issue_number" "$marker" <<'PY'
import json,sys
item=json.loads(sys.argv[1])
owner,issue,marker=sys.argv[2:]
assert str(item.get("user",{}).get("id"))==owner, "comment actor is not the owner"
assert item.get("body","").strip()==marker, "comment body must be the exact cleanup marker"
assert item.get("issue_url","").endswith("/issues/"+issue), "comment belongs to another issue"
PY

# Each entry is immutable: branch | expected head SHA | closed-unmerged PR | merged replacement PR.
# The final entry is the accidental empty branch created during issue-number resolution; it is
# constrained to the current main SHA and must have no associated PR.
entries=$(cat <<'EOF'
agent/remove-manual-metadata-approval|e91fa1a78f02fcae13ca2661c7fb2642ad07be91|64|65
docs/issue-24-refresh-gateway-pin|5c2e43ce1167ad4f6511dbf45f63101f66c70340|25|26
docs/issue-33-refresh-gateway-pin|6e68cb38088d59e68601de612779cfefc2234a0e|34|35
docs/issue-60-app-administration-permission|fb46dda61a9495204f87386c59c700a3ed49b7eb|62|63
docs/readme-five-minute-onboarding|25f25875a00953bfc9f40eff11734e714d37f13f|21|23
docs/refresh-gateway-pin-for-metadata-admin|58c3d78ba117c33112d9ebee39deae429dc1e32a|31|35
feat/gateway-metadata-admin-executor|70451587eeb63503490fda4a3bcc68f6315d53ca|42|45
feat/issue-32-app-control-plane|50d5593d689ad14ce6488c77801829a3be50b803|36|39
feat/issue-32-app-control-plane-v2|6e1d005ab48ed4c200e8c3ce1d66190cce1186a2|37|39
feat/issue-32-control-plane-seed|0091e9f31feeb0a606212046a4398154133a01f3|38|39
feat/issue-46-control-plane-metadata|0789a8fcc12b32806072eccba8247c3c305c1dfd|47|48
feat/issue-undefined-gateway-metadata-admin-executor|faf0fb7ef9f07549d993c767796be68e7094715e|44|45
fix/issue-43-reuse-existing-admin-environment|e005c413a787a69521f773d68e4cf6d8d7dc108d|57|58
fix/issue-46-metadata-preview-token|ca58a305ca2185d61748f476da91aa15254f7d6f|49|51
chore/issue-undefined-cleanup-superseded-branches|5341146785be34cdf140892a7c965c1099321fc3|0|0
EOF
)

# Complete preflight for every ref before deleting any branch.
while IFS='|' read -r branch expected_sha old_pr replacement_pr; do
  [[ -n "$branch" ]] || continue
  current="$(gh api "repos/$repo/branches/$branch")" || fail "cannot read branch $branch"
  python3 - "$current" "$expected_sha" "$branch" <<'PY'
import json,sys
item=json.loads(sys.argv[1])
sha,name=sys.argv[2:]
assert item.get("name")==name and item.get("commit",{}).get("sha")==sha, f"unexpected branch head for {name}"
assert item.get("protected") is False, f"refusing to delete protected branch {name}"
PY
  [[ "$(gh pr list --repo "$repo" --state open --head "mojtaba-arvin:$branch" --json number --jq length)" == "0" ]] || fail "an open PR still references $branch"

  if [[ "$old_pr" == "0" ]]; then
    [[ "$replacement_pr" == "0" && "$expected_sha" == "5341146785be34cdf140892a7c965c1099321fc3" ]] || fail "invalid accidental-branch guard"
    accidental_status="$(gh api "repos/$repo/compare/$expected_sha...main" --jq .status)"
    [[ "$accidental_status" == "ahead" || "$accidental_status" == "identical" ]] || fail "accidental branch base is not reachable from main"
    [[ "$(gh api "repos/$repo/git/ref/heads/$branch" --jq .ref)" == "refs/heads/$branch" ]] || fail "accidental ref identity mismatch"
    [[ "$(gh pr list --repo "$repo" --state all --head "mojtaba-arvin:$branch" --json number --jq length)" == "0" ]] || fail "accidental branch unexpectedly has a PR"
  else
    old="$(gh api "repos/$repo/pulls/$old_pr")"
    python3 - "$old" "$expected_sha" "$branch" <<'PY'
import json,sys
p=json.loads(sys.argv[1])
sha,name=sys.argv[2:]
assert p.get("state")=="closed" and p.get("merged_at") is None, f"historical PR for {name} is not closed-unmerged"
assert p.get("head",{}).get("ref")==name and p.get("head",{}).get("sha")==sha, f"historical PR head mismatch for {name}"
assert p.get("base",{}).get("ref")=="main", f"historical PR base mismatch for {name}"
assert (p.get("head",{}).get("repo") or {}).get("full_name")=="mojtaba-arvin/github-agent-gateway", f"historical PR repository mismatch for {name}"
PY
    replacement="$(gh api "repos/$repo/pulls/$replacement_pr")"
    python3 - "$replacement" "$replacement_pr" <<'PY'
import json,sys
p=json.loads(sys.argv[1])
number=sys.argv[2]
assert p.get("state")=="closed" and p.get("merged_at"), f"replacement PR #{number} is not merged"
assert p.get("base",{}).get("ref")=="main", f"replacement PR #{number} does not target main"
assert (p.get("head",{}).get("repo") or {}).get("full_name")=="mojtaba-arvin/github-agent-gateway", f"replacement PR #{number} is from another repository"
assert p.get("merge_commit_sha"), f"replacement PR #{number} has no merge commit"
print(p["merge_commit_sha"])
PY
    merge_sha="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["merge_commit_sha"])' "$replacement")"
    status="$(gh api "repos/$repo/compare/$merge_sha...main" --jq .status)"
    [[ "$status" == "ahead" || "$status" == "identical" ]] || fail "replacement PR #$replacement_pr is not reachable from main"
  fi
done <<< "$entries"

# Delete only after the entire allowlist has passed preflight.
while IFS='|' read -r branch expected_sha old_pr replacement_pr; do
  [[ -n "$branch" ]] || continue
  echo "Deleting verified superseded ref: $branch"
  gh api --method DELETE "repos/$repo/git/refs/heads/$branch" >/dev/null
done <<< "$entries"

# Read-after-write verification for every exact ref.
while IFS='|' read -r branch expected_sha old_pr replacement_pr; do
  [[ -n "$branch" ]] || continue
  if gh api "repos/$repo/git/ref/heads/$branch" >/dev/null 2>&1; then
    fail "$branch still exists after deletion"
  fi
  echo "VERIFIED ABSENT: $branch"
done <<< "$entries"

echo "BRANCH_CLEANUP=PASS deleted=15 preserved=main,feat/issue-27-isolated-privileged-executors"
