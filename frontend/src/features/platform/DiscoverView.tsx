import { useState, type FormEvent } from 'react'
import { errorMessage } from '../../api/client'
import { discover, type DiscoveredPaper, type SearchQuery, type SearchResults } from '../../api/platform'
import { Alert, Badge, Tabs } from './common'
import { useAction, useLoad, when } from './hooks'

type Tab = 'search' | 'recommended' | 'saved' | 'history'

/** DISCOVER: multi-source search, citation exploration, recommendations, saved searches. */
export function DiscoverView() {
  const [tab, setTab] = useState<Tab>('search')
  const [results, setResults] = useState<SearchResults | null>(null)
  const [heading, setHeading] = useState<string | null>(null)
  const [busy, error, run] = useAction()

  const show = (title: string, fn: () => Promise<SearchResults>) =>
    run(async () => {
      setHeading(title)
      setResults(await fn())
      setTab('search')
    })

  return (
    <div className="view pf-view">
      <Tabs
        label="Discover sections"
        value={tab}
        onChange={setTab}
        options={[
          ['search', 'Search'],
          ['recommended', 'Recommended'],
          ['saved', 'Saved searches'],
          ['history', 'History'],
        ]}
      />
      {tab === 'search' && (
        <>
          <SearchForm busy={busy} onSearch={(query) => show(`Results for “${query.text}”`, () => discover.search(query))} />
          <Alert>{error}</Alert>
          {results && <ResultList heading={heading} results={results} onExplore={show} />}
        </>
      )}
      {tab === 'recommended' && <Recommendations onExplore={show} />}
      {tab === 'saved' && <SavedSearches onRun={(id, name) => show(`Saved search: ${name}`, () => discover.runSaved(id))} />}
      {tab === 'history' && <History />}
    </div>
  )
}

function SearchForm({ busy, onSearch }: { busy: boolean; onSearch: (q: SearchQuery) => void }) {
  const sources = useLoad(() => discover.sources(), [])
  const [text, setText] = useState('')
  const [mode, setMode] = useState<SearchQuery['mode']>('all')
  const [yearFrom, setYearFrom] = useState('')
  const [yearTo, setYearTo] = useState('')
  const [openAccess, setOpenAccess] = useState(false)
  const [minCitations, setMinCitations] = useState('')
  const [type, setType] = useState('')
  const [sort, setSort] = useState<SearchQuery['sort']>('relevance')
  const [mustMention, setMustMention] = useState('')
  const [chosen, setChosen] = useState<string[] | null>(null)
  const [saveName, setSaveName] = useState('')
  const [saveBusy, saveError, runSave] = useAction()
  const [saved, setSaved] = useState(false)

  const query = (): SearchQuery => ({
    text: text.trim(),
    mode,
    year_from: yearFrom ? Number(yearFrom) : null,
    year_to: yearTo ? Number(yearTo) : null,
    open_access: openAccess,
    min_citations: minCitations ? Number(minCitations) : null,
    publication_type: type || null,
    must_mention: mustMention
      .split(',')
      .map((t) => t.trim())
      .filter(Boolean),
    sort,
    sources: chosen,
    page_size: 20,
  })
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (text.trim()) onSearch(query())
  }
  const available = (sources.data ?? []).filter((s) => s.available).map((s) => s.name)
  const active = chosen ?? available

  return (
    <form className="pf-card glass pf-form" onSubmit={submit} aria-label="Search scholarly sources">
      <div className="pf-row">
        <input
          className="pf-input"
          style={{ flex: 1, minWidth: 240 }}
          placeholder="Topic, title, author or DOI"
          value={text}
          onChange={(e) => setText(e.target.value)}
          aria-label="Search text"
        />
        <select className="pf-select" value={mode} onChange={(e) => setMode(e.target.value as SearchQuery['mode'])} aria-label="Search mode">
          <option value="all">Anything</option>
          <option value="title">Title</option>
          <option value="author">Author</option>
          <option value="keywords">Keywords</option>
          <option value="doi">DOI</option>
        </select>
        <button type="submit" className="btn btn-dark" disabled={busy || !text.trim()}>
          {busy ? 'Searching…' : 'Search'}
        </button>
      </div>
      <details>
        <summary className="small">Filters and sources</summary>
        <div className="pf-row" style={{ marginTop: 10 }}>
          <label className="pf-label">
            From year
            <input className="pf-input" type="number" value={yearFrom} onChange={(e) => setYearFrom(e.target.value)} style={{ width: 100 }} />
          </label>
          <label className="pf-label">
            To year
            <input className="pf-input" type="number" value={yearTo} onChange={(e) => setYearTo(e.target.value)} style={{ width: 100 }} />
          </label>
          <label className="pf-label">
            Min. citations
            <input className="pf-input" type="number" min={0} value={minCitations} onChange={(e) => setMinCitations(e.target.value)} style={{ width: 110 }} />
          </label>
          <label className="pf-label">
            Type
            <select className="pf-select" value={type} onChange={(e) => setType(e.target.value)}>
              <option value="">Any</option>
              <option value="article">Journal article</option>
              <option value="conference">Conference paper</option>
              <option value="preprint">Preprint</option>
              <option value="review">Review</option>
              <option value="book">Book</option>
            </select>
          </label>
          <label className="pf-label">
            Sort
            <select className="pf-select" value={sort} onChange={(e) => setSort(e.target.value as SearchQuery['sort'])}>
              <option value="relevance">Relevance</option>
              <option value="date">Newest</option>
              <option value="citations">Most cited</option>
            </select>
          </label>
          <label className="pf-label">
            Must mention (comma-separated)
            <input className="pf-input" value={mustMention} onChange={(e) => setMustMention(e.target.value)} placeholder="e.g. ImageNet, LSTM" />
          </label>
          <label className="pf-row small">
            <input type="checkbox" checked={openAccess} onChange={(e) => setOpenAccess(e.target.checked)} /> Open access only
          </label>
        </div>
        <fieldset className="pf-row" style={{ border: 'none', padding: 0, marginTop: 10 }}>
          <legend className="small faint">Sources</legend>
          {(sources.data ?? []).map((s) => (
            <label key={s.name} className="pf-row small" title={s.reason ?? undefined}>
              <input
                type="checkbox"
                disabled={!s.available}
                checked={s.available && active.includes(s.name)}
                onChange={() =>
                  setChosen(active.includes(s.name) ? active.filter((n) => n !== s.name) : [...active, s.name])
                }
              />
              {s.name}
              {!s.available && <span className="faint">(needs API key)</span>}
            </label>
          ))}
        </fieldset>
      </details>
      <div className="pf-row">
        <input className="pf-input" placeholder="Name this search to save it" value={saveName} onChange={(e) => setSaveName(e.target.value)} aria-label="Saved search name" />
        <button
          type="button"
          className="btn btn-light btn-sm"
          disabled={saveBusy || !saveName.trim() || !text.trim()}
          onClick={() =>
            runSave(async () => {
              await discover.saveSearch(saveName.trim(), query())
              setSaved(true)
              setSaveName('')
            })
          }
        >
          Save search
        </button>
        {saved && <span className="text-ok small">Saved.</span>}
        {saveError && <span className="text-bad small">{saveError}</span>}
      </div>
    </form>
  )
}

