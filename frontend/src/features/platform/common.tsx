import { useEffect, useState, type ReactNode } from 'react'
import { errorMessage, formatPages } from '../../api/client'
import { waitForJob, type BackgroundJob, type Citation } from '../../api/platform'
import { useLibrary } from './hooks'

export function Alert({ children }: { children: ReactNode }) {
  if (!children) return null
  return (
    <p role="alert" className="alert">
      {children}
    </p>
  )
}

/** Checkbox list of library papers with a filter box. */
export function PaperPicker({
  selected,
  onChange,
  max,
  label = 'Papers',
}: {
  selected: string[]
  onChange: (ids: string[]) => void
  max?: number
  label?: string
}) {
  const { papers, error } = useLibrary()
  const [filter, setFilter] = useState('')
  const shown = papers.filter((p) => p.title.toLowerCase().includes(filter.toLowerCase()))
  const toggle = (id: string) =>
    onChange(selected.includes(id) ? selected.filter((x) => x !== id) : [...selected, id])
  return (
    <div className="pf-label">
      <span>
        {label} ({selected.length}
        {max ? ` of max ${max}` : ''} selected)
      </span>
      <input
        className="pf-input"
        placeholder="Filter your library…"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
        aria-label={`Filter ${label.toLowerCase()}`}
      />
      <div className="pf-picker" role="group" aria-label={label}>
        {error && <span className="text-bad small">{error}</span>}
        {!error && papers.length === 0 && <span className="faint small">Your library is empty. Add papers first.</span>}
        {shown.map((paper) => (
          <label key={paper.id}>
            <input
              type="checkbox"
              checked={selected.includes(paper.id)}
              disabled={!selected.includes(paper.id) && max !== undefined && selected.length >= max}
              onChange={() => toggle(paper.id)}
            />
            <span>
              {paper.title}
              {paper.chunk_count === 0 && <span className="faint"> · metadata only</span>}
            </span>
          </label>
        ))}
      </div>
    </div>
  )
}

/** Shows a background job's progress until it finishes, then calls onDone. */
export function JobProgress({ jobId, onDone }: { jobId: string; onDone: (job: BackgroundJob) => void }) {
  const [job, setJob] = useState<BackgroundJob | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    waitForJob(jobId, (j) => live && setJob(j))
      .then((j) => live && onDone(j))
      .catch((err: unknown) => live && setError(errorMessage(err)))
    return () => {
      live = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId])
  if (error) return <Alert>{error}</Alert>
  if (!job || job.status === 'completed') return null
  return (
    <div className="pf-card glass" aria-live="polite">
      <div className="pf-row spread">
        <span className="small">{job.message ?? (job.status === 'queued' ? 'Queued…' : 'Working…')}</span>
        <span className="faint small">{Math.round((job.progress ?? 0) * 100)}%</span>
      </div>
      <div className="pf-progress" role="progressbar" aria-valuenow={Math.round((job.progress ?? 0) * 100)}>
        <span style={{ width: `${Math.max(4, (job.progress ?? 0) * 100)}%` }} />
      </div>
      {job.status === 'failed' && <Alert>{job.error ?? 'The job failed.'}</Alert>}
    </div>
  )
}

/** Small citation chips; the passage text shows on hover. */
export function Cites({ citations }: { citations: Citation[] }) {
  if (!citations.length) return null
  return (
    <span className="pf-cites">
      {citations.map((c, i) => (
        <span
          key={`${c.chunk_id ?? i}`}
          className="pf-cite"
          title={`${c.paper_title ?? ''}${c.text ? `\n\n“${c.text.slice(0, 400)}”` : ''}`}
        >
          {c.page_start ? formatPages(c.page_start, c.page_end ?? c.page_start) : (c.label ?? `#${i + 1}`)}
        </span>
      ))}
    </span>
  )
}

export function Badge({ tone, children }: { tone?: 'ok' | 'warn' | 'bad' | 'muted'; children: ReactNode }) {
  return <span className={`pf-badge ${tone ?? ''}`}>{children}</span>
}

export function Tabs<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T
  options: [T, string][]
  onChange: (v: T) => void
  label: string
}) {
  return (
    <div className="pf-tabs" role="tablist" aria-label={label}>
      {options.map(([key, text]) => (
        <button
          key={key}
          type="button"
          role="tab"
          aria-selected={value === key}
          className="btn btn-light btn-sm btn-pill"
          onClick={() => onChange(key)}
        >
          {text}
        </button>
      ))}
    </div>
  )
}
