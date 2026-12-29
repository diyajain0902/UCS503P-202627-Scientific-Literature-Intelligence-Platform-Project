import { useState } from 'react'
import { references, type BibEntry } from '../../api/platform'
import { Alert, Badge, PaperPicker } from './common'
import { useAction, useLoad } from './hooks'

const STYLES = [
  ['apa', 'APA 7'],
  ['ieee', 'IEEE'],
  ['mla', 'MLA 9'],
  ['harvard', 'Harvard'],
  ['vancouver', 'Vancouver'],
  ['chicago', 'Chicago (author-date)'],
]

/** ORGANISE: reference manager — styles, BibTeX/RIS/CSL-JSON import/export, duplicates. */
export function ReferencesView() {
  const refs = useLoad(() => references.list(), [])
  const [style, setStyle] = useState('apa')
  const [bib, setBib] = useState<BibEntry[] | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [fromPapers, setFromPapers] = useState<string[]>([])
  const [message, setMessage] = useState<string | null>(null)
  const [dupes, setDupes] = useState<Awaited<ReturnType<typeof references.duplicates>> | null>(null)
  const [busy, error, run] = useAction()
  const ids = selected.length ? selected : undefined

  return (
    <div className="view pf-view">
      <Alert>{error ?? refs.error}</Alert>
      {message && <p className="notice small">{message}</p>}
      <div className="pf-grid">
        <section className="pf-card glass" aria-label="Add references">
          <h2 className="section-head">Add references</h2>
          <PaperPicker label="From your library" selected={fromPapers} onChange={setFromPapers} />
          <button
            type="button"
            className="btn btn-dark btn-sm"
            disabled={busy || !fromPapers.length}
            onClick={() =>
              run(async () => {
                const out = await references.fromPapers(fromPapers)
                setMessage(`Added ${out.created.length} reference(s); ${out.skipped_duplicates} already present.`)
                setFromPapers([])
                refs.reload()
              })
            }
          >
            Add selected papers
          </button>
          <label className="pf-label">
            Import a BibTeX, RIS or CSL-JSON file (e.g. exported from Zotero or Mendeley)
            <input
              type="file"
              accept=".bib,.bibtex,.ris,.json"
              onChange={(e) => {
                const file = e.target.files?.[0]
                if (file)
                  void run(async () => {
                    const out = await references.import(file)
                    setMessage(
                      `Imported ${out.created} reference(s) from ${out.format}; ${out.skipped_duplicates} duplicate(s) skipped` +
                        (out.errors.length ? `; ${out.errors.length} entr(ies) could not be read.` : '.'),
                    )
                    refs.reload()
                  })
                e.target.value = ''
              }}
            />
          </label>
          <h3 className="section-head">Export {selected.length ? `${selected.length} selected` : 'all'}</h3>
          <div className="pf-row">
            {(['bibtex', 'ris', 'csl-json'] as const).map((fmt) => (
              <button key={fmt} type="button" className="btn btn-light btn-sm" onClick={() => run(() => references.export(fmt, ids))}>
                {fmt === 'csl-json' ? 'CSL-JSON' : fmt.toUpperCase()}
              </button>
            ))}
          </div>
          <button type="button" className="btn btn-light btn-sm" onClick={() => run(async () => setDupes(await references.duplicates()))}>
            Find duplicates
          </button>
          {dupes && (
            <div className="pf-list">
              {dupes.length === 0 && <span className="small faint">No duplicates found.</span>}
              {dupes.map((group) => (
                <div key={group[0].id} className="pf-item">
                  {group.map((r) => (
                    <span key={r.id} className="small">
                      {r.citekey}: {r.title}
                    </span>
                  ))}
                  <button
                    type="button"
                    className="btn btn-light btn-sm"
                    onClick={() =>
                      run(async () => {
                        await references.merge(group[0].id, group.slice(1).map((r) => r.id))
                        setDupes(await references.duplicates())
                        refs.reload()
                      })
                    }
                  >
                    Merge into {group[0].citekey}
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="pf-card glass" aria-label="References">
          <div className="pf-row spread">
            <h2 className="section-head">{refs.data?.length ?? 0} references</h2>
            <div className="pf-row">
              <select className="pf-select" value={style} onChange={(e) => setStyle(e.target.value)} aria-label="Citation style">
                {STYLES.map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
              <button type="button" className="btn btn-dark btn-sm" onClick={() => run(async () => setBib((await references.bibliography(style, ids)).entries))}>
                Format bibliography
              </button>
            </div>
          </div>
          {bib && (
            <ol className="pf-list" aria-label="Formatted bibliography">
              {bib.map((entry) => (
                <li key={entry.id} className="pf-item">
                  <span className="small">{entry.text}</span>
                  <span className="faint small">In-text: {entry.in_text}</span>
                </li>
              ))}
            </ol>
          )}
          <ul className="pf-list">
            {(refs.data ?? []).map((r) => (
              <li key={r.id} className="pf-item">
                <label className="pf-row">
                  <input
                    type="checkbox"
                    checked={selected.includes(r.id)}
                    onChange={() => setSelected(selected.includes(r.id) ? selected.filter((x) => x !== r.id) : [...selected, r.id])}
                  />
                  <span className="pf-title">{r.title ?? 'Untitled'}</span>
                </label>
                <span className="pf-meta">
                  <span className="mono">{r.citekey}</span> · {r.year ?? 'n.d.'} · {r.journal ?? r.booktitle ?? r.entry_type}
                  {r.doi ? ` · doi:${r.doi}` : ''}
                </span>
                <div className="pf-row">
                  {r.missing.map((m) => (
                    <Badge key={m} tone="warn">
                      missing {m}
                    </Badge>
                  ))}
                  <button type="button" className="btn btn-text btn-sm" onClick={() => run(async () => { await references.remove(r.id); refs.reload() })}>
                    Delete
                  </button>
                </div>
              </li>
            ))}
          </ul>
          {refs.data?.length === 0 && <p className="empty">No references yet.</p>}
        </section>
      </div>
    </div>
  )
}
