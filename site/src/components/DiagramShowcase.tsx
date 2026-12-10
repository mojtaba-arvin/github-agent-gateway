import { useCallback, useEffect, useRef, useState } from 'react'
import {
  CheckIcon,
  CopyIcon,
  DownloadIcon,
  FileMediaIcon,
  PlayIcon,
  SquareIcon,
  XIcon,
} from '@primer/octicons-react'
import {
  ALT_TEXT,
  DURATION,
  FORMATS,
  STEPS,
  drawFrame,
  stepIndexAt,
  type FormatId,
} from '../diagram/render'
import type { ExportProgress } from '../diagram/exportGif'

type ExportState =
  | { kind: 'idle' }
  | { kind: 'working'; progress: ExportProgress }
  | { kind: 'ready'; url: string; size: number; format: FormatId }
  | { kind: 'error'; message: string }

const formatBytes = (n: number) =>
  n > 1024 * 1024
    ? `${(n / 1024 / 1024).toFixed(1)} MB`
    : `${Math.round(n / 1024)} KB`

export function DiagramShowcase() {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const timeRef = useRef(0)
  const playingRef = useRef(true)
  const visibleRef = useRef(true)
  const abortRef = useRef<AbortController | null>(null)
  const [format, setFormat] = useState<FormatId>('landscape')
  const [playing, setPlaying] = useState(true)
  const [step, setStep] = useState(0)
  const [exportState, setExportState] = useState<ExportState>({ kind: 'idle' })
  const [copied, setCopied] = useState(false)

  // Respect reduced motion: start paused on the fully lit frame.
  useEffect(() => {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      timeRef.current = 7.2
      playingRef.current = false
      setPlaying(false)
    }
  }, [])

  // Render loop (client only).
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    const { w, h } = FORMATS[format]
    let raf = 0
    let last = performance.now()
    let lastStep = -1

    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2)
      const cssW = canvas.clientWidth || w
      canvas.width = Math.round(cssW * dpr)
      canvas.height = Math.round((cssW * h * dpr) / w)
    }
    resize()
    const ro = new ResizeObserver(resize)
    ro.observe(canvas)
    const io = new IntersectionObserver(
      ([e]) => (visibleRef.current = e.isIntersecting),
    )
    io.observe(canvas)

    const tick = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000)
      last = now
      if (playingRef.current)
        timeRef.current = (timeRef.current + dt) % DURATION
      if (visibleRef.current) {
        ctx.setTransform(canvas.width / w, 0, 0, canvas.height / h, 0, 0)
        drawFrame(ctx, timeRef.current, format)
      }
      const s = stepIndexAt(timeRef.current)
      if (s !== lastStep) {
        lastStep = s
        setStep(s)
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    // Repaint once fonts arrive so canvas text uses Mona Sans.
    document.fonts?.ready.then(() => {
      ctx.setTransform(canvas.width / w, 0, 0, canvas.height / h, 0, 0)
      drawFrame(ctx, timeRef.current, format)
    })
    return () => {
      cancelAnimationFrame(raf)
      ro.disconnect()
      io.disconnect()
    }
  }, [format])

  // Revoke stale object URLs.
  useEffect(() => {
    return () => {
      if (exportState.kind === 'ready') URL.revokeObjectURL(exportState.url)
    }
  }, [exportState])

  useEffect(() => () => abortRef.current?.abort(), [])

  const togglePlay = () => {
    playingRef.current = !playingRef.current
    setPlaying(playingRef.current)
  }

  const jumpTo = (i: number) => {
    timeRef.current = STEPS[i].start + 0.001
    setStep(i)
  }

  const startExport = useCallback(async () => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    const target = format
    setExportState({ kind: 'working', progress: { phase: 'fonts', value: 0 } })
    try {
      const { exportDiagramGif } = await import('../diagram/exportGif')
      const blob = await exportDiagramGif(target, {
        signal: controller.signal,
        onProgress: (progress) => setExportState({ kind: 'working', progress }),
      })
      const url = URL.createObjectURL(blob)
      setExportState({ kind: 'ready', url, size: blob.size, format: target })
      const a = document.createElement('a')
      a.href = url
      a.download = `github-agent-gateway-${target}.gif`
      document.body.appendChild(a)
      a.click()
      a.remove()
    } catch (err) {
      if ((err as Error).name === 'AbortError') setExportState({ kind: 'idle' })
      else
        setExportState({
          kind: 'error',
          message: (err as Error).message || 'Export failed.',
        })
    }
  }, [format])

  const copyAlt = async () => {
    try {
      await navigator.clipboard.writeText(ALT_TEXT)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      setCopied(false)
    }
  }

  const working = exportState.kind === 'working'
  const pct = working ? Math.round(exportState.progress.value * 100) : 0
  const phaseLabel = working
    ? exportState.progress.phase === 'frames'
      ? `Encoding frames… ${pct}%`
      : exportState.progress.phase === 'palette'
        ? 'Building colour palette…'
        : 'Preparing…'
    : ''

  return (
    <div className="relative">
      <div
        aria-hidden
        className="pointer-events-none absolute -inset-x-10 -top-16 -bottom-10 -z-10 rounded-[48px] bg-[radial-gradient(60%_60%_at_50%_30%,rgba(163,113,247,0.28),transparent_70%)] blur-2xl"
      />
      <figure className="overflow-hidden rounded-2xl border border-white/10 bg-[#0d1117] shadow-[0_40px_120px_-30px_rgba(0,0,0,0.9)] ring-1 ring-white/5">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/10 bg-[#010409]/70 px-4 py-3">
          <div
            className="flex items-center gap-2"
            role="radiogroup"
            aria-label="Diagram format"
          >
            {(Object.keys(FORMATS) as FormatId[]).map((id) => (
              <button
                key={id}
                type="button"
                role="radio"
                aria-checked={format === id}
                onClick={() => setFormat(id)}
                disabled={working}
                className={`rounded-full px-3 py-1.5 text-sm font-semibold transition-colors disabled:opacity-50 ${
                  format === id
                    ? 'bg-white text-[#0d1117]'
                    : 'text-[#9198a1] hover:text-white'
                }`}
              >
                {FORMATS[id].label}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={togglePlay}
              className="btn-ghost"
              aria-label={playing ? 'Pause animation' : 'Play animation'}
            >
              {playing ? <SquareIcon size={14} /> : <PlayIcon size={16} />}
              <span className="hidden sm:inline">
                {playing ? 'Pause' : 'Play'}
              </span>
            </button>
            {working ? (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                className="btn-ghost"
              >
                <XIcon size={16} /> Cancel
              </button>
            ) : (
              <button
                type="button"
                onClick={startExport}
                className="btn-primary btn-sm"
              >
                <FileMediaIcon size={16} /> Export GIF
              </button>
            )}
          </div>
        </div>

        <div
          className="mx-auto"
          style={{ maxWidth: format === 'square' ? 640 : undefined }}
        >
          <canvas
            ref={canvasRef}
            role="img"
            aria-label={ALT_TEXT}
            className="block h-auto w-full"
            style={{
              aspectRatio: `${FORMATS[format].w} / ${FORMATS[format].h}`,
            }}
          />
        </div>

        <figcaption className="border-t border-white/10 bg-[#010409]/70 px-4 py-3">
          <ol className="flex flex-wrap gap-2" aria-label="Diagram steps">
            {STEPS.map((s, i) => (
              <li key={s.id}>
                <button
                  type="button"
                  onClick={() => jumpTo(i)}
                  aria-current={i === step ? 'step' : undefined}
                  className={`rounded-full border px-3 py-1 text-xs font-semibold transition-colors ${
                    i === step
                      ? 'border-[#a371f7] bg-[#a371f7]/15 text-white'
                      : 'border-white/10 text-[#9198a1] hover:border-white/25 hover:text-white'
                  }`}
                >
                  <span className="mr-1.5 font-mono text-[11px] opacity-70">
                    {i}
                  </span>
                  {s.label}
                </button>
              </li>
            ))}
          </ol>
        </figcaption>
      </figure>

      <div className="mt-5 min-h-[56px]" aria-live="polite">
        {working && (
          <div className="flex items-center gap-4 rounded-xl border border-white/10 bg-white/[0.03] px-4 py-3 text-sm text-[#c9d1d9]">
            <span className="min-w-44">{phaseLabel}</span>
            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-white/10">
              <div
                className="h-full rounded-full bg-gradient-to-r from-[#a371f7] to-[#3fb950] transition-[width]"
                style={{ width: `${Math.max(4, pct)}%` }}
              />
            </div>
          </div>
        )}
        {exportState.kind === 'ready' && (
          <div className="flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl border border-[#3fb950]/30 bg-[#3fb950]/[0.06] px-4 py-3 text-sm text-[#c9d1d9]">
            <span className="flex items-center gap-2 font-semibold text-white">
              <CheckIcon size={16} className="text-[#3fb950]" />
              GIF ready · {FORMATS[exportState.format].w}×
              {FORMATS[exportState.format].h} · {formatBytes(exportState.size)}
            </span>
            <span className="text-[#9198a1]">
              Sized for {FORMATS[exportState.format].hint}. Loops forever.
            </span>
            <span className="ml-auto flex gap-2">
              <a
                href={exportState.url}
                download={`github-agent-gateway-${exportState.format}.gif`}
                className="btn-ghost"
              >
                <DownloadIcon size={16} /> Download again
              </a>
              <button type="button" onClick={copyAlt} className="btn-ghost">
                {copied ? <CheckIcon size={16} /> : <CopyIcon size={16} />}{' '}
                {copied ? 'Copied' : 'Copy alt text'}
              </button>
            </span>
          </div>
        )}
        {exportState.kind === 'error' && (
          <p
            role="alert"
            className="rounded-xl border border-[#f85149]/40 bg-[#f85149]/10 px-4 py-3 text-sm text-[#ffa198]"
          >
            Couldn’t export the GIF: {exportState.message}
          </p>
        )}
        {exportState.kind === 'idle' && (
          <p className="text-sm text-[#9198a1]">
            Export a looping, social-ready GIF of this diagram, rendered in your
            browser at {FORMATS[format].w}×{FORMATS[format].h}. Nothing is
            uploaded.
          </p>
        )}
      </div>
    </div>
  )
}
