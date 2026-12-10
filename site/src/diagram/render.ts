import { ICON_PATHS, type IconName } from './icons'

/**
 * Shared, deterministic renderer for the animated Gateway flow diagram.
 * `drawFrame(ctx, t, format)` paints one frame at time `t` (seconds). The live
 * preview and the GIF exporter both call it, so what you see is what you export.
 */

export type FormatId = 'landscape' | 'square'

export const FORMATS: Record<
  FormatId,
  { w: number; h: number; label: string; hint: string }
> = {
  landscape: {
    w: 1200,
    h: 675,
    label: 'Landscape 16:9',
    hint: 'X · LinkedIn · Slack',
  },
  square: {
    w: 1080,
    h: 1080,
    label: 'Square 1:1',
    hint: 'Instagram · LinkedIn · Mastodon',
  },
}

/** Loop length in seconds. The state at DURATION matches the state at 0. */
export const DURATION = 8

export const STEPS = [
  {
    id: 'direct',
    start: 0,
    label: 'Direct path',
    caption: 'Everyday work stays on your direct GitHub integration',
  },
  {
    id: 'request',
    start: 1.0,
    label: 'Request',
    caption: 'The agent files a gateway-request:v1 Issue in your fork',
  },
  {
    id: 'validate',
    start: 2.0,
    label: 'Validate',
    caption: 'Actions check actor, target, operation and replay. Fail closed.',
  },
  {
    id: 'token',
    start: 3.8,
    label: 'Token',
    caption: 'Your App mints a short-lived token for exactly one repo',
  },
  {
    id: 'execute',
    start: 4.6,
    label: 'Execute',
    caption: 'Only the registered operation runs on the target repo',
  },
  {
    id: 'result',
    start: 5.4,
    label: 'Result',
    caption: 'The result lands on the same Issue. Every step is auditable.',
  },
] as const

export const ALT_TEXT =
  'Animated diagram of GitHub Agent Gateway. An AI agent uses its direct GitHub integration for everyday work. ' +
  'For a missing operation it files a gateway-request Issue in the operator’s Gateway fork. GitHub Actions validates, ' +
  'previews and applies the request, the operator’s GitHub App mints a short-lived token scoped to one repository, ' +
  'the registered operation runs on the target repo, and the result is posted back to the same Issue.'

export function stepIndexAt(t: number) {
  let i = 0
  for (let s = 0; s < STEPS.length; s++) if (t >= STEPS[s].start) i = s
  return i
}

// ---------------------------------------------------------------- palette
const C = {
  bg: '#0d1117',
  panel: '#161b22',
  panelHi: '#1c2230',
  border: '#30363d',
  fg: '#f0f6fc',
  muted: '#9198a1',
  faint: '#6e7681',
  green: '#3fb950',
  purple: '#a371f7',
  blue: '#58a6ff',
  amber: '#e3b341',
}

const SANS =
  '"Mona Sans Variable", "Mona Sans", system-ui, -apple-system, "Segoe UI", sans-serif'
const MONO =
  '"JetBrains Mono Variable", ui-monospace, SFMono-Regular, Menlo, monospace'

// ---------------------------------------------------------------- layout
type Pt = [number, number]
type NodeId = 'agent' | 'inbox' | 'actions' | 'app' | 'target'
interface Box {
  x: number
  y: number
  w: number
  h: number
}

interface Layout {
  s: number // type/ornament scale
  header: { x: number; y: number; title: number; tagline: string[] }
  nodes: Record<NodeId, Box>
  paths: Record<
    'direct' | 'request' | 'trigger' | 'token' | 'execute' | 'result',
    Pt[]
  >
  labels: { direct: Pt; result: Pt }
  caption: number
  footer: number
}

