import { useState } from 'react'
import { matrix, type Matrix, type MatrixCell } from '../../api/platform'
import { Alert, Badge, Cites, JobProgress, PaperPicker } from './common'
import { useAction, useLoad, when } from './hooks'

/** UNDERSTAND: literature matrix — one row per paper, cited AI-extracted columns, manual edits. */
export function MatrixView() {
  const list = useLoad(() => matrix.list(), [])
  const [openId, setOpenId] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [initialJob, setInitialJob] = useState<string | null>(null)

  return (
    <div className="view pf-view">
      <div className="pf-row">
        <button type="button" className="btn btn-dark btn-sm" onClick={() => setCreating(!creating)}>
          {creating ? 'Cancel' : '+ New matrix'}
        </button>
        {(list.data ?? []).map((m) => (
          <button
            key={m.id}
            type="button"
            className={`btn btn-sm btn-pill ${m.id === openId ? 'btn-dark' : 'btn-light'}`}
            onClick={() => {
              setOpenId(m.id)
              setCreating(false)
            }}
          >
            {m.name}
          </button>
        ))}
      </div>
      <Alert>{list.error}</Alert>
      {creating && (
        <CreateMatrix
          onCreated={(id, job) => {
            setCreating(false)
            setInitialJob(job)
            setOpenId(id)
            list.reload()
          }}
        />
      )}
      {openId && !creating && <MatrixTable key={openId} matrixId={openId} initialJob={initialJob} onDeleted={() => { setOpenId(null); list.reload() }} />}
      {!openId && !creating && list.data?.length === 0 && (
        <p className="empty">Create a matrix to compare papers side by side. Every AI-filled cell cites the page it came from.</p>
      )}
    </div>
  )
}

function CreateMatrix({ onCreated }: { onCreated: (id: string, jobId: string | null) => void }) {
  const presets = useLoad(() => matrix.presets(), [])
  const [name, setName] = useState('')
  const [papers, setPapers] = useState<string[]>([])
  const [columns, setColumns] = useState<string[]>(['objective', 'methodology', 'dataset', 'findings', 'limitations'])
  const [customLabel, setCustomLabel] = useState('')
  const [customInstruction, setCustomInstruction] = useState('')
  const [custom, setCustom] = useState<{ label: string; instruction: string | null }[]>([])
  const [busy, error, run] = useAction()
  return (
    <section className="pf-card glass pf-form" aria-label="New matrix">
      <label>
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Depth vs accuracy studies" />
      </label>
      <PaperPicker selected={papers} onChange={setPapers} max={200} />
      <fieldset className="pf-row" style={{ border: 'none', padding: 0 }}>
        <legend className="small">Columns</legend>
        {(presets.data ?? []).map((p) => (
          <label key={p.key} className="pf-row small" title={p.description}>
            <input
              type="checkbox"
              checked={columns.includes(p.key)}
              onChange={() => setColumns(columns.includes(p.key) ? columns.filter((c) => c !== p.key) : [...columns, p.key])}
            />
            {p.label}
          </label>
        ))}
      </fieldset>
      <div className="pf-row">
        <input className="pf-input" value={customLabel} onChange={(e) => setCustomLabel(e.target.value)} placeholder="Custom column label" aria-label="Custom column label" />
        <input
          className="pf-input"
          style={{ flex: 1 }}
          value={customInstruction}
          onChange={(e) => setCustomInstruction(e.target.value)}
          placeholder="What to extract (leave empty for a manual-only column)"
          aria-label="Custom column instruction"
        />
        <button
          type="button"
          className="btn btn-light btn-sm"
          disabled={!customLabel.trim()}
          onClick={() => {
            setCustom([...custom, { label: customLabel.trim(), instruction: customInstruction.trim() || null }])
            setCustomLabel('')
            setCustomInstruction('')
          }}
        >
          Add column
        </button>
      </div>
      {custom.length > 0 && (
        <div className="pf-row">
          {custom.map((c) => (
            <Badge key={c.label}>
              {c.label}
              {c.instruction ? ' (AI)' : ' (manual)'}
            </Badge>
          ))}
        </div>
      )}
      <Alert>{error ?? presets.error}</Alert>
      <button
        type="button"
        className="btn btn-dark"
        disabled={busy || !name.trim() || (columns.length === 0 && custom.length === 0)}
        onClick={() =>
          run(async () => {
            const created = await matrix.create({ name: name.trim(), paper_ids: papers, columns, custom_columns: custom })
            onCreated(created.id, created.fill?.job?.id ?? null)
          })
        }
      >
        Create and fill
      </button>
    </section>
  )
}

