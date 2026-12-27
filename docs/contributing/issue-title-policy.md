# Issue title policy

## Canonical format

Human-authored Issues must use a Conventional Issue Title:

```text
<type>(<scope>): <lowercase action-oriented summary>
```

The deterministic grammar is:

```regex
^(feat|fix|enhancement|refactor|security|perf|test|docs|ci|build|chore|research|release)\([a-z0-9]+(-[a-z0-9]+)*\): [a-z0-9][a-z0-9 ,:'"/()+=_-]*$
```

- **Type** is required and identifies the nature of the work.
- **Scope** is required, lowercase kebab-case, and identifies the affected subsystem. Prefer the canonical scopes below; add a new scope when the architecture genuinely gains a new subsystem.
- **Summary** is lowercase, specific, action-oriented, and has no trailing period.
- Maximum human-authored title length: **100 characters**.
- Avoid vague summaries such as `updates`, `work`, `misc`, `fix stuff`, `changes`, and `WIP`.
- Imperative wording and meaningful scope are editorial requirements; the validator checks syntax and obvious vague titles, not natural-language semantics.

## Types

| Type | Use |
|---|---|
| `feat` | Add a capability |
| `fix` | Correct incorrect or failing behavior |
| `enhancement` | Improve an existing capability without introducing a distinct feature |
| `refactor` | Restructure implementation without intended behavior change |
| `security` | Address a security or authorization concern |
| `perf` | Improve performance or resource use |
| `test` | Add or correct tests and validation |
| `docs` | Change documentation |
| `ci` | Change CI, Actions, or automation |
| `build` | Change build or packaging behavior |
| `chore` | Routine maintenance that does not fit another type |
| `research` | Investigate an option or produce an evidence-based evaluation |
| `release` | Prepare or manage a release |

Choose the most specific type. Do not use `chore` as a catch-all for feature work or bug fixes.

## Recommended scopes

Use the narrowest relevant subsystem, for example:

`api`, `protocol`, `inbox`, `execution`, `auth`, `permissions`, `policy`, `bootstrap`, `qualification`, `artifacts`, `ci`, `docs`, `governance`, `operations`, `workflow`, `repository`, `projects`, `testing`.

Scopes are intentionally syntax-validated rather than frozen to this list. Update this recommendation when subsystem boundaries change; do not reject a legitimate new scope solely because it is not listed here.

## Reserved machine-generated Issue titles

The Gateway Inbox uses Issue titles as a transport-level discriminator. These prefixes are reserved and are not human-authored Conventional Issue Titles:

- `[Gateway Request] <operation> — <target>[: <action>]` — Issue Inbox v1 request.
- `[Gateway Protocol] <operation> <request_id>` — Protocol v1 CLI adapter request.
- `[Gateway Batch] <batch_id> — <count> read-only requests` — Gateway Batch v1 envelope containing a bounded batch of public read-only subrequests.

The title exception does **not** relax or replace validation of the relevant body marker, JSON schema, canonical batch digest, actor, target visibility, request ID, operation registry, permissions, or replay controls. For Gateway Batch v1, `normalize_gateway_batch_title.py` derives the canonical title from the validated `gateway-batch:v1` manifest; the batch title policy workflow normalizes it on Issue open/edit. V1 accepts only public targets and read-only metadata operations. Do not invent additional reserved prefixes. If a new machine-generated title is needed, document its exact producer and contract here before using it.

## Examples

Valid:

- `feat(protocol): add stable gateway instance locator`
- `fix(inbox): handle missing branch references`
- `enhancement(execution): support pull request branch updates`
- `security(auth): enforce operation-scoped authorization`
- `test(qualification): verify child execution attestation`
- `docs(operations): explain failure recovery`
- `research(execution): evaluate isolated child execution`

Invalid:

- `Add branch update support` — missing type and scope.
- `feature(protocol): add branch updates` — unsupported type.
- `feat(Protocol): add branch updates` — scope must be lowercase.
- `feat(protocol): Add branch updates` — summary must be lowercase.
- `feat(protocol): updates` — vague summary.
- `feat(protocol): add branch updates.` — trailing period.
- `feat(protocol): ` — empty summary.

## Validation and enforcement

Run the deterministic validator locally:

```bash
python3 scripts/check_issue_title.py --title 'feat(protocol): add stable request identifiers'
```

The `Issue title policy` workflow checks newly opened and edited Issues. GitHub Actions runs after the Issue event; it reports a failing check but cannot prevent the Issue from being created. Fix the title and edit the Issue to rerun validation. The reserved Gateway transport prefixes are accepted so request processing remains compatible.

## Migration boundary

The policy applies prospectively. Historical Issues are not mass-renamed, and existing request Issues, request IDs, body envelopes, workflow triggers, and protocol schemas are not rewritten. A title change must never be used to alter request payload semantics.

## Source of truth

This document is canonical. Update the validator, tests, workflow, and contributor/operator/agent guidance together in one PR. Do not maintain independent type lists or undocumented exceptions.
