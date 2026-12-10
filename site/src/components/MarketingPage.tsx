import type { ReactNode } from 'react'
import {
  ArrowRightIcon,
  BookIcon,
  CheckIcon,
  CodeIcon,
  GitPullRequestIcon,
  HistoryIcon,
  IdBadgeIcon,
  IssueOpenedIcon,
  KeyIcon,
  LawIcon,
  MarkGithubIcon,
  MilestoneIcon,
  OrganizationIcon,
  PersonIcon,
  RepoForkedIcon,
  RepoIcon,
  RocketIcon,
  ShieldCheckIcon,
  ShieldLockIcon,
  StackIcon,
  SyncIcon,
  TagIcon,
  ToolsIcon,
  WorkflowIcon,
  XIcon,
  ChecklistIcon,
  SparkleFillIcon,
  ServerIcon,
  type Icon,
} from '@primer/octicons-react'
import { DiagramShowcase } from './DiagramShowcase'
import { Logo } from './Logo'
import {
  audiences,
  capabilities,
  links,
  principles,
  requestExample,
  setup,
  stats,
  steps,
} from '../data/site'

const capabilityIcons: Icon[] = [
  WorkflowIcon,
  RepoIcon,
  MilestoneIcon,
  TagIcon,
  RocketIcon,
  LawIcon,
  GitPullRequestIcon,
  CodeIcon,
  StackIcon,
]
const principleIcons: Icon[] = [
  MarkGithubIcon,
  IdBadgeIcon,
  KeyIcon,
  ChecklistIcon,
  ShieldLockIcon,
  SyncIcon,
  HistoryIcon,
  ShieldCheckIcon,
]
const audienceIcons: Icon[] = [ToolsIcon, PersonIcon, SparkleFillIcon]

function SectionIntro({
  icon: I,
  color,
  eyebrow,
  title,
  children,
}: {
  icon: Icon
  color: string
  eyebrow: string
  title: ReactNode
  children?: ReactNode
}) {
  return (
    <div className="max-w-3xl">
      <p className="eyebrow">
        <span
          className="glow-icon h-8! w-8!"
          style={{ color, boxShadow: `0 0 24px -4px ${color}` }}
        >
          <I size={16} />
        </span>
        {eyebrow}
      </p>
      <h2 className="display mt-5 text-4xl sm:text-5xl lg:text-6xl">{title}</h2>
      {children && (
        <p className="lead mt-6 text-lg text-muted sm:text-xl">{children}</p>
      )}
    </div>
  )
}

export function MarketingPage() {
  return (
    <div className="relative overflow-x-clip">
      <SiteHeader />
      <main id="top">
        <Hero />
        <Stats />
        <WhySection />
        <HowSection />
        <CapabilitiesSection />
        <SecuritySection />
        <AudienceSection />
        <GetStartedSection />
        <FinalCta />
      </main>
      <SiteFooter />
    </div>
  )
}

function SiteHeader() {
  return (
    <header className="sticky top-0 z-50 border-b border-white/[0.06] bg-canvas/75 backdrop-blur-xl">
      <div className="mx-auto flex h-16 max-w-7xl items-center gap-6 px-5 sm:px-8">
        <a
          href="#top"
          className="flex items-center gap-2.5 font-semibold tracking-tight"
        >
          <Logo size={28} />
          <span className="text-[15px]">Agent Gateway</span>
        </a>
        <nav
          aria-label="Primary"
          className="hidden flex-1 items-center gap-6 text-sm font-medium text-muted md:flex"
        >
          <a href="#how" className="hover:text-white">
            How it works
          </a>
          <a href="#capabilities" className="hover:text-white">
            Capabilities
          </a>
          <a href="#security" className="hover:text-white">
            Security
          </a>
          <a href="#start" className="hover:text-white">
            Get started
          </a>
        </nav>
        <div className="ml-auto flex items-center gap-2">
          <a href={links.repo} className="btn-ghost hidden sm:inline-flex">
            <MarkGithubIcon size={16} /> Repository
          </a>
          <a href={links.fork} className="btn-primary btn-sm">
            <RepoForkedIcon size={16} /> Fork
          </a>
        </div>
      </div>
    </header>
  )
}

