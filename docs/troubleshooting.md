# Troubleshooting

## No workflow run appears

Check all of the following:

1. Actions are enabled in the target repository and allowed by any organization policy.
2. `.github/workflows/agent-task.yml` exists on the target repository's default branch.
3. The event is a new Issue or new Issue comment, not a PR or PR comment.
4. The complete Issue/comment body starts with the exact `agent-task:v1` marker.
5. The event was created after the workflow was merged to the default branch.

If Actions are disabled, execution is unavailable; there is no cross-repository fallback.

## Validation job fails

Inspect the validation job log. Common causes:

- `GATEWAY_ACTOR_ID` is missing, not numeric, or absent from `trusted_actor_ids`.
- `.github/agent-policy.json` is missing from the target default branch or contains unknown/missing fields.
- `gateway_ref` is not a full lowercase 40-character SHA or is not accessible.
- The request has invalid JSON, duplicate keys, unknown fields, or a body larger than 8 KiB.
- `schema_version` is not integer `1`.
- `request_id` is too short/long or contains disallowed characters.
- `task_type` is not exactly `test`, `build`, or `inspect`, or is not enabled by policy.
- `ref` is a branch/tag/name instead of a full lowercase commit SHA.
- `ref` is not an ancestor of the current protected default-branch HEAD. Only already-merged commits can execute; merge the change through normal PR governance and submit a new request using its merged SHA.

The body must contain only the marker and JSON payload. Do not include Markdown code fences or explanatory prose.

## Execution job fails before running the script

- Confirm the requested target SHA exists in the same target repository and is an ancestor of the current default branch.
- Confirm that commit contains `.github/agent-tasks/<task-type>.sh`.
- Confirm the path is exactly named and the script is valid Bash.
- Remember the workflow checks out the requested SHA, not the current default branch. A script added after that SHA will not exist in the checked-out tree.

## Script exits unsuccessfully

The gateway does not install dependencies or guess repository commands. The target-owned script must invoke the correct test/build/inspect commands for that repository. Check the script's output and make the command deterministic and safe to rerun.

## A task appears to run twice

GitHub events and manual workflow reruns do not provide exactly-once semantics. Use a unique request ID and make scripts idempotent. Do not assume a rerun is harmless if the script changes external state.

## Actor is trusted but rejected

Check the numeric GitHub user ID from the authenticated event and compare it with the JSON numeric values in `trusted_actor_ids`. A username string, quoted number, actor ID in the body, or `author_association` does not satisfy this check.

## Need to rotate or upgrade the gateway pin

Review the public gateway commit diff, then update `gateway_ref` in the target repository's `.github/agent-policy.json` through a normal PR. Do not change the pin to `main` or another mutable ref.

## Where to find evidence

- Request: target repository Issue or Issue comment.
- Validation/execution: target repository Actions run.
- Exact target revision: `TASK_REF` and the run checkout.
- Task summary: run summary and logs.