function buildLayout(format: FormatId): Layout {
  if (format === 'square') {
    const w = 220,
      h = 116
    const nodes: Layout['nodes'] = {
      agent: { x: 190, y: 430, w, h },
      inbox: { x: 540, y: 430, w, h },
      actions: { x: 890, y: 430, w, h: 200 },
      target: { x: 540, y: 760, w, h },
      app: { x: 890, y: 760, w, h },
    }
    return {
      s: 1.2,
      header: {
        x: 80,
        y: 140,
        title: 50,
        tagline: [
          'Extend what AI agents can do with GitHub —',
          'without giving them unrestricted access.',
        ],
      },
      nodes,
      paths: {
        direct: [
          [190, 488],
          [190, 760],
          [430, 760],
        ],
        request: [
          [300, 430],
          [430, 430],
        ],
        trigger: [
          [650, 430],
          [780, 430],
        ],
        token: [
          [890, 530],
          [890, 702],
        ],
        execute: [
          [780, 760],
          [650, 760],
        ],
        result: [
          [540, 702],
          [540, 488],
        ],
      },
      labels: { direct: [190, 618], result: [540, 595] },
      caption: 910,
      footer: 1012,
    }
  }
  const w = 176,
    h = 104,
    y = 376
  return {
    s: 1,
    header: {
      x: 52,
      y: 80,
      title: 34,
      tagline: [
        'Extend what AI agents can do with GitHub — without giving them unrestricted access.',
      ],
    },
    nodes: {
      agent: { x: 136, y, w, h },
      inbox: { x: 368, y, w, h },
      actions: { x: 600, y, w, h: 180 },
      app: { x: 832, y, w, h },
      target: { x: 1064, y, w, h },
    },
    paths: {
      direct: [
        [136, y - 52],
        [136, 222],
        [1064, 222],
        [1064, y - 52],
      ],
      request: [
        [224, y],
        [280, y],
      ],
      trigger: [
        [456, y],
        [512, y],
      ],
      token: [
        [688, y],
        [744, y],
      ],
      execute: [
        [920, y],
        [976, y],
      ],
      result: [
        [1064, y + 52],
        [1064, 528],
        [368, 528],
        [368, y + 52],
      ],
    },
    labels: { direct: [600, 222], result: [716, 528] },
    caption: 594,
    footer: 642,
  }
}

const layouts: Partial<Record<FormatId, Layout>> = {}
const getLayout = (f: FormatId) => (layouts[f] ??= buildLayout(f))

// ---------------------------------------------------------------- timing
const clamp01 = (x: number) => Math.max(0, Math.min(1, x))
const prog = (t: number, a: number, b: number) => clamp01((t - a) / (b - a))
const ease = (x: number) =>
  x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2
const easeOut = (x: number) => 1 - Math.pow(1 - x, 3)

const T = {
  direct: [0.05, 1.4],
  request: [1.0, 2.0],
  trigger: [2.0, 2.4],
  checks: [2.45, 3.0, 3.55],
  token: [3.8, 4.6],
  execute: [4.6, 5.4],
  result: [5.4, 6.4],
  reply: [6.4, 7.0],
  fade: [7.55, 8.0],
} as const

// ---------------------------------------------------------------- geometry
function pathLength(pts: Pt[]) {
  let len = 0
  for (let i = 1; i < pts.length; i++)
    len += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
  return len
}

function pointAt(pts: Pt[], p: number): Pt {
  const total = pathLength(pts)
  let d = clamp01(p) * total
  for (let i = 1; i < pts.length; i++) {
    const [x0, y0] = pts[i - 1]
    const [x1, y1] = pts[i]
    const seg = Math.hypot(x1 - x0, y1 - y0)
    if (d <= seg || i === pts.length - 1) {
      const k = seg === 0 ? 0 : Math.min(1, d / seg)
      return [x0 + (x1 - x0) * k, y0 + (y1 - y0) * k]
    }
    d -= seg
  }
  return pts[pts.length - 1]
}

/** Sub-path from 0 to p (0..1) along the polyline. */
function partialPath(pts: Pt[], p: number): Pt[] {
  const total = pathLength(pts)
  let d = clamp01(p) * total
  const out: Pt[] = [pts[0]]
  for (let i = 1; i < pts.length; i++) {
    const seg = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
    if (d >= seg) {
      out.push(pts[i])
      d -= seg
    } else {
      const k = seg === 0 ? 0 : d / seg
      out.push([
        pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * k,
        pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * k,
      ])
      break
    }
  }
  return out
}

