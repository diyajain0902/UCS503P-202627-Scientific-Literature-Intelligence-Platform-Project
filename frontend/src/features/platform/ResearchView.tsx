import { useState } from 'react'
import { formatPages } from '../../api/client'
import { research, type Citation, type GapReport, type ResearchAnalysis } from '../../api/platform'
import { Alert, Badge, Cites, JobProgress, PaperPicker, Tabs } from './common'
import { useAction, useLoad, when } from './hooks'

type Tab = 'methodology' | 'evidence' | 'trends' | 'gaps'

/** UNDERSTAND + INNOVATE: methodology comparison, evidence analysis, trends, research gaps. */
export function ResearchView({ onWriteProposal }: { onWriteProposal?: (gapId: string, title: string) => void }) {
  const [tab, setTab] = useState<Tab>('methodology')
  return (
    <div className="view pf-view">
      <Tabs
        label="Research tools"
        value={tab}
        onChange={setTab}
        options={[
          ['methodology', 'Methodology comparison'],
          ['evidence', 'Evidence & contradictions'],
          ['trends', 'Trends'],
          ['gaps', 'Research gaps'],
        ]}
      />
      {tab === 'methodology' && <AnalysisTool kind="methodology_comparison" />}
      {tab === 'evidence' && <AnalysisTool kind="evidence" />}
      {tab === 'trends' && <Trends />}
      {tab === 'gaps' && <Gaps onWriteProposal={onWriteProposal} />}
    </div>
  )
}

