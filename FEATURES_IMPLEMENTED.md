# Features implemented: SLIP platform expansion

This guide explains what each feature does, where to find it and what it does not do. Test status
for every row is in `IMPLEMENTATION_STATUS.md`, and settings are in `.env.example`.

## Principles that apply everywhere

- **Grounded or labelled.** AI text is written from retrieved passages of papers you can access. Its
  citations are checked on the server and link back to a page. A field the paper does not state
  shows **Not reported**. Planning text with no source, such as a timeline or budget, is labelled a
  draft or suggestion.
- **Verbatim evidence.** Evidence, claim and gap verdicts only count a quote the model copied word
  for word from a passage. Small differences from PDF extraction are tolerated, paraphrase is not.
  An unverified quote downgrades the verdict.
- **No overclaiming.** Gaps are "possible" gaps with a novelty caution. Trend counts from OpenAlex
  are "indicative". The quality checker states it is not a plagiarism score or AI-text detector.
  Claim verdicts are "decision support" and can be overridden by a reviewer.
- **Privacy.** Documents, drafts and questions go only to the configured local model (Ollama).
  Discovery, alerts and reference lookups send search text and public identifiers (DOI, arXiv,
  PMID) to academic APIs, never document text.
- **Access control on the server.** Every endpoint checks ownership or workspace role (owner, admin,
  editor, viewer) before reading or writing. Hiding a button in the UI is only a convenience. One
  user's or workspace's private papers never appear in another's search, graph, matrix or claim
  check.

## Accounts and workspaces (Collaborate)

| Feature | Where | Notes |
|---|---|---|
| Register / sign in / sign out | start screen | Passwords: 10+ characters, scrypt-hashed. Sessions: HttpOnly cookie + CSRF header, or Bearer token for scripts. `SLIP_REGISTRATION_OPEN=false` makes later accounts invitation-only |
| Workspaces | Workspaces | Create; invite by e-mail with a one-time link that only works for that address; change roles; remove members; share papers; activity feed |
| Comments and notes | Reader, projects | Threaded annotation replies; notes use version numbers, so a stale save gets a conflict instead of overwriting |

## Discover

| Feature | Where | Notes |
|---|---|---|
| Federated search | Discover → Search | OpenAlex, Semantic Scholar, Crossref, arXiv, PubMed, Europe PMC, CORE. Each source's status (ok, error, skipped) is shown. Results are deduplicated by DOI, arXiv, PMID or title/year/authors, then ranked by semantic similarity and agreement between sources |
| Exact identifier lookup | Discover → Search | Searching a bare DOI (`10.…`, `doi:…`, `https://doi.org/…`) or arXiv id puts the exact work first |
| Filters | "Filters and sources" | Year range, venue, type, open access, minimum citations, must-mention terms, sort, source selection. Filters are applied after merging, so every source obeys them |
| Import | Import button | arXiv works go through the full-text pipeline. Others are added as metadata-only records (attach a PDF later) |
| Citation exploration | References / Cited by / Related | Ranked; only metadata is fetched |
| Recommendations | Discover → Recommended | From your interests and library, each with the reason it was suggested; "Not relevant" excludes that work from later recommendations; works already in your library are never suggested |
| Saved searches and history | Discover tabs | Re-run a saved search in one click |
| Alerts | Alerts | Topic, keyword, author and followed-paper (new citations) alerts. They run in the background (`SLIP_ALERTS_INTERVAL_MINUTES`) and on demand, with in-app notifications deduplicated per user. Optional e-mail digest: needs SMTP settings and the user's opt-in |

## Organise

| Feature | Where | Notes |
|---|---|---|
| Projects | Projects | Papers with reading status (to read, reading, read), tasks with due dates, collections, progress statistics |
| PDF reader | Reader | pdf.js rendering of stored PDFs (streamed only to users allowed to read the paper). Select text to highlight, add a note or bookmark it. Reply, resolve or delete annotations |
| Reference manager | References | Add from library papers; import BibTeX, RIS or CSL-JSON (the formats Zotero, Mendeley, EndNote and JabRef exchange); export the same formats; formatted bibliography in APA, IEEE, MLA, Harvard, Vancouver or Chicago; duplicate detection and merge. Missing metadata is listed, not invented |