function rrect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
) {
  const rr = Math.min(r, w / 2, h / 2)
  ctx.beginPath()
  ctx.moveTo(x + rr, y)
  ctx.arcTo(x + w, y, x + w, y + h, rr)
  ctx.arcTo(x + w, y + h, x, y + h, rr)
  ctx.arcTo(x, y + h, x, y, rr)
  ctx.arcTo(x, y, x + w, y, rr)
  ctx.closePath()
}

function strokePoly(ctx: CanvasRenderingContext2D, pts: Pt[]) {
  if (pts.length < 2) return
  ctx.beginPath()
  ctx.moveTo(pts[0][0], pts[0][1])
  for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1])
  ctx.stroke()
}

function mix(a: string, b: string, k: number) {
  const pa = parseInt(a.slice(1), 16)
  const pb = parseInt(b.slice(1), 16)
  const ch = (v: number, sh: number) => (v >> sh) & 255
  const m = (sh: number) =>
    Math.round(ch(pa, sh) + (ch(pb, sh) - ch(pa, sh)) * clamp01(k))
  return `rgb(${m(16)},${m(8)},${m(0)})`
}

function alpha(hex: string, a: number) {
  const v = parseInt(hex.slice(1), 16)
  return `rgba(${(v >> 16) & 255},${(v >> 8) & 255},${v & 255},${clamp01(a)})`
}

// Path2D is browser-only; build lazily.
let iconCache: Record<string, Path2D[]> | null = null
function drawIcon(
  ctx: CanvasRenderingContext2D,
  name: IconName,
  x: number,
  y: number,
  size: number,
  color: string,
) {
  iconCache ??= {}
  const paths = (iconCache[name] ??= ICON_PATHS[name].map((d) => new Path2D(d)))
  ctx.save()
  ctx.translate(x, y)
  ctx.scale(size / 24, size / 24)
  ctx.fillStyle = color
  for (const p of paths) ctx.fill(p)
  ctx.restore()
}

let logoPath: Path2D | null = null
function drawLogo(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  size: number,
) {
  const g = ctx.createLinearGradient(x, y, x + size, y + size)
  g.addColorStop(0, C.purple)
  g.addColorStop(1, C.blue)
  ctx.fillStyle = g
  rrect(ctx, x, y, size, size, size * 0.26)
  ctx.fill()
  logoPath ??= new Path2D('M9.5 24V15a6.5 6.5 0 0 1 13 0v9')
  ctx.save()
  ctx.translate(x, y)
  ctx.scale(size / 32, size / 32)
  ctx.strokeStyle = '#ffffff'
  ctx.lineWidth = 3
  ctx.lineCap = 'round'
  ctx.stroke(logoPath)
  ctx.fillStyle = '#ffffff'
  ctx.beginPath()
  ctx.arc(16, 19.5, 2.6, 0, Math.PI * 2)
  ctx.fill()
  ctx.restore()
}

// ---------------------------------------------------------------- drawing
interface NodeSpec {
  id: NodeId
  icon: IconName
  title: string
  sub: string
  subOn?: string
  color: string
}

const NODE_SPECS: NodeSpec[] = [
  {
    id: 'agent',
    icon: 'agent',
    title: 'AI agent',
    sub: 'no PAT on disk',
    subOn: 'result verified',
    color: C.purple,
  },
  {
    id: 'inbox',
    icon: 'issue',
    title: 'Issue Inbox',
    sub: 'gateway-request:v1',
    subOn: 'result: ok',
    color: C.green,
  },
  {
    id: 'actions',
    icon: 'actions',
    title: 'Gateway Actions',
    sub: '',
    color: C.blue,
  },
  {
    id: 'app',
    icon: 'key',
    title: 'Your GitHub App',
    sub: 'short-lived token',
    subOn: '1 repo · scoped',
    color: C.amber,
  },
  {
    id: 'target',
    icon: 'repo',
    title: 'Target repo',
    sub: 'owner/repo',
    subOn: 'Release published',
    color: C.green,
  },
]

