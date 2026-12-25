# Gateway Protocol v1

## Purpose

For end-user request routing, use the [User guide](../../operator/user-guide.md) and [Agent guide](../agent-guide.md). Operators configuring an independent fork should follow the [Fork setup](../../operator/fork-setup.md).

Gateway Protocol v1 is the client-neutral JSON contract between an agent/client and the GitHub Agent Gateway. It is not tied to ChatGPT, a particular model, or a particular authoring interface. The GitHub Issue Inbox is the first deployed transport adapter; the protocol payload itself is plain JSON and can be produced and validated by any client.

The canonical request and result schemas are:

- `schemas/gateway-protocol-v1.schema.json`
- `schemas/gateway-protocol-result-v1.schema.json`

The Issue Inbox keeps its transport marker `gateway-request:v1`. The marker is not part of the protocol payload. Other adapters call `gateway.protocol.parse_protocol_payload` directly.

## Gateway instance qualification

Before a client submits a request, it must resolve the operator-selected Gateway instance and qualify the exact target. The operator configuration contract is defined in [Gateway Instance Discovery](gateway-instance-discovery.md) and `schemas/gateway-instance-config-v1.schema.json`. The Gateway repository is resolved by numeric repository ID; the owner/name locator is not an identity substitute. Verify live visibility, the pinned full commit SHA, the Skill version at that SHA, the exact target repository ID, App installation, and the minimum permission grants. Missing evidence is a structured failure and must stop before an Inbox write. Never default to the upstream repository or infer the Gateway from the target owner.

`BOOTSTRAP_CHILD` returns a deterministic Gateway-owned file plan only. The Bootstrap parent owns combined Preview, conflict detection, the single adoption PR, merge, and read-back.

## Request envelope

A request contains exactly `schema_version`, `request_id`, `operation`, `target`, and `params`.

- `schema_version` is the request schema version (1).
- `request_id` is a unique idempotency/correlation key. Reusing an ID is rejected across the Gateway request inbox.
- `operation` is a registered Gateway capability operation.
- `target.repository` is the exact GitHub repository scope.
- `params` is operation-specific and validated by the capability contract.

The request never contains an actor identity, token, private key, Authorization header, API host, or arbitrary URL. GH-022 may include the operator-selected numeric GitHub App ID as non-secret identity metadata; it is checked against the live target installation and is not an authentication credential. The authenticated actor is derived from the transport context and checked by the adapter before execution. Never trust a caller-supplied actor field.

### GH-022 — Gateway instance qualification

The `gateway.instance.qualify` operation accepts an exact `instance_config` object (repository locator and numeric ID, App ID, immutable SHA, expected visibility, and Skill version) plus a non-empty `required_permissions` map. It uses the Gateway workflow's read-only token to verify the selected Gateway repository, locator redirect, pinned commit, and canonical Skill `VERSION`; it uses the short-lived App token already minted for the exact target to verify target metadata and exact repository scope through `/installation/repositories`. The App ID comes from the same protected token-mint step's configured client ID; the installation ID comes from that action's `installation-id` output. The operation never calls JWT-only `GET /installation`. The requested permission subset is verified by successful token creation with those exact permission inputs. The result preserves the stable `GATEWAY_*` status and qualification stage. It performs GET requests only and creates no Issues, refs, commits, PRs, or workflow runs. No token or credential is accepted in the request payload.

The public Inbox privacy preflight still runs before App-token creation. A public Gateway refuses private, internal, or unknown targets; qualification cannot override that boundary.

## Permission and execution semantics

The Gateway resolves REST permissions from the endpoint/method catalog. Generic GraphQL queries are repository-bound and use an explicit repository-scoped read permission subset. Mutations require exactly one reviewed root field, an `input.repositoryId` bound to `$repositoryId`, and a live match between that variable and the target repository's immutable GitHub node ID. The Gateway derives the exact minimum App permission from the mutation root and rejects caller-supplied permission mismatches; unreviewed mutation roots fail closed. Mutations are high-impact and GraphQL POSTs are never automatically retried. The Gateway enforces transport and resource-scope safety, not consumer-specific product policy; the consumer applies its own local policy before submission. Static query limits cap documents at 1,600 lexical tokens and selection depth 12; read queries additionally cap three paginated connections and estimated fan-out at 5,000 nodes. GitHub's returned query cost and rate-limit errors remain authoritative. Read queries can opt into a bounded cursor helper (`connection_path`, `after_variable`, `first_variable`, `max_pages` 1–10); every page is retained and the result exposes `complete`, `page_count`, and `next_cursor`. Hitting the page/result budget returns `partial`, never a false complete result. Per-page rate-limit headers are surfaced; 403 permission denial and primary/secondary rate limits have distinct `FORBIDDEN`/`RATE_LIMITED` codes. GraphQL POSTs are never automatically retried. The Gateway never broadens permissions after a denial. Tokens are short-lived and scoped to one target repository. Non-idempotent operations are not automatically retried.