## Understand

| Feature | Where | Notes |
|---|---|---|
| Literature matrix | Matrix | Pick papers and columns (12 presets plus custom instructions). A background job fills each cell with a value and page citations, or Not reported. Cells can be edited by hand (manual values survive regeneration). Exports: CSV, XLSX, PDF |
| Methodology comparison | Research & gaps → Methodology | Cited fields per paper, shared datasets and metrics, comparability caveats, reproducibility signals |
| Evidence analysis | Research & gaps → Evidence | Per-paper stance on a question (supports, contradicts, mixed, unrelated), each with a verified quote and conditions |
| Trends | Research & gaps → Trends | From your collection (years, venues, extracted methods and datasets), plus OpenAlex publication counts labelled indicative |
| Research gaps | Research & gaps → Gaps | Explicit gaps (clustered limitations and future work, cited), inferred gaps (concentration on few datasets) and opportunities (unseen method × dataset pairs, with an OpenAlex count). Each has evidence, confidence and a novelty caution. Accept or reject them; "Write a proposal" opens the writer with the gap |

## Innovate

| Feature | Where | Notes |
|---|---|---|
| Knowledge graph | Knowledge graph | Built in the background from your library or a workspace. Nodes: papers, authors, venues, concepts, datasets, methods, metrics. Metadata edges are verified (solid lines). AI-extracted edges are dashed and carry the statement and pages; computed similarity edges are dashed too. Filter to verified relations; click a node for its relations and provenance. Stored in PostgreSQL, drawn with Cytoscape |

## Write

| Feature | Where | Notes |
|---|---|---|
| Proposal generator | Writing → New → Research proposal | Background, problem, gap (from a selected gap and its evidence), objectives and methodology grounded in the chosen papers. Planning sections and a timeline template are labelled suggestions |
| Literature review writer | Writing → New → Literature review | Themes, then grounded paragraphs. Citations become `[[cite:paper-id]]` markers; unsupported sentences are flagged `[unsupported: …]` |
| Editor | Writing | Edit headings and text, add or remove sections. Saving sends the version you started from, so a concurrent change is reported as a conflict instead of being overwritten. Regenerating keeps sections you edited |
| Writing assistant | Writing → side panel | Paraphrase, clarity, academic tone, shorten, expand, grammar, transitions. Citation markers are preserved; dropped citations or new numbers are reported as warnings. "Find sources" suggests passages from your library (retrieval only) |
| Quality check | Writing → Run quality check | Structure, uncited or unsupported paragraphs, long sentences, undefined acronyms, incomplete reference metadata, word-for-word overlap with cited sources. Not a plagiarism score |
| Export | Writing → Export | DOCX, PDF, Markdown, LaTeX zip (`main.tex` + `references.bib`) with generic, IEEE, ACM or Springer templates and any of the six citation styles |
| Claim check | Claim check | Paste text, upload PDF/DOCX/TXT/MD/TeX (20 MB max) or pick a document. Each cited sentence goes through these stages: extract claims, parse references, resolve each reference (library, then DOI/arXiv/title lookup), retrieve passages, model judgement with a verbatim-quote check, number check, verdict. Verdicts: SUPPORTED, PARTIALLY_SUPPORTED, CONTRADICTED, NOT_ENOUGH_EVIDENCE, CITATION_NOT_FOUND, CITATION_MISMATCH. Reviewers can override with a note; CSV export |

## Known limitations

See `IMPLEMENTATION_STATUS.md`, "Blockers and limitations". The main ones:
- Semantic Scholar and CORE need API keys to be checked live.
- AI quality depends on the local model (default `qwen2.5:3b`) and has not been measured against
  human labels.
- The rate limiter is per process.
- There is no direct Zotero or Mendeley account sync; use file import and export.
- Real SMTP delivery has not been tested.