function drawBackground(ctx: CanvasRenderingContext2D, w: number, h: number) {
  ctx.fillStyle = C.bg
  ctx.fillRect(0, 0, w, h)
  const g1 = ctx.createRadialGradient(
    w * 0.86,
    -h * 0.08,
    0,
    w * 0.86,
    -h * 0.08,
    w * 0.62,
  )
  g1.addColorStop(0, 'rgba(163,113,247,0.30)')
  g1.addColorStop(1, 'rgba(163,113,247,0)')
  ctx.fillStyle = g1
  ctx.fillRect(0, 0, w, h)
  const g2 = ctx.createRadialGradient(
    w * 0.08,
    h * 1.05,
    0,
    w * 0.08,
    h * 1.05,
    w * 0.55,
  )
  g2.addColorStop(0, 'rgba(63,185,80,0.20)')
  g2.addColorStop(1, 'rgba(63,185,80,0)')
  ctx.fillStyle = g2
  ctx.fillRect(0, 0, w, h)
  ctx.fillStyle = 'rgba(240,246,252,0.06)'
  for (let x = 14; x < w; x += 28)
    for (let y = 14; y < h; y += 28) ctx.fillRect(x, y, 1.5, 1.5)
}

function drawHeader(ctx: CanvasRenderingContext2D, L: Layout) {
  const { x, y, title, tagline } = L.header
  const logo = title * 1.05
  drawLogo(ctx, x, y - logo * 0.82, logo)
  ctx.fillStyle = C.fg
  ctx.textAlign = 'left'
  ctx.textBaseline = 'alphabetic'
  ctx.font = `800 ${title}px ${SANS}`
  ctx.fillText('GitHub Agent Gateway', x + logo + title * 0.4, y)
  ctx.fillStyle = C.muted
  ctx.font = `500 ${Math.round(title * 0.48)}px ${SANS}`
  tagline.forEach((line, i) =>
    ctx.fillText(line, x, y + title * 1.05 + i * title * 0.66),
  )
}

function drawPill(
  ctx: CanvasRenderingContext2D,
  [cx, cy]: Pt,
  text: string,
  s: number,
  color: string,
  lit: number,
) {
  ctx.font = `600 ${Math.round(13 * s)}px ${SANS}`
  const tw = ctx.measureText(text).width
  const pw = tw + 26 * s
  const ph = 28 * s
  rrect(ctx, cx - pw / 2, cy - ph / 2, pw, ph, ph / 2)
  ctx.fillStyle = C.bg
  ctx.fill()
  ctx.lineWidth = 1.25
  ctx.strokeStyle = mix(C.border, color, lit * 0.8)
  ctx.stroke()
  ctx.fillStyle = mix(C.muted, C.fg, lit)
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText(text, cx, cy + 0.5)
}

function drawEdge(
  ctx: CanvasRenderingContext2D,
  pts: Pt[],
  color: string,
  p: number,
  fade: number,
  dashed = false,
) {
  ctx.lineCap = 'round'
  ctx.lineJoin = 'round'
  ctx.lineWidth = 2
  ctx.strokeStyle = C.border
  ctx.setLineDash(dashed ? [6, 7] : [])
  strokePoly(ctx, pts)
  ctx.setLineDash([])
  if (p > 0 && fade > 0) {
    ctx.strokeStyle = alpha(color, 0.9 * fade)
    ctx.lineWidth = 2.5
    if (dashed) ctx.setLineDash([6, 7])
    strokePoly(ctx, partialPath(pts, p))
    ctx.setLineDash([])
  }
}