A dispatch result means that GitHub accepted the dispatch; it does not mean the target workflow succeeded. Workflow status/cancellation are separate operations. Mutations are read back where the operation supports it. A failure after a remote mutation but before result publication can remain ambiguous; inspect the target resource before replaying.

### Explicit release-workflow retry

The registered `rest.releases.publish_from_workflow` operation alone may accept optional `params.retry_of_issue_number`. This is not an automatic retry and does not permit replay of an ambiguous Apply. The referenced predecessor must be closed and carry the latest trusted `RELEASE_WORKFLOW_SAFE_TO_RETRY` reconciliation receipt with complete evidence for the exact annotated tag, workflow path/ID, terminal failed-or-cancelled tag-push run, artifact name/expiry, and absence of draft or published release.

The follow-up is a distinct request with a new request ID and body digest, but the identical semantic release idempotency key. Preview, claim admission, and execution revalidate the receipt. Claim admission reuses the predecessor's existing idempotency tombstone; execution never recreates or retargets the tag and may ignore only the exact predecessor run before dispatching at most one correlated `workflow_dispatch`. An exact published release is resolved as completed; drafts, usable artifacts without a release, partial inventories, and mismatches remain unresolved. No other operation accepts this exception.

## Result envelope

Every executor result includes `protocol_version: 1`, `request_id`, `operation`, `repository`, `capability_id`, and a status. Supported statuses are:

- `ok`: operation completed and any required verification passed.
- `dispatched`: workflow dispatch accepted and correlated to a target run.
- `already_dispatched`: the same request ID is already represented by a target run.
- `dispatched_unmatched`: GitHub accepted the dispatch, but no correlated run appeared within the bounded lookup window. This is nonterminal and ambiguous; keep the request open, reconcile by exact request ID, and never treat it as success or blindly redispatch.
- `result_unconfirmed`: a mutating operation may have been accepted or partially applied, but its exact postcondition could not be verified. Keep the request open, preserve its durable claim, permit only exact read-only reconciliation, and never automatically replay the mutation.
- `partial`: GraphQL returned partial data together with errors.
- `error`: the operation returned a structured failure.

The Issue Inbox renders the result as a `gateway-result:v1` comment. That comment wrapper is transport-specific; the JSON result is protocol-level. For `workflow.dispatch`, callers may request the authenticated source Issue number, actor ID, and actor login as reserved target-workflow inputs. Gateway injects those values only after re-fetching the exact source Issue and matching its human author ID to the authenticated Issue event; callers cannot supply or override them. The target workflow must declare each selected input, and Gateway validates those declarations before dispatch. Successful Issue Inbox result comments also include a non-secret `Gateway App: <slug>[bot]` attestation sourced from the App-token action output. A target workflow dispatched by that App can compare its `github.actor` with this exact value after correlating the result comment to the dispatch request. The slug is public identity metadata, not a credential; no App ID, JWT, private key, or installation token is exposed.

## Compatibility and adapters

The v1 payload is independent of ChatGPT. ChatGPT-specific instructions live under `docs/integrations/chatgpt/`; they are not part of this protocol.

Two adapters are implemented: the GitHub Issue Inbox and `python -m gateway.protocol_cli`. The CLI adapter checks the caller's existing `gh auth status` session and creates a request Issue in the Gateway repository. GitHub authenticates the caller and the Gateway derives the actor from the Issue event; no PAT, App token, or private key is copied into the protocol payload. The CLI requires the GitHub CLI to be installed and already authenticated; it does not install dependencies or require a local repository clone. Other adapters must derive actor identity from their own authenticated context, call the same protocol parser, preserve request IDs, enforce the same actor policy, and publish the same result envelope.

A target repository may enforce its own policy before submission. `examples/consumer-policy.json` and `examples/consumer_policy.py` are an executable example: they restrict the target repository, REST method/path pairs, and exact GraphQL documents. This policy runs in the consumer and is not fetched or interpreted by the Gateway. It is intentionally separate from the Gateway's transport/security contract.

CLI usage from the repository root now requires a previously qualified operator configuration and a short-lived target-scoped Gateway App installation token. `GH_TOKEN` (or `GATEWAY_DISCOVERY_TOKEN`) is used only for Gateway metadata/source reads; `GH_APP_TOKEN` (or `GATEWAY_TARGET_APP_TOKEN`) is used for exact-target metadata and installation qualification. Neither token is written to the request or target files.

```bash
export GH_APP_TOKEN='<short-lived target-scoped installation token>'
cat request.json | python -m gateway.protocol_cli --instance-config operator-gateway.json
```

The adapter performs live read-only discovery and permission checks before `gh issue create`. The optional legacy `--gateway-repository` argument is only a compatibility assertion and must match the configured locator; it cannot bypass discovery. The `gateway.instance_cli` command can be used to qualify the Gateway and target independently without submitting an Issue.

Run the sample consumer policy check before submitting:

```bash
cat request.json | python examples/consumer_policy.py --policy-file examples/consumer-policy.json
```

The CLI is an additional authenticated ingress adapter; it is not a public HTTP service.
