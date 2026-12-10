# GitHub Agent Gateway

**Extend what AI agents can do with GitHub—without giving them unrestricted access.**

GitHub Agent Gateway is a self-hosted, GitHub-native execution layer for AI-powered repository operators and tool builders. It fills the gaps left by direct GitHub integrations and provides a separate GitHub App identity, tightly scoped permissions, and an auditable request lifecycle.

Imagine an AI assistant is connected to your project through the official GitHub Connector. You use it for everyday repository work, and that limited access is enough—until you ask it to publish a Release or clean up labels, and the Connector does not expose that operation (or you do not want to grant the Connector broader permissions). Instead of handing the assistant a personal access token, you ask it to use GitHub Agent Gateway: the assistant writes a structured Issue in your own Gateway fork, and the Gateway uses your GitHub App to perform the registered operation on the target repository. The result is posted back to that same Issue.

**Keep using the direct GitHub integration for everything it already supports. Route only the missing operations—or operations that need a separate execution identity—through your Gateway fork.**

## The idea: two paths, one GitHub workflow

A connected GitHub integration is the right default for everyday repository work. Gateway does not replace it, intercept it, or require every operation to pass through another service.

When the connected integration supports an operation and its identity is appropriate, the AI assistant should use it directly. When an operation is unavailable through that integration—or should run under the operator's own GitHub App identity—the assistant submits a structured request to the operator's Gateway fork.

```mermaid
flowchart TB
    AI["AI assistant / agent / developer tool"]
    DIRECT["Direct GitHub integration"]
    TARGET["Target GitHub repository"]
    INBOX["Operator's Gateway fork<br/>GitHub Issue Inbox"]
    ACTIONS["Gateway GitHub Actions<br/>Validate · Preview · Apply"]
    APP["Operator-owned GitHub App<br/>Short-lived, target-scoped token"]
    RESULT["Request Issue<br/>Preview · Result · Workflow correlation"]

    AI -->|"Supported everyday operation"| DIRECT
    DIRECT --> TARGET
    AI -->|"Missing capability or separate App identity"| INBOX
    INBOX --> ACTIONS
    ACTIONS -->|"Validate actor, target, operation and policy"| APP
    APP -->|"Execute registered operation"| TARGET
    TARGET -->|"Outcome"| ACTIONS
    ACTIONS --> RESULT
    RESULT -->|"Read through authenticated GitHub access"| AI
```

This is a complementary model, not an either/or choice: use the direct integration where it is sufficient and Gateway only where it adds concrete value.

## The problem Gateway solves

AI agents can already do useful work through GitHub integrations. But the operations exposed by an integration are not necessarily the full set of operations available through GitHub's APIs.

A workflow may eventually need to publish a Release, manage repository labels or tags, inspect or modify rulesets, dispatch a workflow, manage deployment records, or perform another operation the connected integration does not expose.

Building and maintaining a separate integration for every missing operation creates duplicated engineering and credential-management work. Giving an agent a broad token or unrestricted API access is not a safe shortcut.

Gateway provides a third option: a reusable, operator-controlled execution boundary. The assistant asks for a specific registered operation; Gateway validates the request and executes it through the operator's GitHub App, with only the permissions granted for the exact target repository.

## How it works

The operator forks this repository, configures their own GitHub App, authorizes trusted request actors, and installs the App on the repositories they choose to manage. The Gateway fork becomes the operator's Issue Inbox and execution control plane.

1. **Choose the right route.** The agent uses the direct GitHub integration if it supports the requested operation and identity. Otherwise, it checks whether the required Gateway capability is registered.
2. **Verify the destination before submission.** The agent identifies the operator's configured Gateway fork, checks Gateway and target repository visibility, and confirms that the target is in the App installation. A public Gateway may receive requests only for targets positively verified as public.
3. **Submit a structured Issue.** The agent creates one Issue in the operator's Gateway fork using the versioned `gateway-request:v1` envelope. The Issue author is authenticated from GitHub event context and must be trusted by that Gateway instance.
4. **Validate, then execute.** Before any credential is issued, Gateway validates the actor, target, operation, parameters, installation, permissions, and request/replay state. Duplicate or replayed requests are rejected at this stage. Only an accepted request proceeds to mint a short-lived installation token scoped to the exact target repository and the minimum permissions required by that operation.
5. **Publish and verify the outcome.** Gateway records a preview and a correlated result on the request Issue. The agent checks the terminal result and verifies the target state—or the correlated target workflow run—before reporting success.

The Issue is the request record, not a credential container. Never put tokens, private keys, passwords, authorization headers, or secret workflow inputs in an Issue or comment.

