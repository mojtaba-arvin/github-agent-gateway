# Private control repository integration

The public gateway repository intentionally does not contain privileged secrets or a command inbox. Configure the private mojtaba-arvin/commands repository as follows.

## Required private configuration

- Store the GitHub App private key only as a private repository Actions secret (for example AGENT_APP_PRIVATE_KEY); store App ID as a non-secret variable. Never copy either to target repositories or this public repository.
- Store trusted numeric actor IDs and exact allowed owner/name repositories as protected private configuration. Do not read these values from Issue bodies, comments, PR descriptions, or workflow artifacts.
- Grant the App only permissions needed by enabled operations. Mint a token scoped to one target repository and minimum permissions for each execution.
- Keep ingress and scheduler workflows in this private repository. Use GitHub Issues as durable command records with explicit states: agent:queued, agent:claimed, agent:running, agent:succeeded, agent:failed, and agent:blocked.

## Calling the reusable workflow

The private workflow calls:

```yaml
jobs:
  execute:
    uses: mojtaba-arvin/github-agent-gateway/.github/workflows/reusable-command.yml@<REVIEWED_IMMUTABLE_COMMIT_SHA>
    with:
      gateway_ref: <SAME_REVIEWED_IMMUTABLE_COMMIT_SHA>
      command_json: ${{ needs.parse.outputs.command_json }}
      trusted_actor_ids_json: ${{ vars.AGENT_TRUSTED_ACTOR_IDS_JSON }}
      allowed_repositories_json: ${{ vars.AGENT_ALLOWED_REPOSITORIES_JSON }}
      allowed_operations_json: '["issues.create","issues.update","issues.comment","issues.add_labels","pull_requests.create","repository.dispatch"]'
    secrets:
      GATEWAY_TOKEN: ${{ secrets.SHORT_LIVED_INSTALLATION_TOKEN }}
```

The private workflow must mint SHORT_LIVED_INSTALLATION_TOKEN in a separate privileged job using the existing App identity, scoped to one target repository. Use a reviewed full commit SHA for actions/create-github-app-token; do not use a floating action tag in the privileged path. Do not grant the token to the ingress/parser job. The reusable workflow actor check uses the authenticated github.actor_id of the caller run.

## Inbox and scheduler requirements

- Only issues.opened and issue_comment.created events in this private repository may enqueue work; verify event type, Issue number, actor ID, and exact command marker before scheduling.
- A public comment is never sufficient authorization. The private inbox is not exposed to untrusted collaborators.
- Serialize scheduler claims with concurrency.group agent-gateway-scheduler, cancel-in-progress false, and queue max. A single scheduler scans all queued records and selects the highest effective priority; it must not rely on Actions run arrival order.
- The private scheduler can checkout this gateway repository at the same immutable SHA and call python -m gateway.cli select with GATEWAY_QUEUE_JSON containing up to 100 normalized records. The CLI returns a base64-encoded selection so command content cannot inject workflow output syntax. Only records explicitly labeled agent:queued are eligible.
- Use P0/P1/P2/P3 and one-tier aging per 60 minutes. A running job is not preempted.
- Reconcile expired leases after 20 minutes, but only requeue after checking the idempotency marker and target state.
- Use workflow_dispatch or repository_dispatch for downstream workflow triggers; do not assume events created with GITHUB_TOKEN trigger arbitrary workflows.

This repository currently provides the reusable validation/execution workflow and pure core. The private inbox ingress, durable Issue adapter, scheduler orchestration, token minting, audit persistence, and reconciler still need to be installed in commands before the end-to-end gateway is operational.
