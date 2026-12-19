# Troubleshooting

## The Issue does not trigger Preview

- Confirm the Issue was opened in the Gateway fork, not the upstream repository.
- Confirm its title starts with `[Gateway Request]`.
- Confirm the body starts with the exact `gateway-request:v1` marker.
- Confirm GitHub Actions are enabled and the Preview workflow exists on the default branch.

## Preview rejects the requester

- Check the authenticated GitHub user's numeric ID with `gh api user --jq .id`.
- Confirm that exact numeric ID is in the fork's `.github/control-plane-policy.json` `trusted_actor_ids`.
- Do not use a login, display name, or caller-supplied actor field.

## Apply cannot mint an App token

- Confirm `GATEWAY_APP_ID` is a repository Actions variable in the Gateway fork.
- Confirm `GATEWAY_APP_PRIVATE_KEY` is a repository Actions secret in the Gateway fork.
- Confirm the App is installed on the exact target repository.
- Confirm the installation approved the permissions required by the operation.
- Do not solve this by adding the private key or a PAT to the target repository.

## GitHub returns 403, 404, or RATE_LIMITED

These responses are not interchangeable. A 403 can be a permission denial or a provider rate limit; the Gateway classifies rate limiting from provider signals. A 404 may indicate a missing resource or that the App cannot see it. Inspect the sanitized result and exact workflow run before changing permissions.

For a non-rate-limit 403:
1. Read `x-accepted-github-permissions` when GitHub supplies it. This is the endpoint's accepted permission hint, not proof of the installation's current grant.
2. Compare that hint with the GitHub App's configured permissions and the permissions approved for the exact repository installation. Permission changes require installation-owner approval before new grants become effective.
3. Verify that the App is installed on the exact target repository and that the request used the intended repository-scoped installation token.
4. Check the endpoint's entry in `gateway/api_contract.py` and the capability catalog; do not infer permissions from the HTTP method alone.
5. Use `x-github-request-id` to correlate with GitHub Support or provider-side diagnostics when needed. The Gateway emits only this bounded identifier and the accepted-permissions hint, never raw response bodies or arbitrary headers.

A missing accepted-permissions hint is not evidence that the endpoint needs no permission. Do not broaden token scopes or retry a permission denial automatically. A 404 remains ambiguous until repository visibility, exact resource identity, and installation access have been independently checked.

For an explicit rate-limit rejection, inspect the reported headers and UTC retry time. The `gateway-queue:v1` marker records the retry time and attempt. The scheduled queue scans both open and closed labeled Issues, but only explicitly safe rate-limit failures are eligible for retry.

After Apply publishes a result, the next queue scan reconciles the result status and run reference into the queue marker and removes the discovery label. If the Issue is already closed, it is still eligible for this reconciliation. A `manual_review` state means no matching terminal result could be verified, the result was partial/conflicting, or the bounded retry limit was reached. Inspect the recorded queue workflow run, Apply result comment, and target resource before creating a new request.

An expired lease is not evidence that an operation did not happen. The queue inspects the exact run associated with the lease; only an explicitly active run can receive a bounded lease extension. Completed or unverifiable runs without a matching result stay in `manual_review`. Never replay an ambiguous mutation or broaden permissions automatically.

## A write may have succeeded but no result appeared

A remote write can succeed before result publication fails. Inspect the target resource and the exact Apply run before retrying. Do not replay the same request ID, and do not create a new request ID until the prior outcome is understood.

## A workflow dispatch returned success

Dispatch acceptance is not workflow completion. Find the exact correlated target run and inspect its terminal conclusion.

## Topics unexpectedly changed

The GitHub Topics endpoint replaces the entire list. Read the current Topics, apply the intended delta while preserving all existing entries, and read back the final list.

## Ref deletion was blocked or uncertain

GH-005 checks the expected SHA, branch protections, and open PR references before deletion. For unique branch commits it compares only the changed paths using bounded nonrecursive tree lookups (maximum 200 tree reads, with an 8 MB cap per nonrecursive tree response), avoiding a full recursive repository-tree response. All other API responses and recursive tree reads retain the 1 MB cap. Active workflow inventory is server-filtered to the five active statuses with 20 records per page instead of downloading full branch history. A missing, malformed, truncated, or over-budget path tree or workflow inventory is a hard refusal; preserve/integrate the branch content rather than bypassing the guard. GitHub does not provide atomic compare-and-delete for refs, so an external concurrent update can still race with the preflight. Verify the ref state before attempting another operation.

## Why GitHub shows a Deployments section

This repository does not deploy a hosted application. GitHub also records a Deployment when an Actions job targets a protected Environment, because Environments provide approval rules and deployment-branch restrictions.

- `github-admin` is an Environment protection boundary used by privileged Gateway jobs. Its required reviewers, self-review prevention, and `main`-only deployment branch policy are independently verified by the control-plane workflow. Its Deployment entries are workflow authorization records, not releases or running services.
- The retired target-local metadata workflow was removed. Description/Topics changes use GH-012 through the central Gateway Issue Inbox. GH-019 inspects and deletes unused Environments only after exact configuration preconditions, zero Deployment records, no workflow/template references, and explicit confirmation that protection rules and Environment secrets/variables will be removed. The active `github-admin` Environment remains protected and is still used by control-plane and Projects v2 workflows.
- Deployment records and Environments are separate resources. GH-010 can mark a deployment `inactive` and delete that exact record after environment/SHA checks; this does not remove an Environment or its protection rules. Use this to clean obsolete records rather than weakening approval controls. Never relabel a failed record as successful.

Use the Actions tab to inspect workflow runs. The Deployments tab is not a product health or application-release dashboard for this project.
