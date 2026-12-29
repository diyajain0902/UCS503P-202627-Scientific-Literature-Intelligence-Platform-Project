import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { json, mockFetch } from '../../test/mockFetch'
import { AuthGate } from '../auth/AuthGate'
import { ClaimsView } from './ClaimsView'
import { DiscoverView } from './DiscoverView'
import { MatrixView } from './MatrixView'
import { WritingView } from './WritingView'

// Synthetic data for UI tests only.
const user = { id: 'u1', email: 'reader@example.test', display_name: 'Test Reader', preferences: {} }
const page = { items: [{ id: 'p1', title: 'Synthetic Paper', authors: [], chunk_count: 3 }], total: 1, limit: 100, offset: 0 }
const body = (fetch: ReturnType<typeof mockFetch>, method: string, path: string) => {
  const call = fetch.mock.calls.find((c) => String(c[0]).includes(path) && (c[1]?.method ?? 'GET') === method)
  return call ? { body: JSON.parse(String(call[1]?.body ?? 'null')), headers: new Headers(call[1]?.headers) } : null
}

afterEach(() => vi.unstubAllGlobals())

describe('AuthGate', () => {
  it('shows sign-in without a session, signs in with the CSRF header, then renders the app', async () => {
    const fetch = mockFetch({
      'GET /auth/me': () => json({ error: { code: 'unauthorized', message: 'Sign in required' } }, 401),
      'POST /auth/login': () => json({ user, token: 'not-used-by-browser' }),
    })
    render(
      <AuthGate>
        <p>Signed-in content</p>
      </AuthGate>,
    )
    await userEvent.type(await screen.findByLabelText('Email'), 'reader@example.test')
    await userEvent.type(screen.getByLabelText('Password'), 'synthetic-password')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('Signed-in content')).toBeInTheDocument()
    const login = body(fetch, 'POST', '/auth/login')
    expect(login?.body).toEqual({ email: 'reader@example.test', password: 'synthetic-password' })
    expect(login?.headers.get('X-SLIP-CSRF')).toBe('1')
    expect(fetch.mock.calls[1][1]?.credentials).toBe('same-origin')
  })

  it('shows the server error for a wrong password', async () => {
    mockFetch({
      'GET /auth/me': () => json({}, 401),
      'POST /auth/login': () => json({ error: { code: 'unauthorized', message: 'Invalid e-mail or password' } }, 401),
    })
    render(
      <AuthGate>
        <p>Signed-in content</p>
      </AuthGate>,
    )
    await userEvent.type(await screen.findByLabelText('Email'), 'reader@example.test')
    await userEvent.type(screen.getByLabelText('Password'), 'wrong')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid e-mail or password')
    expect(screen.queryByText('Signed-in content')).not.toBeInTheDocument()
  })
})

describe('Discover', () => {
  it('searches, reports per-source failures and imports a result', async () => {
    const fetch = mockFetch({
      'GET /discover/sources': () =>
        json([
          { name: 'openalex', available: true, reason: null },
          { name: 'core', available: false, reason: 'API key not configured' },
        ]),
      'POST /discover/search': () =>
        json({
          results: [
            {
              key: 'doi:10.1234/x',
              title: 'Graph Attention for Synthetic Folding',
              authors: ['Ada Lovelace'],
              year: 2023,
              publication_date: null,
              venue: 'Journal of Synthetic Biology',
              publication_type: 'article',
              abstract: null,
              citation_count: 42,
              url: null,
              pdf_url: null,
              open_access: true,
              ids: { doi: '10.1234/x' },
              providers: ['openalex', 'crossref'],
              missing_fields: [],
              in_library: null,
              explanation: null,
            },
          ],
          sources: [
            { name: 'openalex', status: 'ok', count: 1, message: null },
            { name: 'crossref', status: 'error', count: 0, message: 'crossref did not respond in time' },
          ],
        }),
      'POST /discover/import': () => json({ kind: 'metadata', paper_id: 'p9', created: true }),
    })
    render(<DiscoverView />)
    await userEvent.type(screen.getByLabelText('Search text'), 'graph attention')
    await userEvent.click(screen.getByRole('button', { name: 'Search' }))
    expect(await screen.findByText('Graph Attention for Synthetic Folding')).toBeInTheDocument()
    expect(screen.getByText(/crossref did not respond in time/)).toBeInTheDocument()
    expect(body(fetch, 'POST', '/discover/search')?.body).toMatchObject({ text: 'graph attention', mode: 'all', sources: null })
    await userEvent.click(screen.getByRole('button', { name: 'Import' }))
    expect(await screen.findByText('Added to your library (metadata)')).toBeInTheDocument()
    expect(body(fetch, 'POST', '/discover/import')?.body).toEqual({ ids: { doi: '10.1234/x' } })
  })
})