function AnalysisTool({ kind }: { kind: 'methodology_comparison' | 'evidence' }) {
  const history = useLoad(() => research.analyses(kind), [kind])
  const [papers, setPapers] = useState<string[]>([])
  const [question, setQuestion] = useState('')
  const [job, setJob] = useState<{ jobId: string; analysisId: string } | null>(null)
  const [openId, setOpenId] = useState<string | null>(null)
  const [busy, error, run] = useAction()
  const isEvidence = kind === 'evidence'
  const ready = isEvidence ? papers.length >= 1 && question.trim().length >= 5 : papers.length >= 2

  return (
    <div className="pf-grid">
      <section className="pf-card glass pf-form" aria-label="New analysis">
        <h2 className="section-head">{isEvidence ? 'Evidence analysis' : 'Compare methodologies'}</h2>
        <p className="faint small">
          {isEvidence
            ? 'Asks each paper what it reports on a question. Stances count only when the quoted sentence is found in the paper.'
            : 'Extracts 13 methodology fields with page citations and lists what is shared, what differs and what is not reported.'}
        </p>
        {isEvidence && (
          <label>
            Question or claim
            <input value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="e.g. Does model depth improve accuracy?" />
          </label>
        )}
        <PaperPicker selected={papers} onChange={setPapers} max={isEvidence ? 20 : 12} />
        <button
          type="button"
          className="btn btn-dark"
          disabled={busy || !ready || !!job}
          onClick={() =>
            run(async () => {
              const out = isEvidence ? await research.evidence(question.trim(), papers) : await research.compare(papers)
              setJob({ jobId: out.job_id, analysisId: out.analysis_id })
            })
          }
        >
          Run
        </button>
        {job && (
          <JobProgress
            jobId={job.jobId}
            onDone={() => {
              setOpenId(job.analysisId)
              setJob(null)
              history.reload()
            }}
          />
        )}
        <Alert>{error ?? history.error}</Alert>
        <h3 className="section-head">Previous</h3>
        <ul className="pf-list">
          {(history.data ?? []).map((a) => (
            <li key={a.id}>
              <button type="button" className={`pf-item selectable ${a.id === openId ? 'active' : ''}`} style={{ width: '100%' }} onClick={() => setOpenId(a.id)}>
                <span className="pf-title">{a.title}</span>
                <span className="pf-meta">
                  {a.status} · {when(a.created_at)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </section>
      {openId ? <AnalysisResult key={openId} analysisId={openId} /> : <section className="pf-card glass"><p className="empty">Run an analysis or open a previous one.</p></section>}
    </div>
  )
}

function AnalysisResult({ analysisId }: { analysisId: string }) {
  const data = useLoad(() => research.analysis(analysisId), [analysisId])
  const a: ResearchAnalysis | null = data.data
  if (!a) return <Alert>{data.error}</Alert>
  return (
    <section className="pf-card glass" aria-label="Analysis result">
      <div className="pf-row spread">
        <h2 className="section-head">{a.title}</h2>
        <Badge tone={a.status === 'completed' ? 'ok' : a.status === 'failed' ? 'bad' : 'warn'}>{a.status}</Badge>
      </div>
      {a.reason && <p className="notice small">{a.reason}</p>}
      {a.kind === 'methodology_comparison' && a.result && <Methodology result={a.result as unknown as MethodologyResult} />}
      {a.kind === 'evidence' && a.result && <Evidence result={a.result as unknown as EvidenceResult} />}
    </section>
  )
}

interface FieldCell {
  value: string
  status: string
  citations: Citation[]
}

interface MethodologyResult {
  fields: { key: string; label: string }[]
  papers: { paper_id: string; title: string; year: number | null; has_full_text: boolean; fields: Record<string, FieldCell> }[]
  shared: Record<string, string[]>
  caveats: string[]
  reproducibility: { paper_id: string; title: string; reported: number; of: number; not_reported: string[] }[]
  note: string
}

function Methodology({ result }: { result: MethodologyResult }) {
  return (
    <>
      {result.caveats.map((c) => (
        <p key={c} className="notice small">
          {c}
        </p>
      ))}
      <div className="pf-row">
        {Object.entries(result.shared).map(([key, names]) => (
          <Badge key={key} tone={names.length ? 'ok' : 'muted'}>
            shared {key}: {names.length ? names.join(', ') : 'none'}
          </Badge>
        ))}
      </div>
      <div className="pf-table-wrap">
        <table className="pf-table">
          <thead>
            <tr>
              <th>Field</th>
              {result.papers.map((p) => (
                <th key={p.paper_id}>{p.title}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {result.fields.map((f) => (
              <tr key={f.key}>
                <th scope="row">{f.label}</th>
                {result.papers.map((p) => {
                  const cell = p.fields[f.key]
                  return (
                    <td key={p.paper_id} className={`pf-cell is-${cell?.status ?? 'empty'}`}>
                      {cell ? cell.value : 'Not reported'}
                      {cell && <Cites citations={cell.citations} />}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h3 className="section-head">Reproducibility details reported</h3>
      <ul className="pf-list">
        {result.reproducibility.map((r) => (
          <li key={r.paper_id} className="pf-item">
            <span className="pf-title">
              {r.title}: {r.reported}/{r.of}
            </span>
            {r.not_reported.length > 0 && <span className="pf-meta">Not reported: {r.not_reported.join(', ')}</span>}
          </li>
        ))}
      </ul>
      <p className="faint small">{result.note}</p>
    </>
  )
}

interface EvidenceResult {
  question: string
  findings: {
    paper_id: string
    title: string
    year: number | null
    stance: string
    verified: boolean
    finding: string | null
    quote: string | null
    citation: Citation | null
    conditions: string | null
    note: string | null
  }[]
  tally: Record<string, number>
  consensus: string
  disagreements: { titles: string[]; explanation: string }[]
  note: string
}

const STANCE_TONE: Record<string, 'ok' | 'bad' | 'warn' | 'muted'> = {
  supports: 'ok',
  contradicts: 'bad',
  mixed: 'warn',
  not_addressed: 'muted',
  unverified: 'muted',
  error: 'bad',
}

function Evidence({ result }: { result: EvidenceResult }) {
  return (
    <>
      <p className="pf-title">“{result.question}”</p>
      <p>{result.consensus}</p>
      <div className="pf-row">
        {Object.entries(result.tally)
          .filter(([k, n]) => n > 0 && k !== 'analysed' && k !== 'with_evidence')
          .map(([k, n]) => (
            <Badge key={k} tone={STANCE_TONE[k]}>
              {n} {k.replace('_', ' ')}
            </Badge>
          ))}
      </div>
      {result.disagreements.map((d) => (
        <p key={d.titles.join('|')} className="notice small">
          <b>{d.titles.join(' vs ')}</b>: {d.explanation}
        </p>
      ))}
      <ul className="pf-list">
        {result.findings.map((f) => (
          <li key={f.paper_id} className="pf-item">
            <div className="pf-row spread">
              <span className="pf-title">{f.title}</span>
              <Badge tone={STANCE_TONE[f.stance]}>{f.stance.replace('_', ' ')}</Badge>
            </div>
            {f.finding && <span>{f.finding}</span>}
            {f.quote && (
              <blockquote className="pf-quote">
                {f.quote}
                {f.citation?.page_start ? ` (${formatPages(f.citation.page_start, f.citation.page_end ?? f.citation.page_start)})` : ''}
              </blockquote>
            )}
            {f.conditions && <span className="pf-meta">Conditions: {f.conditions}</span>}
            {f.note && <span className="faint small">{f.note}</span>}
          </li>
        ))}
      </ul>
      <p className="faint small">{result.note}</p>
    </>
  )
}

interface TrendsResult {
  collection: {
    papers: number
    with_full_text: number
    by_year: { year: number; count: number }[]
    top_terms: { term: string; count: number }[]
    emerging_terms: { term: string; recent: number; earlier: number }[]
    top_venues: { venue: string; count: number }[]
    top_authors: { author: string; count: number }[]
    methods: { name: string; total: number }[]
    datasets: { name: string; total: number }[]
  }
  external: { source: string; by_year?: { year: number; count: number }[]; note?: string; error?: string } | null
  notes: string[]
}

function Bars({ rows }: { rows: { year: number; count: number }[] }) {
  const max = Math.max(1, ...rows.map((r) => r.count))
  return (
    <div className="pf-list" role="list">
      {rows.map((r) => (
        <div key={r.year} role="listitem" className="pf-row small">
          <span className="mono" style={{ width: 44 }}>
            {r.year}
          </span>
          <span className="pf-progress" style={{ flex: 1 }}>
            <span style={{ width: `${(r.count / max) * 100}%` }} />
          </span>
          <span className="mono" style={{ width: 60, textAlign: 'right' }}>
            {r.count}
          </span>
        </div>
      ))}
    </div>
  )
}

function Trends() {
  const [topic, setTopic] = useState('')
  const [external, setExternal] = useState(true)
  const [result, setResult] = useState<TrendsResult | null>(null)
  const [busy, error, run] = useAction()
  const c = result?.collection
  return (
    <div className="pf-view">
      <form
        className="pf-card glass pf-row"
        onSubmit={(e) => {
          e.preventDefault()
          void run(async () => setResult((await research.trends(topic.trim(), external)) as unknown as TrendsResult))
        }}
      >
        <input className="pf-input" style={{ flex: 1 }} value={topic} onChange={(e) => setTopic(e.target.value)} placeholder="Topic (optional; empty = whole library)" aria-label="Trend topic" />
        <label className="pf-row small">
          <input type="checkbox" checked={external} onChange={(e) => setExternal(e.target.checked)} /> Include OpenAlex counts
        </label>
        <button type="submit" className="btn btn-dark btn-sm" disabled={busy}>
          {busy ? 'Analysing…' : 'Analyse trends'}
        </button>
      </form>
      <Alert>{error}</Alert>
      {result && c && (
        <div className="pf-grid">
          <section className="pf-card glass">
            <h2 className="section-head">Your collection</h2>
            <span className="pf-meta">
              {c.papers} papers · {c.with_full_text} with full text
            </span>
            <Bars rows={c.by_year} />
            <h3 className="section-head">Emerging terms</h3>
            <div className="pf-row">
              {c.emerging_terms.map((t) => (
                <Badge key={t.term}>
                  {t.term} {t.earlier}→{t.recent}
                </Badge>
              ))}
              {c.emerging_terms.length === 0 && <span className="faint small">Not enough years to compare.</span>}
            </div>
          </section>
          <section className="pf-card glass">
            <h3 className="section-head">Frequent terms</h3>
            <div className="pf-row">
              {c.top_terms.map((t) => (
                <Badge key={t.term} tone="muted">
                  {t.term} ({t.count})
                </Badge>
              ))}
            </div>
            <h3 className="section-head">Methods and datasets (from cited extractions)</h3>
            <div className="pf-row">
              {[...c.methods, ...c.datasets].map((m) => (
                <Badge key={m.name}>
                  {m.name} ({m.total})
                </Badge>
              ))}
              {c.methods.length + c.datasets.length === 0 && (
                <span className="faint small">None yet: run a matrix or methodology comparison to extract them.</span>
              )}
            </div>
            <h3 className="section-head">Top venues and authors</h3>
            <span className="small">{c.top_venues.map((v) => `${v.venue} (${v.count})`).join(' · ') || 'Not reported'}</span>
            <span className="small">{c.top_authors.map((a) => `${a.author} (${a.count})`).join(' · ')}</span>
            {result.external && (
              <>
                <h3 className="section-head">{result.external.source} (indicative only)</h3>
                {result.external.error ? <span className="text-bad small">{result.external.error}</span> : <Bars rows={result.external.by_year ?? []} />}
                {result.external.note && <span className="faint small">{result.external.note}</span>}
              </>
            )}
            {result.notes.map((n) => (
              <p key={n} className="faint small">
                {n}
              </p>
            ))}
          </section>
        </div>
      )}
    </div>
  )
}

function Gaps({ onWriteProposal }: { onWriteProposal?: (gapId: string, title: string) => void }) {
  const reports = useLoad(() => research.gapReports(), [])
  const [topic, setTopic] = useState('')
  const [papers, setPapers] = useState<string[]>([])
  const [job, setJob] = useState<{ jobId: string; reportId: string } | null>(null)
  const [openId, setOpenId] = useState<string | null>(null)
  const [busy, error, run] = useAction()
  return (
    <div className="pf-grid">
      <section className="pf-card glass pf-form" aria-label="New gap analysis">
        <h2 className="section-head">Find research gaps</h2>
        <p className="faint small">
          Groups the limitations and future work the papers state, and flags patterns across them. A gap here means “not covered by
          the analysed papers”, not proof that nobody has studied it.
        </p>
        <label>
          Topic
          <input value={topic} onChange={(e) => setTopic(e.target.value)} />
        </label>
        <PaperPicker selected={papers} onChange={setPapers} max={30} />
        <button
          type="button"
          className="btn btn-dark"
          disabled={busy || topic.trim().length < 3 || papers.length < 2 || !!job}
          onClick={() =>
            run(async () => {
              const out = await research.gaps(topic.trim(), papers)
              setJob({ jobId: out.job_id, reportId: out.report_id })
            })
          }
        >
          Analyse gaps
        </button>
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
        <Alert>{error ?? reports.error}</Alert>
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
      {openId ? <GapReportView key={openId} reportId={openId} onWriteProposal={onWriteProposal} /> : <section className="pf-card glass"><p className="empty">Run a gap analysis or open a previous report.</p></section>}
    </div>
  )
}

function GapReportView({ reportId, onWriteProposal }: { reportId: string; onWriteProposal?: (gapId: string, title: string) => void }) {
  const data = useLoad(() => research.gapReport(reportId), [reportId])
  const report: GapReport | null = data.data
  if (!report) return <Alert>{data.error}</Alert>
  return (
    <section className="pf-card glass" aria-label="Gap report">
      <h2 className="section-head">{report.title}</h2>
      {report.reason && <p className="notice small">{report.reason}</p>}
      {report.summary && <p>{report.summary}</p>}
      <ul className="pf-list">
        {(report.gaps ?? []).map((g) => (
          <li key={g.id} className="pf-item">
            <div className="pf-row spread">
              <span className="pf-title">{g.title}</span>
              <div className="pf-row">
                <Badge tone={g.gap_type === 'explicit' ? 'ok' : 'warn'}>{g.gap_type}</Badge>
                <Badge tone="muted">confidence {Math.round(g.confidence * 100)}%</Badge>
                {g.user_status && <Badge>{g.user_status}</Badge>}
              </div>
            </div>
            <span>{g.description}</span>
            {g.why_it_matters && <span className="small">Why it matters: {g.why_it_matters}</span>}
            {g.research_questions.length > 0 && (
              <ul className="small">
                {g.research_questions.map((rq) => (
                  <li key={rq}>{rq}</li>
                ))}
              </ul>
            )}
            {g.evidence.slice(0, 4).map((e, i) => (
              <blockquote key={i} className="pf-quote">
                {e.passage.slice(0, 300)}
                {e.paper_title ? ` — ${e.paper_title}` : ''}
                {e.page_start ? ` (${formatPages(e.page_start, e.page_end ?? e.page_start)})` : ''}
              </blockquote>
            ))}
            <span className="faint small">{g.novelty_note}</span>
            <div className="pf-row">
              <button type="button" className="btn btn-light btn-sm" onClick={() => research.reviewGap(g.id, 'accepted').then(data.reload)}>
                Accept
              </button>
              <button type="button" className="btn btn-light btn-sm" onClick={() => research.reviewGap(g.id, 'rejected').then(data.reload)}>
                Reject
              </button>
              {onWriteProposal && (
                <button type="button" className="btn btn-dark btn-sm" onClick={() => onWriteProposal(g.id, g.title)}>
                  Write a proposal from this gap
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
    </section>
  )
}