function Hero() {
  return (
    <section className="relative px-5 pb-20 pt-16 sm:px-8 sm:pt-24">
      <div aria-hidden className="pointer-events-none absolute inset-0 -z-10">
        <div className="absolute left-1/2 top-[-12rem] h-[42rem] w-[70rem] -translate-x-1/2 rounded-full bg-[radial-gradient(closest-side,rgba(163,113,247,0.35),rgba(88,166,255,0.12)_55%,transparent)]" />
        <div className="absolute right-[-10rem] top-[18rem] h-[30rem] w-[30rem] rounded-full bg-[radial-gradient(closest-side,rgba(63,185,80,0.16),transparent)]" />
        <div className="absolute inset-0 bg-[linear-gradient(to_right,rgba(240,246,252,0.04)_1px,transparent_1px),linear-gradient(to_bottom,rgba(240,246,252,0.04)_1px,transparent_1px)] bg-[size:64px_64px] [mask-image:radial-gradient(ellipse_at_top,black_30%,transparent_70%)]" />
      </div>

      <div className="mx-auto max-w-7xl">
        <div className="mx-auto max-w-4xl text-center">
          <a
            href={links.repo}
            className="inline-flex items-center gap-2 rounded-full border border-white/15 bg-white/[0.04] px-3.5 py-1.5 text-sm font-medium text-[#c9d1d9] transition-colors hover:border-white/30 hover:text-white"
          >
            <span className="rounded-full bg-gh-green/15 px-2 py-0.5 text-xs font-semibold text-gh-green">
              Open source
            </span>
            MIT licensed · runs on GitHub Actions
            <ArrowRightIcon size={14} />
          </a>
          <h1 className="display mt-8 text-5xl sm:text-7xl lg:text-[5.5rem]">
            Extend what AI agents{' '}
            <span className="text-gradient">can do with GitHub.</span>
          </h1>
          <p className="lead mx-auto mt-7 max-w-2xl text-lg text-muted sm:text-xl">
            Without giving them unrestricted access. Agents file a structured
            Issue, GitHub Actions validates it, and your own GitHub App runs the
            registered operation with a short-lived token scoped to one
            repository.
          </p>
          <div className="mt-10 flex flex-col items-center justify-center gap-3 sm:flex-row">
            <a href={links.fork} className="btn-primary w-full sm:w-auto">
              <RepoForkedIcon size={16} /> Fork the Gateway
            </a>
            <a href="#diagram" className="btn-secondary w-full sm:w-auto">
              See how it flows <ArrowRightIcon size={16} />
            </a>
          </div>
          <p className="mt-6 text-sm text-muted">
            Self-hosted · No personal access token · Python standard library
            only
          </p>
        </div>

        <div id="diagram" className="mx-auto mt-20 max-w-6xl scroll-mt-24">
          <DiagramShowcase />
        </div>
      </div>
    </section>
  )
}

