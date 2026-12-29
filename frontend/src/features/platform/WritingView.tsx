import { useRef, useState } from 'react'
import { ApiError } from '../../api/client'
import { writing, type QualityIssue, type Section, type WritingDoc } from '../../api/platform'
import { Alert, Badge, JobProgress, PaperPicker } from './common'
import { useAction, useLoad, when } from './hooks'

const KIND_LABEL: Record<WritingDoc['kind'], string> = {
  proposal: 'Research proposal',
  literature_review: 'Literature review',
  manuscript: 'Manuscript',
}
const STYLES = ['apa', 'ieee', 'mla', 'harvard', 'vancouver', 'chicago']
const TEMPLATES = ['generic', 'ieee', 'acm', 'springer']
const ACTIONS: [string, string][] = [
  ['paraphrase', 'Paraphrase'],
  ['clarity', 'Improve clarity'],
  ['academic', 'Academic tone'],
  ['concise', 'Shorten'],
  ['expand', 'Expand'],
  ['grammar', 'Fix grammar'],
  ['transitions', 'Improve transitions'],
]

export interface ProposalSeed {
  gapId: string
  title: string
}

/** WRITE: proposals, literature reviews and manuscripts with grounded citations. */
export function WritingView({ seed }: { seed?: ProposalSeed | null }) {
  const docs = useLoad(() => writing.list(), [])
  const [openId, setOpenId] = useState<string | null>(null)
  const [creating, setCreating] = useState(!!seed)
  const [job, setJob] = useState<string | null>(null)
  return (
    <div className="view pf-view">
      <div className="pf-row">
        <button type="button" className="btn btn-dark btn-sm" onClick={() => setCreating(!creating)}>
          {creating ? 'Cancel' : '+ New document'}
        </button>
        {(docs.data ?? []).map((d) => (
          <button
            key={d.id}
            type="button"
            className={`btn btn-sm btn-pill ${d.id === openId ? 'btn-dark' : 'btn-light'}`}
            onClick={() => {
              setOpenId(d.id)
              setCreating(false)
            }}
            title={KIND_LABEL[d.kind]}
          >
            {d.title}
          </button>
        ))}
      </div>
      <Alert>{docs.error}</Alert>
      {creating && (
        <CreateDoc
          seed={seed}
          onCreated={(id, jobId) => {
            setCreating(false)
            setOpenId(id)
            setJob(jobId)
            docs.reload()
          }}
        />
      )}
      {openId && !creating && (
        <Editor
          key={openId}
          docId={openId}
          job={job}
          onJob={setJob}
          onDeleted={() => {
            setOpenId(null)
            docs.reload()
          }}
        />
      )}
      {!openId && !creating && docs.data?.length === 0 && <p className="empty">No documents yet.</p>}
    </div>
  )
}

