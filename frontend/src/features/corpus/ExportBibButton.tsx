import { useState } from 'react'
import { api, errorMessage, type Paper } from '../../api/client'
import { downloadText, papersToBibtex } from '../../ui/exporters'

const PAGE = 100

/** Downloads every paper in the library as a .bib file. */
export function ExportBibButton() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function run() {
    setBusy(true)
    setError(null)
    try {
      const papers: Paper[] = []
      for (let offset = 0; ; offset += PAGE) {
        const page = await api.papers(PAGE, offset)
        papers.push(...page.items)
        if (page.items.length === 0 || papers.length >= page.total) break
      }
      if (papers.length === 0) setError('No papers to export yet')
      else downloadText('slip-library.bib', papersToBibtex(papers), 'application/x-bibtex')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <button
      type="button"
      className="btn btn-light btn-pill"
      disabled={busy}
      title={error ?? 'Download every paper in the library as BibTeX'}
      onClick={() => void run()}
    >
      <span aria-live="polite">{busy ? 'Exporting…' : error ? 'Export failed' : 'Export .bib'}</span>
    </button>
  )
}