describe('Literature matrix', () => {
  it('shows cited values, Not reported, and saves a manual edit', async () => {
    const matrix = {
      id: 'm1',
      name: 'Depth studies',
      updated_at: '2026-12-30T00:00:00Z',
      status_counts: { found: 1, not_reported: 1, pending: 0, manual: 0, error: 0 },
      columns: [
        { id: 'c1', key: 'dataset', label: 'Dataset', kind: 'builtin', instruction: null, ai: true },
        { id: 'c2', key: 'metrics', label: 'Metrics', kind: 'builtin', instruction: null, ai: true },
      ],
      rows: [
        {
          id: 'r1',
          paper_id: 'p1',
          title: 'Synthetic Paper',
          authors: ['A. One'],
          year: 2020,
          has_full_text: true,
          cells: {
            c1: { id: 'x1', value: 'SynthMol-9', status: 'found', citations: [{ chunk_id: 'k1', page_start: 3, page_end: 3, text: 'We use SynthMol-9.' }], source: 'ai', error: null },
            c2: { id: 'x2', value: 'Not reported', status: 'not_reported', citations: [], source: 'ai', error: null },
          },
        },
      ],
    }
    const fetch = mockFetch({
      'GET /matrices/m1': () => json(matrix),
      'GET /matrices': () => json([{ id: 'm1', name: 'Depth studies', rows: 1 }]),
      'PATCH /matrices/m1/cells/x2': () => json({ ...matrix.rows[0].cells.c2, value: 'Accuracy', status: 'manual' }),
    })
    render(<MatrixView />)
    await userEvent.click(await screen.findByRole('button', { name: 'Depth studies' }))
    const table = await screen.findByRole('table')
    expect(within(table).getByText('SynthMol-9')).toBeInTheDocument()
    expect(within(table).getByText('p. 3')).toBeInTheDocument()
    expect(within(table).getByText('Not reported')).toBeInTheDocument()
    await userEvent.click(within(table).getAllByRole('button', { name: 'Edit' })[1])
    const box = screen.getByLabelText('Cell value')
    await userEvent.clear(box)
    await userEvent.type(box, 'Accuracy')
    await userEvent.click(screen.getByRole('button', { name: /Save/ }))
    await vi.waitFor(() => expect(body(fetch, 'PATCH', '/cells/x2')?.body).toEqual({ value: 'Accuracy' }))
  })
})

describe('Claim check', () => {
  it('shows verdicts with evidence and saves a reviewer override', async () => {
    const report = {
      id: 'r1',
      title: 'Draft',
      status: 'completed',
      reason: '1 sentence(s) without a citation were not checked.',
      source_kind: 'text',
      created_at: '2026-12-30T00:00:00Z',
      summary: { SUPPORTED: 1, CITATION_NOT_FOUND: 1 },
      note: 'Automated decision support.',
      items: [
        {
          id: 'i1',
          claim_text: 'Accuracy improves with depth.',
          citation_text: '[1]',
          verdict: 'SUPPORTED',
          final_verdict: 'SUPPORTED',
          confidence: 0.8,
          explanation: '[1] The passage states it.',
          evidence: [{ chunk_id: 'k1', paper_title: 'Synthetic Paper', page_start: 2, page_end: 2, text: 'Accuracy improves with depth in every run.', decisive: true }],
          suggested_correction: null,
          human_verdict: null,
          human_note: null,
        },
        {
          id: 'i2',
          claim_text: 'Replicated later.',
          citation_text: '[4]',
          verdict: 'CITATION_NOT_FOUND',
          final_verdict: 'CITATION_NOT_FOUND',
          confidence: 0.9,
          explanation: '[4] No matching reference.',
          evidence: [],
          suggested_correction: null,
          human_verdict: null,
          human_note: null,
        },
      ],
    }
    const fetch = mockFetch({
      'GET /claims/reports/r1': () => json(report),
      'GET /claims/reports': () => json([{ ...report, items: undefined }]),
      'PATCH /claims/items/i2': () => json({ ...report.items[1], human_verdict: 'NOT_ENOUGH_EVIDENCE', final_verdict: 'NOT_ENOUGH_EVIDENCE' }),
    })
    render(<ClaimsView />)
    await userEvent.click(await screen.findByRole('button', { name: /Draft/ }))
    const result = await screen.findByRole('region', { name: 'Claim report' })
    expect(within(result).getAllByText('supported').length).toBeGreaterThan(0)
    expect(within(result).getAllByText(/Accuracy improves with depth in every run\./).length).toBeGreaterThan(0)
    expect(within(result).getAllByText('citation not found').length).toBeGreaterThan(0)
    const second = within(result).getByText('Replicated later.').closest('li')!
    await userEvent.selectOptions(within(second).getByLabelText('Reviewer verdict'), 'NOT_ENOUGH_EVIDENCE')
    await userEvent.type(within(second).getByLabelText('Reviewer note'), 'Reference added later')
    await userEvent.click(within(second).getByRole('button', { name: 'Save review' }))
    await vi.waitFor(() =>
      expect(body(fetch, 'PATCH', '/claims/items/i2')?.body).toEqual({ human_verdict: 'NOT_ENOUGH_EVIDENCE', human_note: 'Reference added later' }),
    )
  })
})

describe('Writing', () => {
  it('reports a version conflict instead of overwriting', async () => {
    const doc = {
      id: 'd1',
      kind: 'manuscript',
      title: 'My draft',
      status: 'draft',
      version: 3,
      citation_style: 'apa',
      template: 'generic',
      paper_ids: [],
      generation: null,
      updated_at: '2026-12-30T00:00:00Z',
      sections: [{ id: 's1', key: null, heading: 'Introduction', content: 'Old text.', kind: 'manual', generated: false, edited: false, notes: [] }],
      rendered: { sections: [], references: [], missing_citations: [] },
    }
    const fetch = mockFetch({
      'GET /writing/documents/d1': () => json(doc),
      'GET /writing/documents': () => json([doc]),
      'PATCH /writing/documents/d1': () =>
        json({ error: { code: 'conflict', message: 'This document changed since you opened it (now version 4)' } }, 409),
      'GET /papers': () => json(page),
    })
    render(<WritingView />)
    await userEvent.click(await screen.findByRole('button', { name: 'My draft' }))
    const editor = await screen.findByLabelText('Content of Introduction')
    await userEvent.type(editor, ' New sentence.')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/changed since you opened it/)).toBeInTheDocument()
    const sent = body(fetch, 'PATCH', '/writing/documents/d1')?.body as { version: number; sections: { content: string; edited: boolean }[] }
    expect(sent.version).toBe(3)
    expect(sent.sections[0]).toMatchObject({ content: 'Old text. New sentence.', edited: true })
  })
})
