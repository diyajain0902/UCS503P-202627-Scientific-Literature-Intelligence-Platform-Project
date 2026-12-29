# SLIP platform expansion: architecture assessment and implementation plan

Date: 2026-12-30. Branch: `slip-platform-expansion`. Baseline (before any change): 147 backend unit
tests, 86 backend integration tests (PostgreSQL 17 + pgvector 0.8.0) and 47 frontend tests, all passing.

## 1. What exists (verified against the code, not the docs)

| Layer | Verified implementation | Notes |
|-------|-------------------------|-------|
| Frontend | React 19, TypeScript 6, Vite 8, Vitest; no router library (hand-written `/app/<view>` routing), no state library; hand-written CSS design tokens (`styles/base.css`) | 6 views: home, ask, library, compare, history, settings |
| API | FastAPI, `/api/v1`, routers `health`, `routes` (papers, jobs, search), `corpus` (upload, delete, arXiv search, stats, settings), `qa`, `analyses` | Error envelope `{"error":{"code","message"}}` from typed `AppError`s |
| Composition | `app/container.py` builds long-lived services; tests inject doubles (`tests/fakes.py`) | Good seam for new services |
| Database | PostgreSQL 17, pgvector 0.8.0, SQLAlchemy 2, Alembic (6 revisions) | Tables: papers, documents, chunks, ingestion_jobs, queries, answers, answer_evidence, answer_citations, analyses |
| Ingestion | arXiv client (allow-listed hosts, throttled, defusedxml), PDF upload (magic bytes, size/page caps, encryption), PyMuPDF page-aware extraction, 256-token chunks with page + char provenance | Content-addressed file store (`sha256.pdf`) |
| Embeddings | `sentence-transformers/all-MiniLM-L6-v2`, 384-d, normalised; HNSW index | |
| Retrieval | dense, BM25 (stored tsvector), hybrid RRF, cross-encoder rerank (`ms-marco-MiniLM-L-6-v2`), title expansion | `SearchService.search` |
| Generation | `GenerationProvider` protocol, `OllamaProvider` (qwen2.5:3b), JSON-schema constrained decoding, label-based citations validated server side | Strong grounding contract (ADR-0006) to reuse everywhere |
| Analyses | summary, synthesis, 6-field extraction, comparison | `AnalysisService` |
| Jobs | in-process `ThreadPoolExecutor` for ingestion only; interrupted jobs failed on start | ADR-0005 |
| Evaluation | Recall@k, MRR, citation validity, abstention harness, run records | `app/evaluation/` |
| Security | Upload validation, SSRF allow-list, parameterised SQL, prompt-injection delimiting, CORS allow-list, nginx CSP | **No users, no authentication, no authorisation (risk S3)** |

## 2. Gaps against the expansion brief

1. **Identity and tenancy are missing.** Every feature that is "per user" or "per workspace" depends on this, so it
   is Phase 1. The corpus is global today.
2. Discovery has one provider (arXiv). No DOI/venue/citation metadata is stored on papers.
3. No projects, collections, annotations, notes, tasks, references, matrices, graph, claim verification or
   workspaces.
4. Only one background job type (ingestion). The new long-running AI pipelines need a generic job runner with
   status, progress, retry and failure handling.
5. No PDF viewer in the frontend; PDFs are not served to the browser at all.
6. No export beyond a client-side BibTeX button.

## 3. Reuse decisions

| Need | Reuse | New |
|------|-------|-----|
| Evidence for any AI output | `SearchService.search(..., paper_ids=...)` (hybrid + rerank), `build_prompt` delimiting, label citations, `check_citations` | `FieldExtractor` (generalises the 6-field extraction to any field list), quote verification (`app/generation/grounding.py`) |
| LLM calls | `GenerationProvider` / `OllamaProvider` | `LLMService`: per-task option overrides, retry on malformed output, usage log (latency, tokens) |
| Background work | `JobRunner` pattern | `background_jobs` table + `BackgroundJobService` (kinds registered by services) |
| Full-text import | Existing ingestion pipeline (arXiv + upload) | Metadata-only papers (`source = 'metadata'`) for discovered non-arXiv papers; "attach PDF" upload targets an existing paper |
| Paper similarity | Chunk embeddings already stored | Paper centroid = `avg(embedding)` in SQL (pgvector), no re-embedding |
| Exports | PyMuPDF (already a dependency) renders HTML to PDF via `Story` | `openpyxl` (XLSX), `python-docx` (DOCX); LaTeX is generated text |

