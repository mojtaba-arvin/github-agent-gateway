import { DURATION, FORMATS, drawFrame, type FormatId } from './render'

/** 60 ms per frame = 6 centiseconds, which GIF stores exactly (~16.7 fps). */
const FRAME_MS = 60

export interface ExportProgress {
  phase: 'fonts' | 'palette' | 'frames' | 'done'
  /** 0..1 */
  value: number
}

export async function ensureDiagramFonts() {
  if (typeof document === 'undefined' || !document.fonts) return
  await Promise.all([
    document.fonts.load('800 32px "Mona Sans Variable"'),
    document.fonts.load('600 20px "Mona Sans Variable"'),
    document.fonts.load('500 14px "JetBrains Mono Variable"'),
  ]).catch(() => undefined)
}

// 4×4 Bayer matrix. Ordered (not error-diffusion) dithering is identical on
// every frame, which hides gradient banding without breaking frame differencing.
const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5]
function dither(d: Uint8ClampedArray, w: number, h: number) {
  for (let y = 0; y < h; y++) {
    const row = (y & 3) * 4
    for (let x = 0; x < w; x++) {
      const k = (y * w + x) * 4
      const off = (BAYER[row + (x & 3)] / 16 - 0.47) * 10
      d[k] += off
      d[k + 1] += off
      d[k + 2] += off
    }
  }
}

const nextTick = () => new Promise<void>((r) => setTimeout(r, 0))

/**
 * Encode one full loop of the diagram as an animated, infinitely looping GIF.
 * Runs in the browser; yields between frames so the UI stays responsive.
 */
export async function exportDiagramGif(
  format: FormatId,
  {
    onProgress,
    signal,
  }: { onProgress?: (p: ExportProgress) => void; signal?: AbortSignal } = {},
): Promise<Blob> {
  const { w, h } = FORMATS[format]
  onProgress?.({ phase: 'fonts', value: 0 })
  await ensureDiagramFonts()
  const { GIFEncoder, quantize, applyPalette } = await import('gifenc')

  const canvas = document.createElement('canvas')
  canvas.width = w
  canvas.height = h
  const ctx = canvas.getContext('2d', { willReadFrequently: true })
  if (!ctx) throw new Error('Canvas 2D is not available in this browser.')

  const frameCount = Math.round((DURATION * 1000) / FRAME_MS)
  const timeAt = (i: number) => (i * FRAME_MS) / 1000

  // One global palette built from frames across the loop keeps colours stable
  // (no per-frame flicker) and makes encoding much faster.
  onProgress?.({ phase: 'palette', value: 0 })
  const sampleTimes = [0.5, 1.6, 2.9, 3.6, 4.2, 5.0, 5.9, 6.7, 7.2]
  const stride = 3
  const pixelsPerSample = Math.ceil((w * h) / stride)
  const samples = new Uint8ClampedArray(
    pixelsPerSample * 4 * sampleTimes.length,
  )
  let o = 0
  for (const t of sampleTimes) {
    drawFrame(ctx, t, format)
    const data = ctx.getImageData(0, 0, w, h).data
    for (let p = 0; p < w * h; p += stride) {
      const k = p * 4
      samples[o++] = data[k]
      samples[o++] = data[k + 1]
      samples[o++] = data[k + 2]
      samples[o++] = 255
    }
    await nextTick()
    if (signal?.aborted)
      throw new DOMException('Export cancelled', 'AbortError')
  }
  // 255 real colours + one reserved transparent slot for frame differencing.
  const base = quantize(samples.subarray(0, o), 255)
  const transparentIndex = base.length
  const palette = [...base, [0, 0, 0]]

  const gif = GIFEncoder()
  let prev: Uint8Array | null = null
  for (let i = 0; i < frameCount; i++) {
    if (signal?.aborted)
      throw new DOMException('Export cancelled', 'AbortError')
    drawFrame(ctx, timeAt(i), format)
    const { data } = ctx.getImageData(0, 0, w, h)
    dither(data, w, h)
    const index = applyPalette(data, base)
    if (!prev) {
      gif.writeFrame(index, w, h, {
        palette,
        delay: FRAME_MS,
        repeat: 0,
        dispose: 1,
      })
    } else {
      // Pixels identical to the previous frame become transparent, so only the
      // moving parts of the diagram cost bytes (~10× smaller files).
      const delta = index.slice()
      for (let k = 0; k < delta.length; k++)
        if (index[k] === prev[k]) delta[k] = transparentIndex
      gif.writeFrame(delta, w, h, {
        delay: FRAME_MS,
        transparent: true,
        transparentIndex,
        dispose: 1,
      })
    }
    prev = index
    onProgress?.({ phase: 'frames', value: (i + 1) / frameCount })
    if (i % 2 === 1) await nextTick()
  }
  gif.finish()
  onProgress?.({ phase: 'done', value: 1 })
  const bytes = gif.bytes()
  return new Blob([bytes.slice().buffer as ArrayBuffer], { type: 'image/gif' })
}
