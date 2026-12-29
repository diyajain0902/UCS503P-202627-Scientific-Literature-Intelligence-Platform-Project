import { useEffect, useRef, useState } from 'react'
import type { Core } from 'cytoscape'
import { graph, type GraphElements } from '../../api/platform'
import { Alert, Badge, JobProgress } from './common'
import { useAction, useLoad } from './hooks'

const COLORS: Record<string, string> = {
  paper: '#6d5bd0',
  author: '#3a8f6e',
  venue: '#c07a2c',
  concept: '#3f7cc0',
  dataset: '#c0453f',
  method: '#8a5a2b',
  metric: '#58606b',
}

/** INNOVATE: knowledge graph of papers, authors, venues, concepts, datasets, methods and metrics. */
export function GraphView() {
  const [verifiedOnly, setVerifiedOnly] = useState(false)
  const data = useLoad(() => graph.get(verifiedOnly), [verifiedOnly])
  const [job, setJob] = useState<string | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [busy, error, run] = useAction()
  const g = data.data

  return (
    <div className="view pf-view">
      <div className="pf-row">
        <button type="button" className="btn btn-dark btn-sm" disabled={busy || !!job} onClick={() => run(async () => setJob((await graph.build()).job_id))}>
          {g?.counts.nodes ? 'Rebuild graph' : 'Build graph from my library'}
        </button>
        <label className="pf-row small">
          <input type="checkbox" checked={verifiedOnly} onChange={(e) => setVerifiedOnly(e.target.checked)} /> Verified relations only
        </label>
        {g && (
          <span className="faint small">
            {g.counts.nodes} nodes · {g.counts.edges} relations ({g.counts.verified_edges} verified)
          </span>
        )}
      </div>
      {job && (
        <JobProgress
          jobId={job}
          onDone={() => {
            setJob(null)
            data.reload()
          }}
        />
      )}
      <Alert>{error ?? data.error}</Alert>
      {g && (
        <div className="pf-row">
          {Object.entries(COLORS).map(([type, color]) => (
            <span key={type} className="pf-row small">
              <span style={{ width: 10, height: 10, borderRadius: 999, background: color, display: 'inline-block' }} /> {type}
            </span>
          ))}
          <span className="small faint">Solid line: verified (metadata or added by a person). Dashed: AI-extracted or computed.</span>
        </div>
      )}
      <div className="pf-grid" style={{ gridTemplateColumns: 'minmax(0, 1fr) minmax(240px, 320px)' }}>
        {g && g.counts.nodes > 0 ? <Canvas data={g} onSelect={setSelected} /> : <section className="pf-card glass"><p className="empty">No graph yet. Build it from your library.</p></section>}
        {selected ? <NodeDetail key={selected} nodeId={selected} /> : <section className="pf-card glass"><p className="faint small">Click a node to see its relations and where each relation came from.</p></section>}
      </div>
    </div>
  )
}

function Canvas({ data, onSelect }: { data: GraphElements; onSelect: (id: string) => void }) {
  const ref = useRef<HTMLDivElement>(null)
  const cy = useRef<Core | null>(null)
  useEffect(() => {
    let disposed = false
    void import('cytoscape').then(({ default: cytoscape }) => {
      if (disposed || !ref.current) return
      cy.current?.destroy()
      cy.current = cytoscape({
        container: ref.current,
        elements: [...data.elements.nodes, ...data.elements.edges],
        layout: { name: 'cose', animate: false, nodeRepulsion: () => 8000, idealEdgeLength: () => 90 },
        style: [
          {
            selector: 'node',
            style: {
              label: 'data(label)',
              'font-size': 9,
              'text-wrap': 'ellipsis',
              'text-max-width': '120px',
              'background-color': (n: { data: (k: string) => string }) => COLORS[n.data('type')] ?? '#888',
              width: (n: { data: (k: string) => number }) => 12 + Math.min(24, n.data('degree') * 2),
              height: (n: { data: (k: string) => number }) => 12 + Math.min(24, n.data('degree') * 2),
            },
          },
          {
            selector: 'edge',
            style: {
              width: 1.2,
              'line-color': '#b9b6c3',
              'curve-style': 'bezier',
              'line-style': (e: { data: (k: string) => boolean }) => (e.data('verified') ? 'solid' : 'dashed'),
            },
          },
          { selector: 'node:selected', style: { 'border-width': 3, 'border-color': '#1c1b22' } },
        ],
      })
      cy.current.on('tap', 'node', (event) => onSelect(event.target.id() as string))
    })
    return () => {
      disposed = true
      cy.current?.destroy()
      cy.current = null
    }
  }, [data, onSelect])
  return <div ref={ref} className="pf-graph" role="img" aria-label="Knowledge graph" />
}

function NodeDetail({ nodeId }: { nodeId: string }) {
  const data = useLoad(() => graph.node(nodeId), [nodeId])
  const d = data.data
  if (!d) return <Alert>{data.error}</Alert>
  return (
    <section className="pf-card glass" aria-label="Node details">
      <span className="pf-title">{d.node.label}</span>
      <Badge>{d.node.type}</Badge>
      <ul className="pf-list">
        {d.relations.map((r) => (
          <li key={r.id} className="pf-item">
            <span className="small">
              {r.direction === 'out' ? '→' : '←'} {r.type.replace('_', ' ')} <b>{r.other.label}</b>
            </span>
            <div className="pf-row">
              <Badge tone={r.verified ? 'ok' : 'warn'}>{r.verified ? 'verified' : r.origin === 'extraction' ? 'AI-extracted' : r.origin}</Badge>
              {Array.isArray(r.provenance.pages) && (r.provenance.pages as number[]).length > 0 && (
                <span className="faint small">p. {(r.provenance.pages as number[]).join(', ')}</span>
              )}
            </div>
            {typeof r.provenance.statement === 'string' && <span className="pf-quote">{r.provenance.statement}</span>}
          </li>
        ))}
      </ul>
    </section>
  )
}