function MatrixTable({ matrixId, initialJob, onDeleted }: { matrixId: string; initialJob: string | null; onDeleted: () => void }) {
  const data = useLoad(() => matrix.get(matrixId), [matrixId])
  const [jobId, setJobId] = useState<string | null>(initialJob)
  const [editing, setEditing] = useState<{ cell: MatrixCell; text: string } | null>(null)
  const [label, setLabel] = useState('')
  const [instruction, setInstruction] = useState('')
  const [busy, error, run] = useAction()
  const m: Matrix | null = data.data
  const pending = (m?.status_counts.pending ?? 0) > 0

  const fill = (regenerate: boolean) =>
    run(async () => {
      const out = await matrix.fill(matrixId, regenerate)
      if (out.job) setJobId(out.job.id)
      else data.reload()
    })

  if (!m) return <Alert>{data.error}</Alert>
  return (
    <section className="pf-card glass" aria-label={`Matrix ${m.name}`}>
      <div className="pf-row spread">
        <h2 className="section-head">{m.name}</h2>
        <div className="pf-row">
          {Object.entries(m.status_counts)
            .filter(([, n]) => n > 0)
            .map(([status, n]) => (
              <Badge key={status} tone={status === 'error' ? 'bad' : status === 'pending' ? 'warn' : status === 'not_reported' ? 'muted' : 'ok'}>
                {n} {status.replace('_', ' ')}
              </Badge>
            ))}
        </div>
      </div>
      <div className="pf-row">
        <button type="button" className="btn btn-dark btn-sm" disabled={busy || !!jobId} onClick={() => fill(false)}>
          {pending ? 'Fill pending cells' : 'Fill'}
        </button>
        <button type="button" className="btn btn-light btn-sm" disabled={busy || !!jobId} onClick={() => fill(true)}>
          Regenerate AI cells
        </button>
        {(['csv', 'xlsx', 'pdf'] as const).map((fmt) => (
          <button key={fmt} type="button" className="btn btn-light btn-sm" onClick={() => run(() => matrix.export(matrixId, fmt))}>
            Export {fmt.toUpperCase()}
          </button>
        ))}
        <button
          type="button"
          className="btn btn-text btn-sm btn-danger-text"
          onClick={() => window.confirm(`Delete matrix “${m.name}”?`) && run(async () => { await matrix.remove(matrixId); onDeleted() })}
        >
          Delete
        </button>
      </div>
      {jobId && (
        <JobProgress
          jobId={jobId}
          onDone={() => {
            setJobId(null)
            data.reload()
          }}
        />
      )}
      <Alert>{error ?? data.error}</Alert>
      <div className="pf-table-wrap">
        <table className="pf-table">
          <thead>
            <tr>
              <th>Paper</th>
              {m.columns.map((c) => (
                <th key={c.id} title={c.instruction ?? undefined}>
                  {c.label}
                  {!c.ai && <span className="faint"> (manual)</span>}
                  {c.kind === 'custom' && (
                    <button
                      type="button"
                      className="btn-text small"
                      aria-label={`Remove column ${c.label}`}
                      onClick={() => run(async () => { await matrix.removeColumn(matrixId, c.id); data.reload() })}
                    >
                      ×
                    </button>
                  )}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {m.rows.map((row) => (
              <tr key={row.id}>
                <td className="paper-col">
                  {row.title}
                  <div className="faint small">
                    {row.authors.slice(0, 2).join(', ')} {row.year ?? ''}
                    {!row.has_full_text && ' · metadata only'}
                  </div>
                </td>
                {m.columns.map((c) => {
                  const cell = row.cells[c.id]
                  if (!cell) return <td key={c.id} className="pf-cell" />
                  return (
                    <td key={c.id} className={`pf-cell is-${cell.status}`}>
                      {cell.status === 'pending' ? (
                        <span className="faint">Pending</span>
                      ) : cell.status === 'error' ? (
                        <span>{cell.error ?? 'Extraction failed'}</span>
                      ) : (
                        <span>{cell.value || 'Not reported'}</span>
                      )}
                      {cell.status === 'manual' && <span className="faint small"> (edited)</span>}
                      <Cites citations={cell.citations} />
                      <div>
                        <button type="button" className="btn-text small" onClick={() => setEditing({ cell, text: cell.value ?? '' })}>
                          Edit
                        </button>
                      </div>
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {m.rows.length === 0 && <p className="empty">No papers in this matrix.</p>}
      {editing && (
        <div className="pf-form pf-card glass-strong" aria-label="Edit cell">
          <textarea value={editing.text} onChange={(e) => setEditing({ ...editing, text: e.target.value })} aria-label="Cell value" />
          <div className="pf-row">
            <button
              type="button"
              className="btn btn-dark btn-sm"
              onClick={() => run(async () => { await matrix.setCell(matrixId, editing.cell.id, editing.text.trim() || null); setEditing(null); data.reload() })}
            >
              Save (marks the cell as edited)
            </button>
            <button type="button" className="btn btn-text btn-sm" onClick={() => setEditing(null)}>
              Cancel
            </button>
            <span className="faint small">Clearing the text returns the cell to AI extraction.</span>
          </div>
        </div>
      )}
      <div className="pf-row">
        <input className="pf-input" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="New column label" aria-label="New column label" />
        <input className="pf-input" style={{ flex: 1 }} value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="What to extract (empty = manual column)" aria-label="New column instruction" />
        <button
          type="button"
          className="btn btn-light btn-sm"
          disabled={!label.trim()}
          onClick={() => run(async () => {
                const out = await matrix.addColumn(matrixId, label.trim(), instruction.trim() || null)
                if (out.fill?.job) setJobId(out.fill.job.id)
                setLabel('')
                setInstruction('')
                data.reload()
              })}
        >
          Add column
        </button>
      </div>
      <p className="faint small">Updated {when(m.updated_at)}. “Not reported” means the paper's text did not state it; nothing is guessed.</p>
    </section>
  )
}