## 4. Key architecture decisions

- **Shared document store, per-user access.** A paper/document is stored once (dedup by DOI, arXiv ID, SHA-256,
  normalised title + year + author overlap). Access is granted through `library_items` (personal) and
  `workspace_papers` (shared). Every corpus query is filtered through `AccessService.paper_ids(user)`; search
  receives it as a hard boundary (`allowed_paper_ids`) that sits *outside* the existing title-scoping logic, so
  measured Q&A behaviour (ADR-0009) is unchanged inside the boundary.
- **Legacy data adoption.** The existing corpus, history and analyses have no owner. The first account registered
  adopts every orphan row (documented; a single-user install keeps its data).
- **Authentication.** Email + password, `hashlib.scrypt` (n=2^14, r=8, p=1, 16-byte salt; stdlib, no new
  dependency). Opaque 256-bit session tokens, stored as SHA-256 hashes, sent as an `HttpOnly; SameSite=Lax`
  cookie (browser) or `Authorization: Bearer` (API clients). Cookie-authenticated unsafe requests must carry
  `X-SLIP-CSRF: 1` (a custom header cannot be sent cross-site without a CORS pre-flight the allow-list refuses).
- **RBAC on the server.** `viewer < editor < admin < owner`; checked in services, never only in the UI. Workspace
  isolation is tested.
- **Graph in PostgreSQL, not Neo4j.** Expected scope sizes are thousands of nodes per user/workspace. Adjacency
  tables with indexes and a bounded `WITH RECURSIVE` query for citation paths are sufficient; a graph database
  would add an operational dependency with no measured benefit. Frontend: **Cytoscape.js** (built-in zoom, pan,
  drag, selection, layouts, handles thousands of elements on canvas). React Flow targets node-editor UIs; D3 would
  mean re-implementing interaction.
- **Verified vs inferred everywhere.** Graph edges carry `verified` + `origin` (`metadata`, `extraction`,
  `computed`, `user`). Claim verdicts carry automated status and a separate human status. Gaps carry
  `explicit` / `inferred` / `opportunity` and an "unverified novelty" note.
- **Grounding checks beyond labels.** Evidence and claim pipelines require the model to quote the span it relies
  on; the server verifies the quote occurs in the passage (normalised fuzzy match). Unverifiable quotes downgrade
  the verdict. Semantic similarity alone never yields SUPPORTED.
- **Privacy.** Generation stays local (Ollama). Discovery providers receive only the user's search text or public
  identifiers; never document text.

## 5. Implementation plan (phases, adjusted for dependencies)

| Phase | Scope |
|-------|-------|
| 1 Foundation | users, sessions, audit log, rate limiting, access service, legacy endpoint protection, PDF serving, paper metadata columns, generic background jobs, LLM service |
| 2 Discover + Organise | provider adapters (arXiv, Semantic Scholar, OpenAlex, Crossref, PubMed, Europe PMC, CORE), dedup/merge, saved searches/history, import, citation explorer, recommendations, projects, collections, annotations, notes, references (6 styles, BibTeX/RIS/CSL-JSON), literature matrix with exports |
| 3 Intelligence | methodology extraction + comparison, evidence/contradiction analysis, trends, gap engine, proposal generator |
| 4 Writing | literature review writer, writing assistant, document export (DOCX/PDF/LaTeX, IEEE/ACM/Springer/generic presets), quality checker |
| 5 Productivity | progress tracker, subscriptions, notifications, digest, email (if SMTP configured) |
| 6 Advanced | knowledge graph, claim verification, workspaces (members, invitations, roles, activity, shared content, comments, notes with optimistic concurrency) |
| 7 Hardening | tests, docs, status files |

Progress is tracked in `IMPLEMENTATION_STATUS.md` (repository root); feature documentation in
`FEATURES_IMPLEMENTED.md`.