function CreateDoc({ seed, onCreated }: { seed?: ProposalSeed | null; onCreated: (id: string, job: string | null) => void }) {
  const [kind, setKind] = useState<WritingDoc['kind']>(seed ? 'proposal' : 'literature_review')
  const [title, setTitle] = useState(seed ? `Proposal: ${seed.title}` : '')
  const [topic, setTopic] = useState(seed?.title ?? '')
  const [papers, setPapers] = useState<string[]>([])
  const [style, setStyle] = useState('apa')
  const [template, setTemplate] = useState('generic')
  const [busy, error, run] = useAction()
  const generate = kind !== 'manuscript'
  return (
    <section className="pf-card glass pf-form" aria-label="New document">
      <label>
        Type
        <select value={kind} onChange={(e) => setKind(e.target.value as WritingDoc['kind'])}>
          {Object.entries(KIND_LABEL).map(([k, label]) => (
            <option key={k} value={k}>
              {label}
            </option>
          ))}
        </select>
      </label>
      <label>
        Title
        <input value={title} onChange={(e) => setTitle(e.target.value)} />
      </label>
      {generate && (
        <label>
          Topic
          <input value={topic} onChange={(e) => setTopic(e.target.value)} placeholder="What the document is about" />
        </label>
      )}
      {seed && kind === 'proposal' && <p className="notice small">The research gap “{seed.title}” and its evidence will form the gap section.</p>}
      <PaperPicker selected={papers} onChange={setPapers} max={25} label={generate ? 'Source papers (the text is written only from these)' : 'Papers you will cite'} />
      <div className="pf-row">
        <label className="pf-label">
          Citation style
          <select className="pf-select" value={style} onChange={(e) => setStyle(e.target.value)}>
            {STYLES.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </label>
        <label className="pf-label">
          Template
          <select className="pf-select" value={template} onChange={(e) => setTemplate(e.target.value)}>
            {TEMPLATES.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </label>
      </div>
      <Alert>{error}</Alert>
      <button
        type="button"
        className="btn btn-dark"
        disabled={busy || !title.trim() || (generate && papers.length === 0)}
        onClick={() =>
          run(async () => {
            const doc = await writing.create({
              kind,
              title: title.trim(),
              topic: topic.trim() || undefined,
              paper_ids: papers,
              citation_style: style,
              template,
              gap_id: kind === 'proposal' ? (seed?.gapId ?? null) : null,
              generate,
            })
            onCreated(doc.id, doc.generation_job?.job_id ?? null)
          })
        }
      >
        {generate ? 'Create and draft from sources' : 'Create'}
      </button>
    </section>
  )
}

function Editor({ docId, job, onJob, onDeleted }: { docId: string; job: string | null; onJob: (id: string | null) => void; onDeleted: () => void }) {
  const loaded = useLoad(() => writing.get(docId), [docId])
  const doc = loaded.data
  if (!doc) return <Alert>{loaded.error}</Alert>
  // Keyed by version: a newly loaded version (after saving or regenerating) starts a fresh edit buffer.
  return <DocEditor key={doc.version} doc={doc} reload={loaded.reload} job={job} onJob={onJob} onDeleted={onDeleted} />
}

function DocEditor({
  doc,
  reload,
  job,
  onJob,
  onDeleted,
}: {
  doc: WritingDoc
  reload: () => void
  job: string | null
  onJob: (id: string | null) => void
  onDeleted: () => void
}) {
  const docId = doc.id
  const [sections, setSections] = useState<Section[]>(doc.sections ?? [])
  const [dirty, setDirty] = useState(false)
  const [conflict, setConflict] = useState<string | null>(null)
  const [quality, setQuality] = useState<{ issues: QualityIssue[]; stats: Record<string, number>; note: string } | null>(null)
  const [busy, error, run] = useAction()
  const lastFocused = useRef<HTMLTextAreaElement | null>(null)

  const save = () =>
    run(async () => {
      if (!doc) return
      try {
        await writing.update(docId, { version: doc.version, sections })
        setDirty(false)
        setConflict(null)
        reload()
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) setConflict(err.message)
        else throw err
      }
    })

  const edit = (index: number, patch: Partial<Section>) => {
    setSections(sections.map((s, i) => (i === index ? { ...s, ...patch, edited: patch.content !== undefined ? true : s.edited } : s)))
    setDirty(true)
  }

  return (
    <div className="pf-grid" style={{ gridTemplateColumns: 'minmax(0, 1fr) minmax(260px, 320px)' }}>
      <section className="pf-card glass" aria-label="Document editor">
        <div className="pf-row spread">
          <div>
            <h2 className="section-head">{doc.title}</h2>
            <span className="pf-meta">
              {KIND_LABEL[doc.kind]} · version {doc.version} · {doc.citation_style.toUpperCase()} · {doc.template} template · updated {when(doc.updated_at)}
            </span>
          </div>
          <div className="pf-row">
            <button type="button" className="btn btn-dark btn-sm" disabled={busy || !dirty} onClick={save}>
              {dirty ? 'Save' : 'Saved'}
            </button>
            {doc.kind !== 'manuscript' && (
              <button
                type="button"
                className="btn btn-light btn-sm"
                disabled={busy || !!job || dirty}
                title="Regenerates sections you have not edited"
                onClick={() => run(async () => onJob((await writing.generate(docId)).job_id))}
              >
                Regenerate drafts
              </button>
            )}
          </div>
        </div>
        {job && (
          <JobProgress
            jobId={job}
            onDone={() => {
              onJob(null)
              reload()
            }}
          />
        )}
        {doc.generation?.status === 'failed' && <Alert>Generation failed: {doc.generation.error}</Alert>}
        {conflict && (
          <p role="alert" className="alert">
            {conflict}{' '}
            <button type="button" className="btn btn-text btn-sm" onClick={() => { setConflict(null); reload() }}>
              Reload the latest version (your unsaved edits will be lost)
            </button>
          </p>
        )}
        <Alert>{error}</Alert>
        <p className="faint small">
          Citations are stored as <span className="mono">[[cite:paper-id]]</span> markers and formatted on export. Generated text is written only from the
          selected papers; check each statement against its sources.
        </p>
        {sections.map((s, i) => (
          <div key={s.id} className="pf-section-editor">
            <div className="pf-row spread">
              <input className="pf-input" value={s.heading} onChange={(e) => edit(i, { heading: e.target.value })} aria-label={`Heading of section ${i + 1}`} style={{ fontWeight: 600, flex: 1 }} />
              <div className="pf-row">
                {s.generated && !s.edited && <Badge>AI draft</Badge>}
                {s.edited && <Badge tone="ok">edited</Badge>}
                {s.kind === 'planning' && <Badge tone="warn">suggestion</Badge>}
                <button type="button" className="btn btn-text btn-sm" aria-label={`Remove section ${s.heading}`} onClick={() => { setSections(sections.filter((_, j) => j !== i)); setDirty(true) }}>
                  ×
                </button>
              </div>
            </div>
            <textarea
              className="pf-textarea"
              rows={Math.min(18, Math.max(4, Math.ceil(s.content.length / 90)))}
              value={s.content}
              onFocus={(e) => (lastFocused.current = e.currentTarget)}
              onChange={(e) => edit(i, { content: e.target.value })}
              aria-label={`Content of ${s.heading || `section ${i + 1}`}`}
            />
            {s.notes.map((n) => (
              <span key={n} className="faint small">
                {n}
              </span>
            ))}
          </div>
        ))}
        <button
          type="button"
          className="btn btn-light btn-sm"
          onClick={() => {
            setSections([...sections, { id: crypto.randomUUID(), key: null, heading: 'New section', content: '', kind: 'manual', generated: false, edited: true, notes: [] }])
            setDirty(true)
          }}
        >
          + Add section
        </button>
        {doc.rendered && doc.rendered.references.length > 0 && (
          <>
            <h3 className="section-head">References ({doc.citation_style.toUpperCase()})</h3>
            <ol className="small">
              {doc.rendered.references.map((r) => (
                <li key={r.id}>{r.text}</li>
              ))}
            </ol>
          </>
        )}
        {doc.rendered && doc.rendered.missing_citations.length > 0 && (
          <p className="alert small">{doc.rendered.missing_citations.length} citation(s) point to papers that are no longer available.</p>
        )}
      </section>

      <aside className="pf-view">
        <section className="pf-card glass" aria-label="Export">
          <h3 className="section-head">Export</h3>
          <div className="pf-row">
            {(['docx', 'pdf', 'latex', 'markdown'] as const).map((fmt) => (
              <button key={fmt} type="button" className="btn btn-light btn-sm" disabled={dirty} onClick={() => run(() => writing.export(docId, fmt))}>
                {fmt === 'latex' ? 'LaTeX (.zip)' : fmt.toUpperCase()}
              </button>
            ))}
          </div>
          {dirty && <span className="faint small">Save before exporting.</span>}
          <button type="button" className="btn btn-light btn-sm" disabled={dirty || busy} onClick={() => run(async () => setQuality(await writing.quality(docId)))}>
            Run quality check
          </button>
          <button
            type="button"
            className="btn btn-text btn-sm btn-danger-text"
            onClick={() => window.confirm(`Delete “${doc.title}”?`) && run(async () => { await writing.remove(docId); onDeleted() })}
          >
            Delete document
          </button>
        </section>
        {quality && (
          <section className="pf-card glass" aria-label="Quality check">
            <h3 className="section-head">Quality check</h3>
            <span className="pf-meta">
              {quality.stats.words} words · {quality.stats.citations} citations · {quality.stats.distinct_sources} sources
            </span>
            <ul className="pf-list">
              {quality.issues.map((issue, i) => (
                <li key={i} className="pf-item">
                  <Badge tone={issue.severity === 'error' ? 'bad' : issue.severity === 'warning' ? 'warn' : 'muted'}>{issue.type.replace('_', ' ')}</Badge>
                  <span className="small">
                    {issue.section ? `${issue.section}: ` : ''}
                    {issue.message}
                  </span>
                  {issue.excerpt && <span className="pf-quote">{issue.excerpt}</span>}
                </li>
              ))}
            </ul>
            {quality.issues.length === 0 && <span className="text-ok small">No issues found.</span>}
            <span className="faint small">{quality.note}</span>
          </section>
        )}
        <Assistant getSelection={() => {
          const el = lastFocused.current
          return el ? el.value.slice(el.selectionStart, el.selectionEnd) : ''
        }} />
      </aside>
    </div>
  )
}

function Assistant({ getSelection }: { getSelection: () => string }) {
  const [text, setText] = useState('')
  const [action, setAction] = useState('clarity')
  const [out, setOut] = useState<{ suggestion: string; notes: string[]; warnings: string[] } | null>(null)
  const [cites, setCites] = useState<Awaited<ReturnType<typeof writing.suggestCitations>> | null>(null)
  const [busy, error, run] = useAction()
  return (
    <section className="pf-card glass pf-form" aria-label="Writing assistant">
      <h3 className="section-head">Writing assistant</h3>
      <button type="button" className="btn btn-light btn-sm" onClick={() => setText(getSelection())}>
        Use selected text
      </button>
      <textarea value={text} onChange={(e) => setText(e.target.value)} placeholder="Paste or select text from the editor" aria-label="Assistant input" />
      <div className="pf-row">
        <select className="pf-select" value={action} onChange={(e) => setAction(e.target.value)} aria-label="Assistant action">
          {ACTIONS.map(([k, label]) => (
            <option key={k} value={k}>
              {label}
            </option>
          ))}
        </select>
        <button type="button" className="btn btn-dark btn-sm" disabled={busy || text.trim().length < 10} onClick={() => run(async () => setOut(await writing.assist(action, text)))}>
          Suggest
        </button>
        <button type="button" className="btn btn-light btn-sm" disabled={busy || text.trim().length < 10} onClick={() => run(async () => setCites(await writing.suggestCitations(text)))}>
          Find sources
        </button>
      </div>
      <Alert>{error}</Alert>
      {out && (
        <div className="pf-item">
          <p className="pf-pre">{out.suggestion}</p>
          {out.warnings.map((w) => (
            <span key={w} className="text-bad small">
              ⚠ {w}
            </span>
          ))}
          {out.notes.map((n) => (
            <span key={n} className="faint small">
              {n}
            </span>
          ))}
          <button type="button" className="btn btn-light btn-sm" onClick={() => navigator.clipboard?.writeText(out.suggestion)}>
            Copy suggestion
          </button>
        </div>
      )}
      {cites && (
        <div className="pf-list">
          {cites.suggestions.map((c) => (
            <div key={c.paper_id + c.page_start} className="pf-item">
              <span className="pf-title">{c.paper_title}</span>
              <span className="pf-quote">{c.passage.slice(0, 300)}</span>
              <button type="button" className="btn btn-light btn-sm" onClick={() => navigator.clipboard?.writeText(c.marker)}>
                Copy citation marker
              </button>
            </div>
          ))}
          <span className="faint small">{cites.note}</span>
        </div>
      )}
    </section>
  )
}