## What you can do

Gateway exposes an explicit capability catalog rather than an unrestricted GitHub API tunnel. The current catalog includes these capability areas:

| Capability area | Examples |
|---|---|
| **Actions and workflows** | Dispatch workflows; inspect and cancel workflow runs; correlate dispatches with target runs |
| **Repository metadata** | Read and update repository description, Topics, and template status |
| **Labels and milestones** | List, create, update, and delete repository label definitions and Issue milestones |
| **Tags and Releases** | Manage Git tags and Releases; upload supported release assets from verified workflow artifacts |
| **Deployments and Environments** | Inspect deployment records and statuses; create, retire, and clean up eligible deployment records; inspect or guarded-delete unused Environments |
| **Governance** | Inspect repository rulesets and perform constrained repository-level ruleset mutations |
| **Pull requests and checks** | Read check-run diagnostics and annotations; create supported inline review comments; update an eligible PR branch from its base |
| **Bounded API access** | Execute registered REST method/path combinations and constrained, repository-bound GraphQL operations |
| **Bootstrap adoption** | Build a pinned, digest-checked adoption plan and apply it through a target-scoped App token; live acceptance is still pending |

The exact operation names, permission requirements, limitations, and evidence status are maintained in the [capability catalog](docs/product/capabilities.md) and its [machine-readable contract](docs/reference/gateway/github-app-capabilities.json). The catalog is authoritative: a feature being listed does not mean every fork has enabled or accepted it. New operations extend this shared catalog through a reviewed implementation, an explicit input and permission contract, and corresponding automated tests; they do not require a separate bespoke integration for each operation.

## Why this architecture matters

| Design choice | Benefit |
|---|---|
| **GitHub-native transport and execution** | Requests are GitHub Issues; execution runs in GitHub Actions; results remain in GitHub. |
| **No separate execution server or local runtime** | Operators do not need to deploy or maintain a standalone Gateway server, MCP server, or always-on runner for the default Issue Inbox path. The agent does not need a personal access token stored on its laptop or a local execution environment to perform Gateway operations. |
| **Independent App identity** | Operations run as the operator's GitHub App, not as the assistant's connected user identity. |
| **Short-lived, repository-scoped tokens** | Each execution receives a token limited to one target repository and the operation's required permissions, within the App installation's approved grant. |
| **Explicit capability registry** | Only registered operations and constrained parameter shapes are accepted; Gateway is not an open HTTP, GraphQL, or shell proxy. |
| **Fail-closed validation** | Actor, target, operation, payload, installation, permissions, and replay state are checked before execution. |
| **Auditable lifecycle** | The request, preview, result, and workflow correlation can be followed in GitHub. |
| **Reusable across clients** | Multiple AI agents and developer tools can use the same operator-managed Gateway and capability catalog. |

Gateway does not bypass target repository permissions, branch protection, rulesets, environment approvals, or other target-owned policy. It is not a replacement for GitHub Actions CI, a general-purpose project-policy engine, or a native ChatGPT tool/MCP endpoint.

## Who it is for

**AI-powered Repository Operators & Tool Builders**

- **Repository operators** who use AI to maintain repositories they own or are authorized to administer, and want a controlled way to reach operations beyond their direct integration.
- **Open-source maintainers** who want to separate an assistant's ordinary collaboration access from privileged operations performed through their own GitHub App.
- **AI tool builders** who need a reusable GitHub execution boundary shared by multiple agents or products, rather than a bespoke integration for every API operation.

Gateway is Personal-first, Organization-optional, and ownership-independent:

- A Personal GitHub account and Personal-owned target repositories are sufficient for the essential repository-scoped capabilities.
- Organization-specific behavior is enabled only for resources owned by the relevant Organization. Organization Projects v2 is an optional capability, not a requirement for using Gateway.
- The Gateway repository owner does not have to own the target repositories. The App must be installed and authorized on each exact target.

