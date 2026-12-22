# Issue label policy

## Reserved Gateway Inbox label

`gateway-request` is reserved for Gateway Inbox protocol Issues. It is not a generic label for bugs in Gateway, work about Gateway, or requests to change Gateway itself.

An eligible Issue begins its body with the exact protocol marker line:

```text
gateway-request:v1
```

The Inbox preview workflow adds the label only after the request envelope, actor, target, and duplicate checks pass and the request has been durably admitted to the queue. The repository-wide label-policy workflow removes the label from an Issue that does not carry the protocol marker, including when a label is supplied during Issue creation or added later.

The policy automation:
- runs when an Issue is opened, edited, or labeled;
- removes only `gateway-request` from ineligible Issues;
- preserves all unrelated labels;
- never rewrites Issue titles or bodies or changes Issue state;
- does not apply the reserved label to pull requests.

Use ordinary taxonomy labels such as `bug`, `kind:bug`, and subsystem labels for engineering work. The separate `gateway:request` label has a different meaning and is not changed by this policy.
