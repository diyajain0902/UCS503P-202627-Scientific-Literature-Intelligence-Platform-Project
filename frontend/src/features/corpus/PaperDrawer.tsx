import { useState } from 'react'
import { api, errorMessage, type Paper } from '../../api/client'
import { PaperAnalysis } from '../analysis/PaperAnalysis'
import { papersToBibtex } from '../../ui/exporters'
import { arxivAbsUrl, paperYear } from '../../ui/format'
import { useCopy } from '../../ui/hooks'
import { CloseButton, Overlay } from '../../ui/overlay'

const CITE_LABELS = { idle: 'Copy BibTeX', copied: 'Copied', failed: 'Copy failed' } as const

interface Props {
  paper: Paper
  onClose: () => void
  onDeleted: () => void
  onUpdated?: () => void
  onAsk?: (paper: Paper) => void
  onCompare?: (paper: Paper) => void
}

/**
 * Paper details drawer: abstract, Ask / Summarise / Compare, extraction, and a two-step delete (FR-16).
 * Uploaded papers (no arXiv metadata) can have their title/authors/abstract edited here.
 */
export function PaperDrawer({ paper, onClose, onDeleted, onUpdated, onAsk, onCompare }: Props) {
  const [confirming, setConfirming] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [editing, setEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [draftTitle, setDraftTitle] = useState(paper.title)
  const [draftAuthors, setDraftAuthors] = useState(paper.authors.join(', '))
  const [draftAbstract, setDraftAbstract] = useState(paper.abstract ?? '')
  const [citeState, copy] = useCopy()

  async function remove() {
    setDeleting(true)
    setError(null)
    try {
      await api.deletePaper(paper.id)
      onDeleted()
    } catch (err) {
      setError(errorMessage(err))
      setDeleting(false)
    }
  }

  function startEditing() {
    setDraftTitle(paper.title)
    setDraftAuthors(paper.authors.join(', '))
    setDraftAbstract(paper.abstract ?? '')
    setError(null)
    setEditing(true)
  }

  async function saveMetadata() {
    setSaving(true)
    setError(null)
    try {
      await api.updatePaper(paper.id, {
        title: draftTitle.trim(),
        authors: draftAuthors
          .split(',')
          .map((a) => a.trim())
          .filter(Boolean),
        abstract: draftAbstract.trim(),
      })
      setEditing(false)
      onUpdated?.()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Overlay kind="drawer" label={`Details for ${paper.title}`} onClose={onClose}>
      <div className="panel-head">
        <span className="faint small">
          {paper.source === 'arxiv' && paper.arxiv_id ? (
            <a href={arxivAbsUrl(paper.arxiv_id, paper.arxiv_version)} target="_blank" rel="noreferrer noopener">
              arXiv:{paper.arxiv_id}v{paper.arxiv_version}
            </a>
          ) : (
            'Uploaded PDF'
          )}{' '}
          · {paperYear(paper)}
        </span>
        <CloseButton onClick={onClose} />
      </div>
      {editing ? (
        <form
          className="stack"
          onSubmit={(event) => {
            event.preventDefault()
            void saveMetadata()
          }}
        >
          <label className="stack">
            <span className="field-label">Title</span>
            <input
              className="text-input"
              value={draftTitle}
              onChange={(event) => setDraftTitle(event.target.value)}
              maxLength={300}
              required
            />
          </label>
          <label className="stack">
            <span className="field-label">Authors (comma-separated)</span>
            <input
              className="text-input"
              value={draftAuthors}
              onChange={(event) => setDraftAuthors(event.target.value)}
              placeholder="e.g. A. Researcher, B. Scientist"
              maxLength={2000}
            />
          </label>
          <label className="stack">
            <span className="field-label">Abstract</span>
            <textarea
              className="text-input"
              value={draftAbstract}
              onChange={(event) => setDraftAbstract(event.target.value)}
              maxLength={5000}
              rows={5}
            />
          </label>
          <span className="confirm-actions">
            <button type="submit" className="btn btn-dark btn-sm" disabled={saving || draftTitle.trim() === ''}>
              {saving ? 'Saving…' : 'Save'}
            </button>
            <button type="button" className="btn btn-light btn-sm" disabled={saving} onClick={() => setEditing(false)}>
              Cancel
            </button>
          </span>
        </form>
      ) : (
        <>
          <div className="section-head">
            <div>
              <h2 className="drawer-title">{paper.title}</h2>
              {paper.authors.length > 0 && <p className="drawer-authors">{paper.authors.join(', ')}</p>}
            </div>
            {paper.source === 'upload' && (
              <button type="button" className="btn-text" onClick={startEditing}>
                Edit
              </button>
            )}
          </div>
          {paper.categories.length > 0 && (
            <p className="tags" aria-label="Categories">
              {paper.categories.map((c) => (
                <span key={c} className="tag">
                  {c}
                </span>
              ))}
            </p>
          )}
          {paper.abstract ? (
            <p className="drawer-abstract">{paper.abstract}</p>
          ) : (
            <p className="faint small">
              No abstract stored.
              {paper.source === 'upload' && (
                <>
                  {' '}
                  <button type="button" className="btn-text" onClick={startEditing}>
                    Add one
                  </button>
                </>
              )}
            </p>
          )}
        </>
      )}
      <PaperAnalysis
        paperId={paper.id}
        leading={
          onAsk && (
            <button type="button" className="btn btn-dark btn-grow" onClick={() => onAsk(paper)}>
              Ask this paper
            </button>
          )
        }
        trailing={
          onCompare && (
            <button type="button" className="btn btn-light btn-grow" onClick={() => onCompare(paper)}>
              Compare
            </button>
          )
        }
      />
      <div className="drawer-foot">
        <span>
          {paper.page_count ?? '?'} pages · {paper.chunk_count} passages · added {new Date(paper.created_at).toLocaleDateString()}
        </span>
        <button type="button" className="btn-text" onClick={() => copy(papersToBibtex([paper]))}>
          <span aria-live="polite">{CITE_LABELS[citeState]}</span>
        </button>
        {!confirming ? (
          <button type="button" className="btn-text btn-danger-text" aria-label="Delete paper" onClick={() => setConfirming(true)}>
            Delete
          </button>
        ) : (
          <div role="group" aria-label="Confirm deletion" className="confirm">
            <span>Delete this paper, its passages and stored PDF? Past answers keep their quoted passages.</span>
            <span className="confirm-actions">
              <button type="button" className="btn btn-danger btn-sm" disabled={deleting} onClick={() => void remove()}>
                {deleting ? 'Deleting…' : 'Yes, delete'}
              </button>
              <button type="button" className="btn btn-light btn-sm" onClick={() => setConfirming(false)}>
                Cancel
              </button>
            </span>
          </div>
        )}
        {error && (
          <p role="alert" className="alert">
            {error}
          </p>
        )}
      </div>
    </Overlay>
  )
}