See [Architecture and trust boundaries](docs/product/architecture.md#ownership-principles) for the ownership model.

## When to use Gateway—and when not to

- **Use the direct GitHub integration** when it supports the requested operation and its connected identity is appropriate.
- **Use Gateway** when the integration does not expose the operation, or when the operation should run under the operator's separate GitHub App identity and permission boundary.
- **Use another integration or execution system** when you need a direct tool transport, arbitrary custom APIs, shell execution, or capabilities Gateway intentionally does not expose.

Gateway's current request transport is a GitHub Issue Inbox backed by GitHub Actions. It is not automatically added to ChatGPT by installing the repository, and it is not itself a native MCP server. A client needs authenticated access to create and read Issues in the operator's Gateway fork, or it can use the documented CLI adapter. See [ChatGPT integration notes](docs/integrations/chatgpt/README.md) and the [AI agent guide](docs/agent/agent-guide.md).

## Security and trust boundaries

- **Operator-owned credentials:** the Gateway fork stores the operator's App ID as an Actions variable and private key as an Actions secret. Target repositories do not receive Gateway credentials.
- **Trusted request actors:** the Issue author is derived from authenticated GitHub event context and checked against the fork-local trusted actor allowlist.
- **Exact target installation:** the App must be installed on the requested target repository; installation scope is not inferred from Gateway ownership.
- **Least privilege:** each installation token is short-lived, restricted to the exact target repository, and requests only the permissions needed by the selected operation. The App's approved installation grant remains the upper bound.
- **Registered operations only:** the catalog constrains operation names, routes, and payloads. There is no arbitrary API or shell execution.
- **Replay and duplicate protection:** request identity and replay state are checked before token minting; duplicate or replayed requests are rejected without issuing an installation token.
- **Target policy remains authoritative:** Gateway does not elevate the requester's repository role or override repository protections.

**Privacy is enforced before the Issue is created.** A public Gateway may receive requests only for targets verified as public. Private, internal, inaccessible, or unknown targets must use an appropriately private Gateway or a supported direct integration. Automated screening after Issue creation is defense-in-depth; it cannot undo the initial public disclosure.

Read [Architecture](docs/product/architecture.md) and [Fork and operator setup](docs/operator/fork-setup.md) before enabling write capabilities.

## Cost and operational requirements

The default Gateway Issue Inbox path requires no separately hosted service, paid Gateway subscription, or always-on personal machine. It uses GitHub Actions and GitHub App installations in accounts controlled by the operator.

GitHub Actions usage remains subject to GitHub's plan, included quotas, and applicable billing. Gateway does not make Actions usage universally free or remove GitHub platform limits.

## Get started

Choose the path that matches your role:

- **Evaluate the product:** read this README, then [Capabilities](docs/product/capabilities.md) and [Architecture](docs/product/architecture.md).
- **Run your own Gateway:** [Fork and operator setup](docs/operator/fork-setup.md) covers App creation, permissions, installation, credentials, and the first safe request.
- **Submit a request:** follow the [User guide](docs/operator/user-guide.md).
- **Integrate an AI agent or client:** read the [AI agent guide](docs/agent/agent-guide.md) and [Gateway Protocol v1](docs/agent/protocol/gateway-protocol-v1.md).
- **Understand ChatGPT routing:** see [ChatGPT integration notes](docs/integrations/chatgpt/README.md).
- **Install or upgrade a consumer repository:** use the canonical [Gateway lifecycle skill](skills/github-agent-gateway/SKILL.md). The complete read-only task-v1 installation bundle is maintained under [templates](templates/README.md).
- **Contribute:** start with [AGENTS.md](AGENTS.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

The [documentation map](docs/README.md) lists the product, operator, agent, and reference documentation.

## Capability status and evidence

Capability status is deliberately evidence-based. The catalog distinguishes live-verified operations from bounded or limited live verification, code implemented but pending acceptance, and capabilities that are not production-enabled.

Evidence collected against the upstream maintainer's App or a particular consumer does not automatically qualify a new fork. Each operator must verify their own App, installation, trusted actor policy, Actions configuration, and target access by completing the [first safe request](docs/operator/fork-setup.md#7-run-a-first-safe-request).

In particular, GH-018 Organization Projects v2 requires an Organization installation with the appropriate Organization Projects permission and still has live acceptance pending. GH-021 Bootstrap repository adoption has code and a defined contract, but live App-backed Preview/Apply acceptance remains pending. Consult the [capability catalog](docs/product/capabilities.md) for the current status rather than assuming availability.

## Maintainer-only Personal Projects workflow

The separate personal-account Projects v2 provisioner is a maintainer-only exception. It is not GH-018, is not part of the general forkable Issue Inbox capability, and must not be copied into a normal Gateway fork. See the [maintainer-only Personal Projects guide](docs/maintainers/projects-v2.md) for that separate upstream workflow.

## Development

Python 3.12+; the core and tests use the Python standard library. Catalog changes should include tests for request validation, permission requirements, execution behavior, and relevant failure or replay cases.

```bash
python3 -m unittest discover -s tests -v
```

All contributions enter through a pull request. See [Contributing](CONTRIBUTING.md) and [Agent guidance](AGENTS.md).
