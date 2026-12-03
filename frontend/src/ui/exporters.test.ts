import { describe, expect, it } from 'vitest'
import type { QAAnswer } from '../api/client'
import { paper } from '../test/fixtures'
import { answerToMarkdown, papersToBibtex } from './exporters'

const evidence = (label: string, title: string, page: number) => ({
  label,
  rank: 1,
  score: 0.6,
  chunk_id: `c-${label}`,
  paper_id: 'p',
  paper_title: title,
  arxiv_id: '1706.03762',
  arxiv_version: 7,
  page_start: page,
  page_end: page,
  text: 'passage',
})

const answer: QAAnswer = {
  id: 'a',
  query_id: 'q',
  question: 'What is the Transformer?',
  status: 'answered',
  reason: null,
  claims: [
    { index: 0, text: 'It relies on attention only.', support: 'cited', citations: [{ label: 'P1', valid: true }] },
    { index: 1, text: 'It won every award.', support: 'unsupported', citations: [{ label: 'P9', valid: false }] },
  ],
  evidence: [evidence('P1', 'Attention Is All You Need', 2), evidence('P2', 'Unused Paper', 5)],
  generation_model: 'qwen2.5:3b',
  prompt_version: 'qa-v1',
  embedding_model: 'm',
  timings: { retrieval_ms: 1, generation_ms: 1, latency_ms: 2 },
  prompt_tokens: null,
  completion_tokens: null,
  created_at: '2026-12-03T00:00:00Z',
}

describe('answerToMarkdown', () => {
  it('keeps valid citations, flags unsupported claims and lists only cited sources', () => {
    expect(answerToMarkdown(answer)).toBe(
      [
        '**Q:** What is the Transformer?',
        '',
        '- It relies on attention only. [P1]',
        '- It won every award. _(unsupported)_',
        '',
        '**Sources**',
        '- [P1] Attention Is All You Need, p. 2 (arXiv:1706.03762v7)',
      ].join('\n'),
    )
  })
})

describe('papersToBibtex', () => {
  it('writes an arXiv @misc entry with an author-year-word key', () => {
    const bib = papersToBibtex([
      paper({
        title: 'Attention Is All You Need',
        authors: ['Ashish Vaswani', 'Noam Shazeer'],
        arxiv_id: '1706.03762',
        published_at: '2017-06-12T00:00:00Z',
      }),
    ])
    expect(bib).toContain('@misc{vaswani2017attention,')
    expect(bib).toContain('  author = {Ashish Vaswani and Noam Shazeer},')
    expect(bib).toContain('  eprint = {1706.03762},')
    expect(bib).toContain('  year = {2017},')
  })

  it('escapes BibTeX specials, keeps keys unique and handles uploads without metadata', () => {
    const upload = paper({ title: 'Notes on 100% & {braces}', authors: [], arxiv_id: null, categories: [] })
    const bib = papersToBibtex([upload, upload])
    expect(bib).toContain('title = {Notes on 100\\% \\& \\{braces\\}},')
    expect(bib).toContain('@misc{anonnotes,')
    expect(bib).toContain('@misc{anonnotesa,')
    expect(bib).not.toContain('eprint')
  })
})