function drawPacket(
  ctx: CanvasRenderingContext2D,
  pts: Pt[],
  p: number,
  color: string,
  s: number,
) {
  if (p <= 0 || p >= 1) return
  const trail = 14
  for (let i = trail; i >= 1; i--) {
    const q = p - i * 0.018
    if (q <= 0) continue
    const [x, y] = pointAt(pts, q)
    ctx.fillStyle = alpha(color, 0.5 * (1 - i / trail))
    ctx.beginPath()
    ctx.arc(x, y, 4.5 * s * (1 - i / (trail * 1.6)), 0, Math.PI * 2)
    ctx.fill()
  }
  const [x, y] = pointAt(pts, p)
  ctx.save()
  ctx.shadowColor = color
  ctx.shadowBlur = 16 * s
  ctx.fillStyle = color
  ctx.beginPath()
  ctx.arc(x, y, 6.5 * s, 0, Math.PI * 2)
  ctx.fill()
  ctx.restore()
  ctx.fillStyle = '#ffffff'
  ctx.beginPath()
  ctx.arc(x, y, 2.6 * s, 0, Math.PI * 2)
  ctx.fill()
}

function drawNode(
  ctx: CanvasRenderingContext2D,
  b: Box,
  spec: NodeSpec,
  lit: number,
  on: number,
  pulse: number,
  s: number,
  checks?: number[],
) {
  const x = b.x - b.w / 2
  const y = b.y - b.h / 2
  // arrival pulse ring
  if (pulse > 0 && pulse < 1) {
    const grow = easeOut(pulse) * 14 * s
    rrect(
      ctx,
      x - grow,
      y - grow,
      b.w + grow * 2,
      b.h + grow * 2,
      14 * s + grow,
    )
    ctx.strokeStyle = alpha(spec.color, 0.55 * (1 - pulse))
    ctx.lineWidth = 2
    ctx.stroke()
  }
  ctx.save()
  if (lit > 0) {
    ctx.shadowColor = alpha(spec.color, 0.55 * lit)
    ctx.shadowBlur = 28 * s * lit
  }
  rrect(ctx, x, y, b.w, b.h, 14 * s)
  ctx.fillStyle = mix(C.panel, C.panelHi, lit)
  ctx.fill()
  ctx.restore()
  rrect(ctx, x, y, b.w, b.h, 14 * s)
  ctx.lineWidth = 1.5
  ctx.strokeStyle = mix(C.border, spec.color, lit)
  ctx.stroke()

  const pad = 16 * s
  const icon = 22 * s
  drawIcon(
    ctx,
    spec.icon,
    x + pad,
    y + pad,
    icon,
    mix(C.muted, spec.color, Math.max(lit, 0.35)),
  )
  ctx.textAlign = 'left'
  ctx.textBaseline = 'alphabetic'
  ctx.fillStyle = C.fg
  ctx.font = `700 ${Math.round(16 * s)}px ${SANS}`
  ctx.fillText(spec.title, x + pad, y + pad + icon + 24 * s)

  if (checks) {
    const rows = ['Validate', 'Preview', 'Apply']
    rows.forEach((row, i) => {
      const ry = y + pad + icon + 52 * s + i * 30 * s
      const c = checks[i]
      const cx = x + pad + 8 * s
      ctx.beginPath()
      ctx.arc(cx, ry - 5 * s, 8 * s, 0, Math.PI * 2)
      ctx.strokeStyle = mix(C.border, C.green, c)
      ctx.lineWidth = 1.5
      ctx.stroke()
      if (c > 0) {
        ctx.save()
        const k = easeOut(c)
        ctx.translate(cx, ry - 5 * s)
        ctx.scale(k, k)
        drawIcon(ctx, 'check', -9 * s, -9 * s, 18 * s, C.green)
        ctx.restore()
      }
      ctx.font = `500 ${Math.round(14 * s)}px ${SANS}`
      ctx.fillStyle = mix(C.muted, C.fg, c)
      ctx.fillText(row, x + pad + 24 * s, ry)
    })
    return
  }

  const subY = y + pad + icon + 46 * s
  const showOn = spec.subOn && on > 0
  const mono = spec.id === 'inbox' || spec.id === 'target'
  ctx.font = `500 ${Math.round((mono ? 12.5 : 13.5) * s)}px ${mono ? MONO : SANS}`
  if (showOn) {
    ctx.globalAlpha = on
    ctx.fillStyle = spec.id === 'app' ? C.amber : C.green
    ctx.fillText(spec.subOn!, x + pad, subY)
    ctx.globalAlpha = 1 - on
    if (1 - on > 0.01) {
      ctx.fillStyle = C.muted
      ctx.fillText(spec.sub, x + pad, subY)
    }
    ctx.globalAlpha = 1
  } else {
    ctx.fillStyle = C.muted
    ctx.fillText(spec.sub, x + pad, subY)
  }
}

