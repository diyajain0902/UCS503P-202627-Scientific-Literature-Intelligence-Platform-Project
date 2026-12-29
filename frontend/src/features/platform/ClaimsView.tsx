import { useState } from 'react'
import { formatPages } from '../../api/client'
import { claims, writing, type ClaimItem, type ClaimReport, type Verdict } from '../../api/platform'
import { Alert, Badge, JobProgress, Tabs } from './common'
import { useAction, useLoad, when } from './hooks'

const VERDICTS: Verdict[] = ['SUPPORTED', 'PARTIALLY_SUPPORTED', 'CONTRADICTED', 'NOT_ENOUGH_EVIDENCE', 'CITATION_NOT_FOUND', 'CITATION_MISMATCH']
const TONE: Record<Verdict, 'ok' | 'warn' | 'bad' | 'muted'> = {
  SUPPORTED: 'ok',
  PARTIALLY_SUPPORTED: 'warn',
  CONTRADICTED: 'bad',
  NOT_ENOUGH_EVIDENCE: 'muted',
  CITATION_NOT_FOUND: 'bad',
  CITATION_MISMATCH: 'bad',
}
const label = (v: string) => v.toLowerCase().replaceAll('_', ' ')

/** WRITE: check that each cited claim is supported by the paper it cites. */
export function ClaimsView() {
  const reports = useLoad(() => claims.list(), [])
  const [openId, setOpenId] = useState<string | null>(null)
  const [job, setJob] = useState<{ jobId: string; reportId: string } | null>(null)
  return (
    <div className="view pf-view">
      <div className="pf-grid">
        <div className="pf-view">
          <NewReport onStarted={(jobId, reportId) => setJob({ jobId, reportId })} />
          {job && (
            <JobProgress
              jobId={job.jobId}
              onDone={() => {
                setOpenId(job.reportId)
                setJob(null)
                reports.reload()
              }}
            />
          )}
          <section className="pf-card glass" aria-label="Previous reports">
            <h2 className="section-head">Reports</h2>
            <Alert>{reports.error}</Alert>
            <ul className="pf-list">
              {(reports.data ?? []).map((r) => (
                <li key={r.id}>
                  <button type="button" className={`pf-item selectable ${r.id === openId ? 'active' : ''}`} style={{ width: '100%' }} onClick={() => setOpenId(r.id)}>
                    <span className="pf-title">{r.title}</span>
                    <span className="pf-meta">
                      {r.status} · {when(r.created_at)}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        </div>
        {openId ? (
          <Report key={openId} reportId={openId} onDeleted={() => { setOpenId(null); reports.reload() }} />
        ) : (
          <section className="pf-card glass">
            <p className="empty">
              Paste a draft, upload a manuscript or pick one of your documents. Each sentence with a citation is checked against the cited
              paper's full text in your library.
            </p>
          </section>
        )}
      </div>
    </div>
  )
}

function NewReport({ onStarted }: { onStarted: (jobId: string, reportId: string) => void }) {
  const [source, setSource] = useState<'text' | 'file' | 'draft'>('text')
  const [title, setTitle] = useState('Claim check')
  const [text, setText] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [docId, setDocId] = useState('')
  const docs = useLoad(() => (source === 'draft' ? writing.list() : Promise.resolve([])), [source])
  const [busy, error, run] = useAction()
  const ready = source === 'text' ? text.trim().length >= 30 : source === 'file' ? !!file : !!docId
  return (
    <section className="pf-card glass pf-form" aria-label="New claim check">
      <h2 className="section-head">Verify claims</h2>
      <Tabs label="Source" value={source} onChange={setSource} options={[['text', 'Paste text'], ['file', 'Upload'], ['draft', 'My document']]} />
      <label>
        Title
        <input value={title} onChange={(e) => setTitle(e.target.value)} />
      </label>
      {source === 'text' && (
        <textarea
          rows={10}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={'Text with citations such as [1] or (Smith et al., 2020), followed by a "References" section.'}
          aria-label="Manuscript text"
        />
      )}
      {source === 'file' && (
        <label>
          PDF, DOCX, TXT, Markdown or LaTeX (max 20 MB)
          <input type="file" accept=".pdf,.docx,.txt,.md,.tex" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
      )}
      {source === 'draft' && (
        <select value={docId} onChange={(e) => setDocId(e.target.value)} aria-label="Document">
          <option value="">Choose a document…</option>
          {(docs.data ?? []).map((d) => (
            <option key={d.id} value={d.id}>
              {d.title}
            </option>
          ))}
        </select>
      )}
      <Alert>{error}</Alert>
      <button
        type="button"
        className="btn btn-dark"
        disabled={busy || !ready}
        onClick={() =>
          run(async () => {
            const out =
              source === 'text'
                ? await claims.fromText(title, text)
                : source === 'file' && file
                  ? await claims.upload(title, file)
                  : await claims.fromDocument(title, docId)
            onStarted(out.job_id, out.report_id)
          })
        }
      >
        Check claims
      </button>
      <span className="faint small">Your text is processed by the configured model only; it is not sent to external AI providers unless your administrator configured one.</span>
    </section>
  )
}

function Report({ reportId, onDeleted }: { reportId: string; onDeleted: () => void }) {
  const data = useLoad(() => claims.get(reportId), [reportId])
  const [filter, setFilter] = useState<Verdict | 'all'>('all')
  const [busy, error, run] = useAction()
  const report: ClaimReport | null = data.data
  if (!report) return <Alert>{data.error}</Alert>
  const items = (report.items ?? []).filter((i) => filter === 'all' || i.final_verdict === filter)
  return (
    <section className="pf-card glass" aria-label="Claim report">
      <div className="pf-row spread">
        <h2 className="section-head">{report.title}</h2>
        <div className="pf-row">
          <button type="button" className="btn btn-light btn-sm" disabled={busy} onClick={() => run(() => claims.export(reportId))}>
            Export CSV
          </button>
          <button type="button" className="btn btn-text btn-sm btn-danger-text" onClick={() => window.confirm('Delete this report?') && run(async () => { await claims.remove(reportId); onDeleted() })}>
            Delete
          </button>
        </div>
      </div>
      {report.reason && <p className="faint small">{report.reason}</p>}
      <Alert>{error}</Alert>
      <div className="pf-row">
        <button type="button" className={`btn btn-sm btn-pill ${filter === 'all' ? 'btn-dark' : 'btn-light'}`} onClick={() => setFilter('all')}>
          All ({report.items?.length ?? 0})
        </button>
        {VERDICTS.filter((v) => report.summary[v]).map((v) => (
          <button key={v} type="button" className={`btn btn-sm btn-pill ${filter === v ? 'btn-dark' : 'btn-light'}`} onClick={() => setFilter(v)}>
            {label(v)} ({report.summary[v]})
          </button>
        ))}
      </div>
      <ul className="pf-list">
        {items.map((item) => (
          <ClaimRow key={item.id} item={item} onChanged={data.reload} />
        ))}
      </ul>
      <p className="faint small">{report.note}</p>
    </section>
  )
}

function ClaimRow({ item, onChanged }: { item: ClaimItem; onChanged: () => void }) {
  const [override, setOverride] = useState<Verdict | ''>(item.human_verdict ?? '')
  const [note, setNote] = useState(item.human_note ?? '')
  const [busy, error, run] = useAction()
  return (
    <li className="pf-item">
      <div className="pf-row spread">
        <span>
          {item.claim_text} <span className="faint small">{item.citation_text}</span>
        </span>
        <div className="pf-row">
          <Badge tone={TONE[item.final_verdict]}>{label(item.final_verdict)}</Badge>
          <Badge tone="muted">{Math.round(item.confidence * 100)}%</Badge>
        </div>
      </div>
      {item.human_verdict && <span className="small">Reviewer changed the verdict from “{label(item.verdict)}”.</span>}
      <span className="small">{item.explanation}</span>
      {item.evidence
        .filter((e) => e.decisive)
        .map((e) => (
          <blockquote key={e.chunk_id} className="pf-quote">
            {e.text?.slice(0, 500)} — {e.paper_title}
            {e.page_start ? ` (${formatPages(e.page_start, e.page_end ?? e.page_start)})` : ''}
          </blockquote>
        ))}
      {item.evidence.length > 0 && (
        <details>
          <summary className="small">All retrieved passages ({item.evidence.length})</summary>
          {item.evidence.map((e) => (
            <blockquote key={e.chunk_id} className="pf-quote">
              {e.text?.slice(0, 400)} {e.page_start ? `(${formatPages(e.page_start, e.page_end ?? e.page_start)})` : ''}
            </blockquote>
          ))}
        </details>
      )}
      {item.suggested_correction && <span className="notice small">{item.suggested_correction}</span>}
      <div className="pf-row">
        <select className="pf-select" value={override} onChange={(e) => setOverride(e.target.value as Verdict | '')} aria-label="Reviewer verdict">
          <option value="">Keep automated verdict</option>
          {VERDICTS.map((v) => (
            <option key={v} value={v}>
              {label(v)}
            </option>
          ))}
        </select>
        <input className="pf-input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Reviewer note" aria-label="Reviewer note" style={{ flex: 1 }} />
        <button type="button" className="btn btn-light btn-sm" disabled={busy} onClick={() => run(async () => { await claims.review(item.id, override || null, note.trim() || null); onChanged() })}>
          Save review
        </button>
      </div>
      <Alert>{error}</Alert>
    </li>
  )
}
