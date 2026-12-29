import { useCallback, useEffect, useRef, useState } from 'react'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import { apiUrl, errorMessage } from '../../api/client'
import { annotations, type Annotation } from '../../api/platform'
import { Alert, Badge } from './common'
import { useAction, useLibrary, useLoad, when } from './hooks'

const MAX_SCALE = 1.6

/** ORGANISE: read a stored PDF with highlights, notes, bookmarks and threaded comments. */
export function ReaderView({ initialPaperId }: { initialPaperId?: string | null }) {
  const { papers } = useLibrary()
  const [paperId, setPaperId] = useState<string>(initialPaperId ?? '')
  const withText = papers.filter((p) => p.chunk_count > 0)
  return (
    <div className="view pf-view">
      <select className="pf-select" value={paperId} onChange={(e) => setPaperId(e.target.value)} aria-label="Paper to read">
        <option value="">Choose a paper with a stored PDF…</option>
        {withText.map((p) => (
          <option key={p.id} value={p.id}>
            {p.title}
          </option>
        ))}
      </select>
      {paperId ? <Reader key={paperId} paperId={paperId} /> : <p className="empty">Pick a paper to open it.</p>}
    </div>
  )
}

function Reader({ paperId }: { paperId: string }) {
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const notes = useLoad(() => annotations.list(paperId), [paperId])
  const [pending, setPending] = useState<{ page: number; text: string; rects: Annotation['rects'] } | null>(null)
  const [comment, setComment] = useState('')
  const [busy, error, run] = useAction()
  const pageRefs = useRef<Map<number, HTMLDivElement>>(new Map())
  const [width, setWidth] = useState(0)
  const pane = useRef<ResizeObserver | null>(null)
  const measure = useCallback((el: HTMLElement | null) => {
    pane.current?.disconnect()
    if (!el) return
    const observer = new ResizeObserver(() => setWidth(Math.max(200, el.clientWidth - 32)))
    observer.observe(el)
    pane.current = observer
  }, [])

  useEffect(() => {
    let live = true
    let doc: PDFDocumentProxy | null = null
    void (async () => {
      try {
        const pdfjs = await import('pdfjs-dist')
        const worker = await import('pdfjs-dist/build/pdf.worker.min.mjs?url')
        pdfjs.GlobalWorkerOptions.workerSrc = worker.default
        doc = await pdfjs.getDocument({ url: apiUrl(`/papers/${encodeURIComponent(paperId)}/pdf`), withCredentials: true }).promise
        if (live) setPdf(doc)
      } catch (err) {
        if (live) setLoadError(errorMessage(err).includes('404') || errorMessage(err).includes('Missing') ? 'No stored PDF for this paper.' : errorMessage(err))
      }
    })()
    return () => {
      live = false
      void doc?.loadingTask.destroy()
    }
  }, [paperId])

  const onSelect = useCallback(() => {
    const selection = window.getSelection()
    if (!selection || selection.isCollapsed) return
    const text = selection.toString().trim()
    if (!text) return
    const range = selection.getRangeAt(0)
    const pageEl = (range.startContainer.parentElement?.closest('[data-page]') ?? null) as HTMLElement | null
    if (!pageEl) return
    const page = Number(pageEl.dataset.page)
    const box = pageEl.getBoundingClientRect()
    const rects = Array.from(range.getClientRects())
      .filter((r) => r.width > 1 && r.height > 1)
      .slice(0, 200)
      .map((r) => ({
        x: clamp((r.left - box.left) / box.width),
        y: clamp((r.top - box.top) / box.height),
        w: Math.max(0.001, Math.min(1, r.width / box.width)),
        h: Math.max(0.001, Math.min(1, r.height / box.height)),
      }))
    setPending({ page, text: text.slice(0, 10000), rects })
  }, [])

  const save = (kind: Annotation['kind']) =>
    run(async () => {
      if (!pending) return
      await annotations.create({
        paper_id: paperId,
        kind,
        page: pending.page,
        selected_text: pending.text,
        rects: pending.rects,
        body: comment.trim() || null,
        color: kind === 'highlight' ? 'yellow' : null,
      })
      setPending(null)
      setComment('')
      window.getSelection()?.removeAllRanges()
      notes.reload()
    })

  const top = (notes.data ?? []).filter((a) => !a.parent_id)
  const replies = (id: string) => (notes.data ?? []).filter((a) => a.parent_id === id)

  return (
    <div className="pf-grid" style={{ gridTemplateColumns: 'minmax(0, 1fr) minmax(260px, 340px)' }}>
      <section ref={measure} className="pf-card glass" style={{ overflow: 'auto', maxHeight: '80vh' }} onMouseUp={onSelect} aria-label="PDF">
        <Alert>{loadError}</Alert>
        {!pdf && !loadError && <p className="faint">Loading PDF…</p>}
        {pdf &&
          width > 0 &&
          Array.from({ length: pdf.numPages }, (_, i) => i + 1).map((n) => (
            <Page
              key={n}
              pdf={pdf}
              number={n}
              width={width}
              highlights={top.filter((a) => a.page === n && a.rects.length > 0)}
              register={(el) => (el ? pageRefs.current.set(n, el) : pageRefs.current.delete(n))}
            />
          ))}
      </section>
      <aside className="pf-view">
        {pending && (
          <section className="pf-card glass-strong pf-form" aria-label="New annotation">
            <span className="small">
              Page {pending.page}: “{pending.text.slice(0, 160)}
              {pending.text.length > 160 ? '…' : ''}”
            </span>
            <textarea value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Note or comment (optional; @mention workspace members)" aria-label="Annotation note" />
            <div className="pf-row">
              <button type="button" className="btn btn-dark btn-sm" disabled={busy} onClick={() => save('highlight')}>
                Highlight
              </button>
              <button type="button" className="btn btn-light btn-sm" disabled={busy || !comment.trim()} onClick={() => save('note')}>
                Add note
              </button>
              <button type="button" className="btn btn-light btn-sm" disabled={busy} onClick={() => save('bookmark')}>
                Bookmark
              </button>
              <button type="button" className="btn btn-text btn-sm" onClick={() => setPending(null)}>
                Cancel
              </button>
            </div>
          </section>
        )}
        <Alert>{error ?? notes.error}</Alert>
        <section className="pf-card glass" aria-label="Annotations">
          <h3 className="section-head">Annotations ({top.length})</h3>
          {top.length === 0 && <p className="faint small">Select text in the PDF to highlight it or add a note.</p>}
          <ul className="pf-list">
            {top
              .slice()
              .sort((a, b) => a.page - b.page)
              .map((a) => (
                <AnnotationItem
                  key={a.id}
                  annotation={a}
                  replies={replies(a.id)}
                  onJump={() => pageRefs.current.get(a.page)?.scrollIntoView({ behavior: 'smooth' })}
                  onChanged={notes.reload}
                />
              ))}
          </ul>
        </section>
      </aside>
    </div>
  )
}

