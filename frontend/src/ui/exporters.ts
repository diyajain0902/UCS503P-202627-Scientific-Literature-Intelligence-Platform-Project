import { formatPages, type Paper, type QAAnswer } from '../api/client'

/** An answered question as Markdown: claims with their valid citation labels, then the cited sources. */
export function answerToMarkdown(answer: QAAnswer): string {
  const lines = [`**Q:** ${answer.question}`, '']
  const cited = new Set<string>()
  for (const claim of answer.claims) {
    const labels = claim.citations.filter((c) => c.valid).map((c) => c.label)
    labels.forEach((label) => cited.add(label))
    const marks = labels.map((label) => `[${label}]`).join('')
    const flag = claim.support === 'unsupported' ? ' _(unsupported)_' : ''
    lines.push(`- ${claim.text}${marks ? ` ${marks}` : ''}${flag}`)
  }
  const sources = answer.evidence.filter((e) => cited.has(e.label))
  if (sources.length > 0) {
    lines.push('', '**Sources**')
    for (const e of sources) {
      const arxiv = e.arxiv_id ? ` (arXiv:${e.arxiv_id}${e.arxiv_version ? `v${e.arxiv_version}` : ''})` : ''
      lines.push(`- [${e.label}] ${e.paper_title}, ${formatPages(e.page_start, e.page_end)}${arxiv}`)
    }
  }
  return lines.join('\n')
}

const BIBTEX_SPECIAL = /[{}&%$#_]/g
const STOP = new Set(['a', 'an', 'the', 'of', 'on', 'for', 'and', 'with', 'to', 'in', 'by'])

function bibValue(text: string): string {
  return text.replace(/\s+/g, ' ').trim().replace(BIBTEX_SPECIAL, (ch) => `\\${ch}`)
}

function keyPart(text: string): string {
  return text
    .normalize('NFKD')
    .replace(/[^A-Za-z0-9]/g, '')
    .toLowerCase()
}

function baseKey(paper: Paper): string {
  const surname = keyPart(paper.authors[0]?.trim().split(/\s+/).at(-1) ?? '') || 'anon'
  const year = paper.published_at?.slice(0, 4) ?? ''
  const word = paper.title.split(/[\s:,-]+/).find((w) => w.length > 2 && !STOP.has(w.toLowerCase())) ?? 'paper'
  return `${surname}${year}${keyPart(word)}`
}

/** BibTeX @misc entries (arXiv eprint fields where known); keys are unique within the export. */
export function papersToBibtex(papers: Paper[]): string {
  const used = new Map<string, number>()
  return papers
    .map((paper) => {
      const base = baseKey(paper)
      const n = used.get(base) ?? 0
      used.set(base, n + 1)
      const key = n === 0 ? base : `${base}${String.fromCharCode(97 + ((n - 1) % 26))}`
      const fields: [string, string][] = [['title', `{${bibValue(paper.title)}}`]]
      if (paper.authors.length > 0) fields.push(['author', `{${paper.authors.map(bibValue).join(' and ')}}`])
      if (paper.published_at) fields.push(['year', `{${paper.published_at.slice(0, 4)}}`])
      if (paper.arxiv_id) {
        fields.push(['eprint', `{${paper.arxiv_id}}`], ['archivePrefix', '{arXiv}'])
        if (paper.categories[0]) fields.push(['primaryClass', `{${bibValue(paper.categories[0])}}`])
        fields.push(['url', `{https://arxiv.org/abs/${paper.arxiv_id}}`])
      }
      const body = fields.map(([name, value]) => `  ${name} = ${value},`).join('\n')
      return `@misc{${key},\n${body}\n}`
    })
    .join('\n\n')
    .concat('\n')
}

/** Save text as a file in the browser. */
export function downloadText(filename: string, text: string, type = 'text/plain'): void {
  const url = URL.createObjectURL(new Blob([text], { type }))
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}
