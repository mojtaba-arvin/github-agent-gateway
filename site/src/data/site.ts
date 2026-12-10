export const REPO_URL = 'https://github.com/mojtaba-arvin/github-agent-gateway'
const blob = (path: string) => `${REPO_URL}/blob/main/${path}`

export const site = {
  name: 'GitHub Agent Gateway',
  description:
    'Extend what AI agents can do with GitHub—without giving them unrestricted access. A self-hosted, GitHub-native execution layer built on Issues, Actions, and your own GitHub App.',
}

export const links = {
  repo: REPO_URL,
  fork: `${REPO_URL}/fork`,
  forkSetup: blob('docs/operator/fork-setup.md'),
  userGuide: blob('docs/operator/user-guide.md'),
  agentGuide: blob('docs/agent/agent-guide.md'),
  protocol: blob('docs/agent/protocol/gateway-protocol-v1.md'),
  capabilities: blob('docs/product/capabilities.md'),
  architecture: blob('docs/product/architecture.md'),
  chatgpt: blob('docs/integrations/chatgpt/README.md'),
  contributing: blob('CONTRIBUTING.md'),
  license: blob('LICENSE'),
}

export const stats = [
  { value: '0', label: 'personal access tokens on the agent’s machine' },
  { value: '1', label: 'target repository per short-lived token' },
  { value: '0', label: 'servers, MCP endpoints, or runners to host' },
  { value: '100%', label: 'of requests, runs, and results kept in GitHub' },
]

export const steps = [
  {
    title: 'Route the request',
    body: 'Use the direct integration when it supports the operation. Otherwise, confirm the operation exists in the Gateway capability catalog.',
  },
  {
    title: 'Check the destination',
    body: 'Verify the Gateway fork, target visibility, and App installation first. A public Gateway only accepts verified-public targets.',
  },
  {
    title: 'File one request Issue',
    body: 'Submit a versioned gateway-request:v1 envelope. The author is derived from the GitHub event and checked against your allowlist.',
  },
  {
    title: 'Validate before credentials',
    body: 'Actor, target, operation, parameters, permissions, and replay state are checked before a token is ever minted.',
  },
  {
    title: 'Verify the result',
    body: 'Preview and result are posted to the same Issue. The agent confirms the target state before reporting success.',
  },
]

export type Capability = { title: string; body: string; pending?: boolean }

export const capabilities: Capability[] = [
  {
    title: 'Actions and workflows',
    body: 'Dispatch workflows, inspect and cancel runs, and correlate dispatches with target runs.',
  },
  {
    title: 'Repository metadata',
    body: 'Read and update the description, Topics, and template status.',
  },
  {
    title: 'Labels and milestones',
    body: 'List, create, update, and delete label definitions and Issue milestones.',
  },
  {
    title: 'Tags and Releases',
    body: 'Manage Git tags and Releases, and upload release assets from verified workflow artifacts.',
  },
  {
    title: 'Deployments and Environments',
    body: 'Inspect deployments and statuses, retire stale records, and guarded-delete unused Environments.',
  },
  {
    title: 'Governance',
    body: 'Inspect repository rulesets and perform constrained, repository-level ruleset changes.',
  },
  {
    title: 'Pull requests and checks',
    body: 'Read check-run annotations, add inline review comments, and update an eligible PR branch.',
  },
  {
    title: 'Bounded API access',
    body: 'Registered REST method/path pairs and repository-bound GraphQL with static query limits.',
  },
  {
    title: 'Bootstrap adoption',
    body: 'A pinned, digest-checked adoption plan applied through a target-scoped App token.',
    pending: true,
  },
]

export const principles = [
  {
    title: 'GitHub-native',
    body: 'Requests are Issues, execution is Actions, and results stay in GitHub.',
  },
  {
    title: 'Independent App identity',
    body: 'Operations run as your GitHub App, not as the assistant’s connected user.',
  },
  {
    title: 'Short-lived, scoped tokens',
    body: 'Each run gets a token for one repository and only the permissions it needs.',
  },
  {
    title: 'Explicit capability registry',
    body: 'Only registered operations and parameter shapes. No open HTTP, GraphQL, or shell proxy.',
  },
  {
    title: 'Fail-closed validation',
    body: 'Anything unverified stops the request before a credential exists.',
  },
  {
    title: 'Replay protection',
    body: 'Duplicate or replayed request IDs are rejected without issuing a token.',
  },
  {
    title: 'Auditable lifecycle',
    body: 'Request, preview, result, and workflow correlation are all linkable in GitHub.',
  },
  {
    title: 'Target policy wins',
    body: 'Branch protection, rulesets, and environment approvals are never bypassed.',
  },
]

export const audiences = [
  {
    title: 'Repository operators',
    body: 'Use AI to maintain repositories you own or administer, with a controlled path to operations beyond your direct integration.',
  },
  {
    title: 'Open-source maintainers',
    body: 'Keep an assistant’s everyday collaboration access separate from privileged operations performed by your own App.',
  },
  {
    title: 'AI tool builders',
    body: 'Share one reusable GitHub execution boundary across agents and products instead of building a bespoke integration per API.',
  },
]

export const setup = [
  {
    title: 'Fork the repository',
    body: 'Your fork becomes the Issue Inbox and the execution control plane.',
  },
  {
    title: 'Create your GitHub App',
    body: 'Set GATEWAY_APP_ID as an Actions variable and GATEWAY_APP_PRIVATE_KEY as a secret, only in the fork.',
  },
  {
    title: 'Authorize trusted actors',
    body: 'Add the accounts allowed to file requests to the fork-local allowlist.',
  },
  {
    title: 'Install on exact targets',
    body: 'Install the App on each repository Gateway should manage. Nothing is inferred from ownership.',
  },
  {
    title: 'Run a first safe request',
    body: 'Prove your own App, installation, and policy end-to-end with a read-only operation.',
  },
]

export const requestExample = `gateway-request:v1
{
  "schema_version": 1,
  "request_id": "gateway-20261208-label-0001",
  "operation": "rest.labels.create",
  "target": {
    "repository": "YOUR_OWNER/YOUR_TARGET_REPOSITORY"
  },
  "params": {
    "name": "agent-triage",
    "color": "1d76db",
    "description": "Issues triaged by an authorized agent"
  }
}`