function clamp(v: number) {
  return Math.max(0, Math.min(1, v))
}

function Page({
  pdf,
  number,
  width,
  highlights,
  register,
}: {
  pdf: PDFDocumentProxy
  number: number
  width: number
  highlights: Annotation[]
  register: (el: HTMLDivElement | null) => void
}) {
  const box = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const textLayer = useRef<HTMLDivElement>(null)
  const [size, setSize] = useState<{ w: number; h: number; scale: number } | null>(null)

  useEffect(() => {
    let cancelled = false
    const cleanups: (() => void)[] = []
    void (async () => {
      const pdfjs = await import('pdfjs-dist')
      const page = await pdf.getPage(number)
      const scale = Math.min(MAX_SCALE, width / page.getViewport({ scale: 1 }).width)
      const viewport = page.getViewport({ scale })
      if (cancelled || !canvas.current || !textLayer.current) return
      setSize({ w: viewport.width, h: viewport.height, scale })
      const ratio = window.devicePixelRatio || 1
      canvas.current.width = Math.floor(viewport.width * ratio)
      canvas.current.height = Math.floor(viewport.height * ratio)
      canvas.current.style.width = `${viewport.width}px`
      canvas.current.style.height = `${viewport.height}px`
      const task = page.render({
        canvas: canvas.current,
        viewport,
        transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : undefined,
      })
      cleanups.push(() => task.cancel())
      await task.promise.catch(() => undefined)
      if (cancelled) return
      textLayer.current.replaceChildren()
      const layer = new pdfjs.TextLayer({ textContentSource: page.streamTextContent(), container: textLayer.current, viewport })
      cleanups.push(() => layer.cancel())
      await layer.render().catch(() => undefined)
    })()
    return () => {
      cancelled = true
      cleanups.forEach((fn) => fn())
    }
  }, [pdf, number, width])

  return (
    <div
      ref={(el) => {
        box.current = el
        register(el)
      }}
      className="pf-pdf-page"
      data-page={number}
      style={{
        width: size?.w ?? width,
        height: size?.h ?? width * 1.3,
        ['--scale-factor' as string]: size?.scale ?? 1,
        ['--total-scale-factor' as string]: size?.scale ?? 1,
      }}
      aria-label={`Page ${number}`}
    >
      <canvas ref={canvas} />
      {highlights.flatMap((a) =>
        a.rects.map((r, i) => (
          <span
            key={`${a.id}-${i}`}
            className="pf-hl"
            title={a.body ?? a.selected_text ?? ''}
            style={{ left: `${r.x * 100}%`, top: `${r.y * 100}%`, width: `${r.w * 100}%`, height: `${r.h * 100}%` }}
          />
        )),
      )}
      <div ref={textLayer} className="textLayer" />
    </div>
  )
}

