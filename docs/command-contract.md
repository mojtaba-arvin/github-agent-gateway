# Command contract v1

See command-v1.schema.json. The exact top-level fields are required; unknown fields fail closed.

Example:

```json
{
  "schema_version": 1,
  "request_id": "req-20261206-000001",
  "idempotency_key": "idem-20261206-000001",
  "actor_id": 6056661,
  "repository": "mojtaba-arvin/example-repo",
  "operation": "issues.create",
  "priority": "P1",
  "payload": {"title": "Investigate deployment", "body": "Created by the authorized agent."},
  "created_at": "2026-12-06T12:00:00Z"
}
```

Supported operations are deliberately narrow: issues.create, issues.update, issues.comment, issues.add_labels, pull_requests.create, and repository.dispatch. The REST executor constructs endpoints internally; callers cannot supply URLs, HTTP methods, headers, arbitrary GraphQL, shell commands, or workflow names.

The command actor_id is an assertion, not proof. The private caller must compare it to GitHub's authenticated github.actor_id and the reusable workflow repeats that comparison. Only numeric user IDs in the private allowlist authorize requests.

Idempotency keys are stable per logical request. The private inbox stores a SHA-256 marker and operation fingerprint in the audit record. Since GitHub does not provide a cross-resource transaction or compare-and-swap for Issue comments/labels, handlers use at-least-once delivery and read-after-write verification.