function drawCaption(
  ctx: CanvasRenderingContext2D,
  L: Layout,
  w: number,
  t: number,
) {
  const idx = stepIndexAt(t)
  const step = STEPS[idx]
  const a = prog(t, step.start, step.start + 0.25)
  const s = L.s
  const text = step.caption
  ctx.font = `600 ${Math.round(20 * s)}px ${SANS}`
  const tw = ctx.measureText(text).width
  const badge = 30 * s
  const gap = 12 * s
  const total = badge + gap + tw
  const x0 = (w - total) / 2
  const cy = L.caption
  ctx.globalAlpha = 0.35 + 0.65 * a
  ctx.beginPath()
  ctx.arc(x0 + badge / 2, cy, badge / 2, 0, Math.PI * 2)
  ctx.fillStyle = idx === 0 ? C.border : C.fg
  ctx.fill()
  ctx.fillStyle = idx === 0 ? C.fg : C.bg
  ctx.font = `800 ${Math.round(15 * s)}px ${SANS}`
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText(idx === 0 ? '0' : String(idx), x0 + badge / 2, cy + 1)
  ctx.fillStyle = C.fg
  ctx.font = `600 ${Math.round(20 * s)}px ${SANS}`
  ctx.textAlign = 'left'
  ctx.fillText(text, x0 + badge + gap, cy + 1)
  ctx.globalAlpha = 1
}

function drawFooter(
  ctx: CanvasRenderingContext2D,
  L: Layout,
  w: number,
  t: number,
) {
  const s = L.s
  const y = L.footer
  ctx.textBaseline = 'middle'
  ctx.textAlign = 'left'
  ctx.font = `500 ${Math.round(14 * s)}px ${MONO}`
  ctx.fillStyle = C.muted
  ctx.fillText('github.com/mojtaba-arvin/github-agent-gateway', L.header.x, y)
  // progress dots
  const idx = stepIndexAt(t)
  const dot = 8 * s
  const gap = 10 * s
  const n = STEPS.length
  const dotsWidth = (n - 1) * dot + dot * 2.6 + (n - 1) * gap
  const start = w - L.header.x - dotsWidth
  let x = start
  STEPS.forEach((_, i) => {
    rrect(ctx, x, y - dot / 2, i === idx ? dot * 2.6 : dot, dot, dot / 2)
    ctx.fillStyle = i === idx ? C.fg : i < idx ? C.faint : C.border
    ctx.fill()
    x += (i === idx ? dot * 2.6 : dot) + gap
  })
  ctx.textAlign = 'right'
  ctx.font = `600 ${Math.round(13 * s)}px ${SANS}`
  ctx.fillStyle = C.faint
  ctx.fillText('Open source · MIT', start - 18 * s, y)
}

/**
 * Paint a full frame. `ctx` must be transformed so one unit equals one pixel
 * of the format's logical size (FORMATS[format].w × h).
 */