function AnnotationItem({
  annotation: a,
  replies,
  onJump,
  onChanged,
}: {
  annotation: Annotation
  replies: Annotation[]
  onJump: () => void
  onChanged: () => void
}) {
  const [reply, setReply] = useState('')
  const [busy, error, run] = useAction()
  return (
    <li className="pf-item">
      <div className="pf-row spread">
        <button type="button" className="btn-text small" onClick={onJump}>
          p. {a.page}
        </button>
        <div className="pf-row">
          <Badge tone={a.kind === 'highlight' ? 'warn' : undefined}>{a.kind}</Badge>
          {a.resolved && <Badge tone="ok">resolved</Badge>}
        </div>
      </div>
      {a.selected_text && <span className="pf-quote">{a.selected_text.slice(0, 300)}</span>}
      {a.body && <span className="small">{a.body}</span>}
      <span className="pf-meta">
        {a.author_name} · {when(a.created_at)}
      </span>
      {replies.map((r) => (
        <span key={r.id} className="small" style={{ marginLeft: 12 }}>
          <b>{r.author_name}:</b> {r.body}
        </span>
      ))}
      <div className="pf-row">
        <input className="pf-input" value={reply} onChange={(e) => setReply(e.target.value)} placeholder="Reply" aria-label="Reply" style={{ flex: 1 }} />
        <button
          type="button"
          className="btn btn-light btn-sm"
          disabled={busy || !reply.trim()}
          onClick={() =>
            run(async () => {
              await annotations.create({ paper_id: a.paper_id, kind: 'comment', page: a.page, body: reply.trim(), parent_id: a.id })
              setReply('')
              onChanged()
            })
          }
        >
          Reply
        </button>
        <button type="button" className="btn btn-text btn-sm" onClick={() => run(async () => { await annotations.update(a.id, { resolved: !a.resolved }); onChanged() })}>
          {a.resolved ? 'Reopen' : 'Resolve'}
        </button>
        <button type="button" className="btn btn-text btn-sm" onClick={() => run(async () => { await annotations.remove(a.id); onChanged() })}>
          Delete
        </button>
      </div>
      <Alert>{error}</Alert>
    </li>
  )
}