function ResultList({
  heading,
  results,
  onExplore,
}: {
  heading: string | null
  results: SearchResults
  onExplore: (title: string, fn: () => Promise<SearchResults>) => void
}) {
  return (
    <section className="pf-card glass" aria-label="Results">
      <div className="pf-row spread">
        <h2 className="section-head">{heading}</h2>
        <span className="faint small">{results.results.length} works</span>
      </div>
      {results.message && <p className="notice small">{results.message}</p>}
      <div className="pf-row">
        {results.sources.map((s) => (
          <Badge key={s.name} tone={s.status === 'ok' ? 'ok' : s.status === 'skipped' ? 'muted' : 'bad'}>
            {s.name}: {s.status === 'ok' ? (s.count ?? 'ok') : (s.message ?? s.status)}
          </Badge>
        ))}
      </div>
      <ul className="pf-list">
        {results.results.map((paper) => (
          <ResultItem key={paper.key} paper={paper} onExplore={onExplore} />
        ))}
      </ul>
      {results.results.length === 0 && <p className="empty">No works matched. Try fewer filters or other sources.</p>}
    </section>
  )
}

function ResultItem({
  paper,
  onExplore,
}: {
  paper: DiscoveredPaper
  onExplore: (title: string, fn: () => Promise<SearchResults>) => void
}) {
  const [status, setStatus] = useState<string | null>(paper.in_library ? 'In your library' : null)
  const [busy, setBusy] = useState(false)
  const importPaper = async () => {
    setBusy(true)
    try {
      const out = await discover.import(paper.ids)
      setStatus(out.kind === 'ingestion_job' ? 'Importing full text (see Library)…' : 'Added to your library (metadata)')
    } catch (err) {
      setStatus(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  const explore = (relation: string, label: string) =>
    onExplore(`${label}: ${paper.title}`, () => discover.explore(relation, paper.ids))
  return (
    <li className="pf-item">
      <span className="pf-title">
        {paper.url ? (
          <a href={paper.url} target="_blank" rel="noreferrer noopener">
            {paper.title}
          </a>
        ) : (
          paper.title
        )}
      </span>
      <span className="pf-meta">
        {paper.authors.slice(0, 4).join(', ') || 'Authors not reported'}
        {paper.authors.length > 4 ? ' et al.' : ''} · {paper.year ?? 'year not reported'}
        {paper.venue ? ` · ${paper.venue}` : ''}
        {paper.citation_count !== null ? ` · ${paper.citation_count} citations` : ''}
      </span>
      <div className="pf-row">
        {paper.providers.map((p) => (
          <Badge key={p} tone="muted">
            {p}
          </Badge>
        ))}
        {paper.open_access && <Badge tone="ok">open access</Badge>}
        {paper.ids.doi && <span className="faint small mono">doi:{paper.ids.doi}</span>}
      </div>
      {paper.explanation && <span className="small faint">{paper.explanation}</span>}
      {paper.abstract && (
        <details>
          <summary className="small">Abstract</summary>
          <p className="small">{paper.abstract}</p>
        </details>
      )}
      <div className="pf-row">
        <button type="button" className="btn btn-dark btn-sm" disabled={busy || !!paper.in_library} onClick={importPaper}>
          Import
        </button>
        <button type="button" className="btn btn-light btn-sm" onClick={() => explore('references', 'References')}>
          References
        </button>
        <button type="button" className="btn btn-light btn-sm" onClick={() => explore('citations', 'Cited by')}>
          Cited by
        </button>
        <button type="button" className="btn btn-light btn-sm" onClick={() => explore('related', 'Related')}>
          Related
        </button>
        <button
          type="button"
          className="btn btn-text btn-sm"
          onClick={() => discover.feedback('dismissed', paper).then(() => setStatus('Hidden from recommendations'))}
        >
          Not relevant
        </button>
        {status && <span className="small faint">{status}</span>}
      </div>
    </li>
  )
}

function Recommendations({ onExplore }: { onExplore: (title: string, fn: () => Promise<SearchResults>) => void }) {
  const recs = useLoad(() => discover.recommendations(), [])
  const interests = useLoad(() => discover.interests(), [])
  const [label, setLabel] = useState('')
  return (
    <div className="pf-view">
      <section className="pf-card glass">
        <h2 className="section-head">Research interests</h2>
        <div className="pf-row">
          {(interests.data ?? []).map((i) => (
            <span key={i.id} className="pf-badge">
              {i.label}
              <button
                type="button"
                className="btn-text"
                aria-label={`Remove ${i.label}`}
                onClick={() => discover.removeInterest(i.id).then(interests.reload)}
              >
                ×
              </button>
            </span>
          ))}
        </div>
        <form
          className="pf-row"
          onSubmit={(e) => {
            e.preventDefault()
            if (label.trim().length >= 2)
              void discover.addInterest(label.trim()).then(() => {
                setLabel('')
                interests.reload()
                recs.reload()
              })
          }}
        >
          <input className="pf-input" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Add an interest, e.g. graph neural networks" aria-label="New interest" />
          <button type="submit" className="btn btn-light btn-sm">
            Add
          </button>
        </form>
      </section>
      <Alert>{recs.error}</Alert>
      {recs.loading && <p className="faint">Finding recommendations…</p>}
      {recs.data && !recs.loading && <ResultList heading="Recommended for you" results={recs.data} onExplore={onExplore} />}
    </div>
  )
}

function SavedSearches({ onRun }: { onRun: (id: string, name: string) => void }) {
  const saved = useLoad(() => discover.savedSearches(), [])
  return (
    <section className="pf-card glass">
      <Alert>{saved.error}</Alert>
      <ul className="pf-list">
        {(saved.data ?? []).map((s) => (
          <li key={s.id} className="pf-item">
            <span className="pf-title">{s.name}</span>
            <span className="pf-meta">
              “{s.query}” · saved {when(s.created_at)}
            </span>
            <div className="pf-row">
              <button type="button" className="btn btn-dark btn-sm" onClick={() => onRun(s.id, s.name)}>
                Run
              </button>
              <button type="button" className="btn btn-text btn-sm" onClick={() => discover.deleteSaved(s.id).then(saved.reload)}>
                Delete
              </button>
            </div>
          </li>
        ))}
      </ul>
      {saved.data?.length === 0 && <p className="empty">No saved searches yet. Name a search on the Search tab to save it.</p>}
    </section>
  )
}

function History() {
  const history = useLoad(() => discover.history(), [])
  return (
    <section className="pf-card glass">
      <div className="pf-row spread">
        <h2 className="section-head">Search history</h2>
        <button type="button" className="btn btn-text btn-sm" onClick={() => discover.clearHistory().then(history.reload)}>
          Clear history
        </button>
      </div>
      <Alert>{history.error}</Alert>
      <ul className="pf-list">
        {(history.data ?? []).map((h) => (
          <li key={h.id} className="pf-item">
            <span>“{h.query}”</span>
            <span className="pf-meta">
              {h.result_count} results · {when(h.created_at)}
            </span>
          </li>
        ))}
      </ul>
      {history.data?.length === 0 && <p className="empty">No searches yet.</p>}
    </section>
  )
}