export function drawFrame(
  ctx: CanvasRenderingContext2D,
  rawT: number,
  format: FormatId,
) {
  const { w, h } = FORMATS[format]
  const L = getLayout(format)
  const s = L.s
  const t = ((rawT % DURATION) + DURATION) % DURATION
  const fade = 1 - prog(t, T.fade[0], T.fade[1])

  drawBackground(ctx, w, h)
  drawHeader(ctx, L)

  // progress per edge (eased), held lit until the end-of-loop fade
  const pDirect = ease(prog(t, T.direct[0], T.direct[1]))
  const pReq = ease(prog(t, T.request[0], T.request[1]))
  const pTrig = ease(prog(t, T.trigger[0], T.trigger[1]))
  const pTok = ease(prog(t, T.token[0], T.token[1]))
  const pExe = ease(prog(t, T.execute[0], T.execute[1]))
  const pRes = ease(prog(t, T.result[0], T.result[1]))
  const pReply = ease(prog(t, T.reply[0], T.reply[1]))
  const directFade = 1 - prog(t, 2.0, 2.6) * 0.65 // direct lane dims once Gateway path starts

  drawEdge(
    ctx,
    L.paths.direct,
    C.purple,
    pDirect,
    Math.min(fade, directFade) * 0.8,
    true,
  )
  drawEdge(ctx, L.paths.request, C.purple, Math.max(pReq, 0), fade)
  drawEdge(ctx, L.paths.trigger, C.blue, pTrig, fade)
  drawEdge(ctx, L.paths.token, C.amber, pTok, fade)
  drawEdge(ctx, L.paths.execute, C.amber, pExe, fade)
  drawEdge(ctx, L.paths.result, C.green, pRes, fade)

  drawPill(
    ctx,
    L.labels.direct,
    'Direct integration · everyday work',
    s,
    C.purple,
    prog(t, 0, 0.3) * directFade * fade,
  )
  drawPill(
    ctx,
    L.labels.result,
    format === 'square'
      ? 'Result → same Issue'
      : 'Result posted to the same Issue',
    s,
    C.green,
    prog(t, T.result[0], T.result[0] + 0.3) * fade,
  )

  // nodes
  const checks = T.checks.map((c) => prog(t, c, c + 0.22) * fade)
  const lit: Record<NodeId, number> = {
    agent:
      Math.max(
        prog(t, 0, 0.25) * (1 - prog(t, 0.6, 1.2) * 0.5),
        prog(t, T.reply[1] - 0.1, T.reply[1] + 0.2),
      ) * fade,
    inbox:
      Math.max(
        prog(t, T.request[1] - 0.1, T.request[1] + 0.15) *
          (1 - prog(t, 2.6, 3.2) * 0.6),
        prog(t, T.result[1] - 0.1, T.result[1] + 0.2),
      ) * fade,
    actions: prog(t, T.trigger[1] - 0.1, T.trigger[1] + 0.15) * fade,
    app: prog(t, T.token[1] - 0.1, T.token[1] + 0.15) * fade,
    target:
      Math.max(
        prog(t, T.execute[1] - 0.1, T.execute[1] + 0.15),
        prog(t, 1.35, 1.5) * (1 - prog(t, 1.6, 2.1)) * 0.7,
      ) * fade,
  }
  const on: Record<NodeId, number> = {
    agent: prog(t, T.reply[1], T.reply[1] + 0.25) * fade,
    inbox: prog(t, T.result[1], T.result[1] + 0.25) * fade,
    actions: 0,
    app: prog(t, T.token[1], T.token[1] + 0.25) * fade,
    target: prog(t, T.execute[1], T.execute[1] + 0.25) * fade,
  }
  const pulseAt: Record<NodeId, number> = {
    agent: T.reply[1],
    inbox: T.request[1],
    actions: T.trigger[1],
    app: T.token[1],
    target: T.execute[1],
  }
  for (const spec of NODE_SPECS) {
    const pulse = prog(t, pulseAt[spec.id], pulseAt[spec.id] + 0.7)
    drawNode(
      ctx,
      L.nodes[spec.id],
      spec,
      lit[spec.id],
      on[spec.id],
      pulse,
      s,
      spec.id === 'actions' ? checks : undefined,
    )
  }

  // packets on top of nodes' edges
  drawPacket(ctx, L.paths.direct, pDirect, C.purple, s)
  drawPacket(ctx, L.paths.request, pReq, C.purple, s)
  drawPacket(ctx, L.paths.trigger, pTrig, C.blue, s)
  drawPacket(ctx, L.paths.token, pTok, C.amber, s)
  drawPacket(ctx, L.paths.execute, pExe, C.amber, s)
  drawPacket(ctx, L.paths.result, pRes, C.green, s)
  drawPacket(ctx, [...L.paths.request].reverse() as Pt[], pReply, C.green, s)

  drawCaption(ctx, L, w, t)
  drawFooter(ctx, L, w, t)
}