function Stats() {
  return (
    <section
      aria-label="At a glance"
      className="border-y border-white/[0.06] bg-inset/60 px-5 py-14 sm:px-8"
    >
      <dl className="mx-auto grid max-w-7xl grid-cols-2 gap-x-8 gap-y-10 lg:grid-cols-4">
        {stats.map((s) => (
          <div key={s.label}>
            <dt className="sr-only">{s.label}</dt>
            <dd className="display text-5xl sm:text-6xl">{s.value}</dd>
            <dd className="mt-3 max-w-[16rem] text-sm text-muted sm:text-base">
              {s.label}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  )
}

const withoutGateway = [
  'The connector can’t publish a Release, manage labels, or inspect rulesets',
  'The shortcut is a broad token living on someone’s laptop',
  'Every missing API becomes another bespoke integration',
  'Privileged changes blur into the assistant’s everyday identity',
]
const withGateway = [
  'Registered operations from one explicit, reviewed catalog',
  'Your App acts with a short-lived token for exactly one repo',
  'One reusable execution boundary for every agent and tool',
  'Request, preview, and result recorded on a single Issue',
]

function WhySection() {
  return (
    <section className="px-5 py-28 sm:px-8">
      <div className="mx-auto grid max-w-7xl items-center gap-14 lg:grid-cols-2">
        <SectionIntro
          icon={SparkleFillIcon}
          color="#a371f7"
          eyebrow="Why Gateway"
          title={
            <>
              Fill the gaps.{' '}
              <span className="text-muted">Keep the guardrails.</span>
            </>
          }
        >
          Direct GitHub integrations expose a subset of what GitHub’s APIs can
          do. Keep using them for everything they already support, and route
          only the missing operations, or the ones that need a separate
          identity, through your Gateway fork.
        </SectionIntro>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="card p-6">
            <p className="text-sm font-semibold text-[#ffa198]">
              Without Gateway
            </p>
            <ul className="mt-5 space-y-4">
              {withoutGateway.map((t) => (
                <li key={t} className="flex gap-3 text-[15px] text-muted">
                  <XIcon size={16} className="mt-0.5 shrink-0 text-[#f85149]" />
                  {t}
                </li>
              ))}
            </ul>
          </div>
          <div className="card relative overflow-hidden border-gh-green/30 p-6">
            <div
              aria-hidden
              className="absolute -right-16 -top-16 h-48 w-48 rounded-full bg-gh-green/15 blur-3xl"
            />
            <p className="relative text-sm font-semibold text-gh-green">
              With Gateway
            </p>
            <ul className="relative mt-5 space-y-4">
              {withGateway.map((t) => (
                <li key={t} className="flex gap-3 text-[15px] text-[#e6edf3]">
                  <CheckIcon
                    size={16}
                    className="mt-0.5 shrink-0 text-gh-green"
                  />
                  {t}
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>
    </section>
  )
}

function HowSection() {
  return (
    <section id="how" className="relative px-5 py-28 sm:px-8">
      <div
        aria-hidden
        className="pointer-events-none absolute left-0 top-1/3 -z-10 h-[32rem] w-[32rem] rounded-full bg-[radial-gradient(closest-side,rgba(88,166,255,0.14),transparent)]"
      />
      <div className="mx-auto max-w-7xl">
        <SectionIntro
          icon={WorkflowIcon}
          color="#58a6ff"
          eyebrow="How it works"
          title="One Issue in. One verified result out."
        >
          Your fork becomes the Issue Inbox and the execution control plane.
          Every request follows the same five steps, and nothing is executed
          until everything checks out.
        </SectionIntro>

        <div className="mt-16 grid gap-12 lg:grid-cols-[1fr_1.15fr]">
          <ol className="relative space-y-8 border-l border-white/10 pl-8">
            {steps.map((s, i) => (
              <li key={s.title} className="relative">
                <span className="absolute -left-[2.85rem] top-0 flex h-7 w-7 items-center justify-center rounded-full border border-white/15 bg-canvas font-mono text-xs font-semibold text-white">
                  {i + 1}
                </span>
                <h3 className="text-lg font-semibold">{s.title}</h3>
                <p className="mt-1.5 text-muted">{s.body}</p>
              </li>
            ))}
          </ol>

          <div className="space-y-4">
            <div className="card overflow-hidden">
              <div className="flex items-center gap-3 border-b border-white/10 px-5 py-4">
                <IssueOpenedIcon size={18} className="text-gh-green" />
                <p className="truncate font-mono text-sm text-[#e6edf3]">
                  [Gateway Request] rest.labels.create —
                  YOUR_OWNER/YOUR_TARGET_REPOSITORY
                </p>
              </div>
              <pre className="overflow-x-auto bg-inset/70 p-5 text-[13px] leading-relaxed text-[#c9d1d9]">
                <code>{highlightJson(requestExample)}</code>
              </pre>
            </div>
            <div className="card flex items-start gap-4 p-5">
              <span
                className="glow-icon shrink-0 text-gh-green"
                style={{ boxShadow: '0 0 24px -6px #3fb950' }}
              >
                <CheckIcon size={18} />
              </span>
              <div className="min-w-0">
                <p className="font-semibold">
                  Preview and result posted to the same Issue
                </p>
                <p className="mt-1 text-sm text-muted">
                  A{' '}
                  <code className="rounded bg-white/5 px-1.5 py-0.5 text-[12px] text-[#e6edf3]">
                    gateway-result:v1
                  </code>{' '}
                  comment reports the status and the App that acted. Terminal
                  results close the Issue automatically. Never put tokens or
                  secrets in a request.
                </p>
              </div>
            </div>
            <p className="text-sm text-muted">
              Example from the{' '}
              <a
                href={links.userGuide}
                className="text-gh-blue hover:underline"
              >
                User guide
              </a>
              . The full contract is{' '}
              <a href={links.protocol} className="text-gh-blue hover:underline">
                Gateway Protocol v1
              </a>
              .
            </p>
          </div>
        </div>
      </div>
    </section>
  )
}

/** Minimal JSON tinting for the request example. */
function highlightJson(src: string) {
  return src.split('\n').map((line, i) => {
    const parts: ReactNode[] = []
    const re = /("(?:[^"\\]|\\.)*")(\s*:)?|(\b\d+\b)/g
    let last = 0
    let m: RegExpExecArray | null
    while ((m = re.exec(line))) {
      if (m.index > last) parts.push(line.slice(last, m.index))
      if (m[1] && m[2])
        parts.push(
          <span key={m.index} className="text-[#79c0ff]">
            {m[1]}
          </span>,
          m[2],
        )
      else if (m[1])
        parts.push(
          <span key={m.index} className="text-[#a5d6ff]">
            {m[1]}
          </span>,
        )
      else
        parts.push(
          <span key={m.index} className="text-[#ffa657]">
            {m[3]}
          </span>,
        )
      last = m.index + m[0].length
    }
    parts.push(line.slice(last))
    return (
      <span key={i} className={i === 0 ? 'text-gh-purple' : undefined}>
        {parts}
        {'\n'}
      </span>
    )
  })
}

function CapabilitiesSection() {
  return (
    <section
      id="capabilities"
      className="border-t border-white/[0.06] px-5 py-28 sm:px-8"
    >
      <div className="mx-auto max-w-7xl">
        <SectionIntro
          icon={StackIcon}
          color="#3fb950"
          eyebrow="Capabilities"
          title="An explicit catalog, not an open tunnel."
        >
          Gateway accepts only registered operations with constrained
          parameters. New operations join the shared catalog through review, an
          input and permission contract, and tests, not a new integration.
        </SectionIntro>
        <div className="mt-14 grid gap-px overflow-hidden rounded-2xl border border-white/10 bg-white/10 sm:grid-cols-2 lg:grid-cols-3">
          {capabilities.map((c, i) => {
            const I = capabilityIcons[i]
            return (
              <div
                key={c.title}
                className="group bg-canvas p-7 transition-colors hover:bg-panel"
              >
                <div className="flex items-center justify-between">
                  <I
                    size={22}
                    className="text-muted transition-colors group-hover:text-gh-green"
                  />
                  {c.pending && (
                    <span className="rounded-full border border-gh-amber/40 px-2 py-0.5 text-xs font-semibold text-gh-amber">
                      Acceptance pending
                    </span>
                  )}
                </div>
                <h3 className="mt-5 text-lg font-semibold">{c.title}</h3>
                <p className="mt-2 text-[15px] text-muted">{c.body}</p>
              </div>
            )
          })}
        </div>
        <p className="mt-6 text-sm text-muted">
          Capability status is evidence-based and every fork verifies its own
          setup. See the{' '}
          <a href={links.capabilities} className="text-gh-blue hover:underline">
            capability catalog
          </a>{' '}
          for exact operation names, permissions, and live-verification status.
        </p>
      </div>
    </section>
  )
}

function SecuritySection() {
  return (
    <section id="security" className="relative px-5 py-28 sm:px-8">
      <div
        aria-hidden
        className="pointer-events-none absolute right-0 top-20 -z-10 h-[36rem] w-[36rem] rounded-full bg-[radial-gradient(closest-side,rgba(163,113,247,0.16),transparent)]"
      />
      <div className="mx-auto max-w-7xl">
        <SectionIntro
          icon={ShieldCheckIcon}
          color="#e3b341"
          eyebrow="Security and trust"
          title={
            <>
              Least privilege, <span className="text-gradient">by design.</span>
            </>
          }
        >
          Credentials stay with the operator. Every check runs before a token
          exists, and the target repository’s own policy always has the final
          say.
        </SectionIntro>
        <div className="mt-14 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {principles.map((p, i) => {
            const I = principleIcons[i]
            return (
              <div key={p.title} className="card p-6">
                <I size={20} className="text-gh-amber" />
                <h3 className="mt-4 font-semibold">{p.title}</h3>
                <p className="mt-2 text-sm text-muted">{p.body}</p>
              </div>
            )
          })}
        </div>
        <div className="mt-6 grid gap-4 lg:grid-cols-2">
          <div className="card border-gh-blue/25 p-6">
            <p className="font-semibold">
              Privacy is enforced before the Issue is created
            </p>
            <p className="mt-2 text-sm text-muted">
              A public Gateway only receives requests for targets verified as
              public. Private, internal, or unknown targets need a private
              Gateway or a supported direct integration.
            </p>
          </div>
          <div className="card p-6">
            <p className="font-semibold">Clear about what it isn’t</p>
            <p className="mt-2 text-sm text-muted">
              Gateway doesn’t bypass branch protection, rulesets, or environment
              approvals. It isn’t a CI replacement, a general-purpose policy
              engine, or an MCP server.
            </p>
          </div>
        </div>
      </div>
    </section>
  )
}

function AudienceSection() {
  return (
    <section className="border-t border-white/[0.06] px-5 py-28 sm:px-8">
      <div className="mx-auto max-w-7xl">
        <SectionIntro
          icon={PersonIcon}
          color="#db61a2"
          eyebrow="Who it’s for"
          title="Built for the people who own the repo."
        />
        <div className="mt-14 grid gap-4 lg:grid-cols-3">
          {audiences.map((a, i) => {
            const I = audienceIcons[i]
            return (
              <div key={a.title} className="card p-7">
                <span className="glow-icon text-white">
                  <I size={18} />
                </span>
                <h3 className="mt-6 text-xl font-semibold">{a.title}</h3>
                <p className="mt-2 text-muted">{a.body}</p>
              </div>
            )
          })}
        </div>
        <div className="mt-8 flex flex-wrap items-center gap-3 text-sm text-muted">
          <span className="inline-flex items-center gap-2 rounded-full border border-white/10 px-3 py-1.5">
            <PersonIcon size={14} /> Personal-first
          </span>
          <span className="inline-flex items-center gap-2 rounded-full border border-white/10 px-3 py-1.5">
            <OrganizationIcon size={14} /> Organization-optional
          </span>
          <span className="inline-flex items-center gap-2 rounded-full border border-white/10 px-3 py-1.5">
            <RepoIcon size={14} /> You don’t need to own the targets
          </span>
        </div>
      </div>
    </section>
  )
}

function GetStartedSection() {
  return (
    <section id="start" className="px-5 py-28 sm:px-8">
      <div className="mx-auto grid max-w-7xl gap-14 lg:grid-cols-2">
        <div>
          <SectionIntro
            icon={RocketIcon}
            color="#3fb950"
            eyebrow="Get started"
            title="From fork to first safe request."
          >
            No hosted service, no subscription, no always-on machine. Gateway
            runs on GitHub Actions with your App installation. Actions quotas
            and billing still apply.
          </SectionIntro>
          <div className="mt-8 flex flex-wrap gap-3">
            <a href={links.forkSetup} className="btn-primary">
              <BookIcon size={16} /> Fork and operator setup
            </a>
            <a href={links.agentGuide} className="btn-secondary">
              Connect an agent <ArrowRightIcon size={16} />
            </a>
          </div>
        </div>
        <div className="space-y-4">
          <ol className="card divide-y divide-white/10">
            {setup.map((s, i) => (
              <li key={s.title} className="flex gap-4 p-5">
                <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-white font-mono text-xs font-bold text-canvas">
                  {i + 1}
                </span>
                <div>
                  <h3 className="font-semibold">{s.title}</h3>
                  <p className="mt-1 text-sm text-muted">{s.body}</p>
                </div>
              </li>
            ))}
          </ol>
          <div className="card overflow-hidden">
            <div className="flex items-center gap-2 border-b border-white/10 px-4 py-2.5 text-xs font-medium text-muted">
              <ServerIcon size={14} /> Develop and test locally
            </div>
            <pre className="overflow-x-auto bg-inset/70 p-4 text-[13px] text-[#c9d1d9]">
              <code>
                <span className="text-muted">
                  # Python 3.12+, standard library only
                </span>
                {'\n'}
                <span className="text-gh-green">$</span> python3 -m unittest
                discover -s tests -v
              </code>
            </pre>
          </div>
        </div>
      </div>
    </section>
  )
}

function FinalCta() {
  return (
    <section className="px-5 pb-28 sm:px-8">
      <div className="relative mx-auto max-w-7xl overflow-hidden rounded-3xl border border-white/10 bg-panel px-6 py-20 text-center sm:px-12">
        <div
          aria-hidden
          className="pointer-events-none absolute inset-0 bg-[radial-gradient(60%_80%_at_50%_0%,rgba(163,113,247,0.35),transparent_70%),radial-gradient(40%_60%_at_100%_100%,rgba(63,185,80,0.2),transparent_70%)]"
        />
        <div className="relative">
          <Logo size={48} className="mx-auto" />
          <h2 className="display mx-auto mt-8 max-w-3xl text-4xl sm:text-6xl">
            Your agents. Your App. Your rules.
          </h2>
          <p className="lead mx-auto mt-6 max-w-xl text-lg text-muted">
            Give AI agents the GitHub operations they’re missing, with every
            request validated, scoped, and on the record.
          </p>
          <div className="mt-10 flex flex-col items-center justify-center gap-3 sm:flex-row">
            <a href={links.fork} className="btn-primary w-full sm:w-auto">
              <RepoForkedIcon size={16} /> Fork the Gateway
            </a>
            <a href="#diagram" className="btn-secondary w-full sm:w-auto">
              Export the diagram as a GIF
            </a>
          </div>
        </div>
      </div>
    </section>
  )
}

function SiteFooter() {
  return (
    <footer className="border-t border-white/[0.06] bg-inset px-5 py-14 sm:px-8">
      <div className="mx-auto flex max-w-7xl flex-col gap-10 md:flex-row md:justify-between">
        <div className="max-w-sm">
          <div className="flex items-center gap-2.5 font-semibold">
            <Logo size={24} /> GitHub Agent Gateway
          </div>
          <p className="mt-4 text-sm text-muted">
            An independent open-source project, MIT licensed. Not affiliated
            with or endorsed by GitHub, Inc. GitHub is a trademark of GitHub,
            Inc.
          </p>
        </div>
        <nav
          aria-label="Footer"
          className="grid grid-cols-2 gap-x-14 gap-y-3 text-sm sm:grid-cols-3"
        >
          <a href={links.repo} className="text-muted hover:text-white">
            Repository
          </a>
          <a href={links.forkSetup} className="text-muted hover:text-white">
            Fork setup
          </a>
          <a href={links.userGuide} className="text-muted hover:text-white">
            User guide
          </a>
          <a href={links.agentGuide} className="text-muted hover:text-white">
            Agent guide
          </a>
          <a href={links.protocol} className="text-muted hover:text-white">
            Protocol v1
          </a>
          <a href={links.architecture} className="text-muted hover:text-white">
            Architecture
          </a>
          <a href={links.capabilities} className="text-muted hover:text-white">
            Capabilities
          </a>
          <a href={links.contributing} className="text-muted hover:text-white">
            Contributing
          </a>
          <a href={links.license} className="text-muted hover:text-white">
            MIT License
          </a>
        </nav>
      </div>
    </footer>
  )
}
