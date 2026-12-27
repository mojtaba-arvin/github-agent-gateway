# Issue label policy

## Reserved Gateway Inbox labels

The following labels are reserved for Gateway transport Issues. They are not generic labels for bugs in Gateway, work about Gateway, or requests to change Gateway itself.

| Label | Exact body marker | Protocol |
| --- | --- | --- |
| `gateway-request` | `gateway-request:v1` | One single-request envelope |
| `gateway-batch` | `gateway-batch:v1` | One bounded batch of public, read-only subrequests |

A single Issue body must use exactly one of these protocol markers. The marker must be the first complete line, followed by a valid JSON envelope. The batch protocol additionally requires a canonical SHA-256 manifest digest and no more than 100 subrequests.

The Inbox preview/admission workflow adds the corresponding label only after the request envelope, actor, target visibility, installation membership, duplicate, idempotency, and policy checks pass and the request has been durably admitted to the queue. The repository-wide label-policy workflow validates the relevant body protocol and removes a reserved label from an Issue that does not carry a valid envelope, including when a label is supplied during Issue creation or added later.

For `gateway-batch`, the label-policy workflow validates the batch schema and digest. The queue admission path must additionally verify that every target is public and included in the current verified App installation inventory. A structurally valid batch is not, by itself, admission authorization.

The policy automation:
- runs when an Issue is opened, edited, or labeled;
- removes only ineligible reserved Gateway Inbox labels;
- preserves all unrelated labels and their order;
- never rewrites Issue titles or bodies or changes Issue state;
- does not apply either reserved label to pull requests;
- never adds a reserved label; admission remains the only label writer.

Use ordinary taxonomy labels such as `bug`, `kind:bug`, and subsystem labels for engineering work. The separate `gateway:request` label has a different meaning and is not changed by this policy.
