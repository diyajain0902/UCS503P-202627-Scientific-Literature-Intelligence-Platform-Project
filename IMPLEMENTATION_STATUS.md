# Implementation status: SLIP platform expansion

Status values: `NOT_STARTED`, `IN_PROGRESS`, `IMPLEMENTED` (code exists, not covered by an automated
test that was run), `TESTED` (automated tests that exercise it were run and passed, named below),
`BLOCKED`. Backend and UI are rated separately because they are verified differently.
"Browser-checked" means the page was driven by hand against the real backend, PostgreSQL and the
local model (see "End-to-end browser check"); it is not an automated test.

Last updated: 2026-12-30. Nothing has been committed yet; all work is in the working tree of branch
`slip-platform-expansion`.

## How this was verified

| Check | Command | Result (2026-12-30) |
|---|---|---|
| Backend lint | `cd backend && uv run ruff check . && uv run ruff format --check .` | clean |
| Backend types | `cd backend && uv run mypy` (strict) | clean, 133 files |
| Backend tests (unit + PostgreSQL integration + real embedding/reranker models) | `SLIP_TEST_DATABASE_URL=… uv run pytest -m "not network and not ollama and not e2e"` | **321 passed**, 20 deselected |
| Dependency audit (CI `dependency-audit` job) | `uvx pip-audit -r <uv export>` and `npm audit --audit-level=high` | no known vulnerabilities in either |
| Live provider checks | `uv run pytest -m network tests/test_discovery_live.py` | 6 passed, 3 skipped (see feature 1) |
| Frontend types | `cd frontend && npm run typecheck` | clean |
| Frontend lint | `cd frontend && npm run lint` | 0 warnings, 0 errors |
| Frontend tests | `cd frontend && npm test` | **53 passed** (47 existing + 6 new in `src/features/platform/platform.test.tsx`) |
| Frontend build | `cd frontend && npm run build` | succeeds; pdf.js and Cytoscape are split into lazily loaded chunks |
| Migrations on an empty database | `uv run alembic upgrade head` on a fresh PostgreSQL 17 + pgvector database | 0001 → 0008 applied |
| LaTeX templates | `tectonic -X compile` on the generic, IEEE, ACM and Springer exports | all four compiled (manual; not in CI) |

Baseline before the expansion: 147 backend unit + 86 integration + 47 frontend tests, all passing.
The `dependency-audit` CI job was already failing on `main`. pip-audit found 45 known
vulnerabilities in certifi, filelock, opentelemetry-api, setuptools and transformers; npm audit
found vite (critical), parse5 and undici (high). This branch upgrades them in the lockfiles to
fixed versions: transformers 5.27.1, with huggingface-hub 2.8.0, tokenizers 0.23.3 and
sentence-transformers 6.3.0, which it needs; vite 8.4.6, parse5 8.1.1, undici 8.14.1. The version
ranges in `pyproject.toml` and `package.json` are unchanged. The tests that load the real
embedding and reranker models pass on the upgraded stack.

### End-to-end browser check (manual, 2026-12-30)

Real backend on a throwaway PostgreSQL database, Vite dev server, local Ollama `qwen2.5:3b`, live
academic APIs:

- Account registration and sign-in through the UI, session cookie, grouped navigation, sign-out.
- **Discover:** a live search returned results from OpenAlex, Crossref, arXiv, PubMed and Europe PMC,
  merged across sources. Semantic Scholar's 429 response and CORE's missing key are shown per source
  rather than hidden. Searching `arXiv:1706.03762` returned the exact paper first. Import ran the
  real arXiv full-text pipeline: 45 chunks embedded.
- **Reader:** pdf.js rendered the stored PDF and the text layer allowed selection. A highlight with a
  note was saved and drawn at the selected position.
- **Knowledge graph:** built from metadata (1 paper, 8 authors, verified edges) and drawn with
  Cytoscape. The node panel lists relations with their provenance.
- **Literature matrix:** the real model filled 5 columns, each with page citations.
- **Claim check:** a true claim came back SUPPORTED with a verified quote. A reference to a work that
  does not exist came back CITATION_NOT_FOUND, citing the five sources that were searched. A claim
  with a wrong BLEU figure (52.0; the paper reports 28.4) came back NOT_ENOUGH_EVIDENCE: the model
  answered "contradicts", but its quote was not verbatim, so the verdict was downgraded. This is
  conservative by design; a reviewer can override it.

Bugs found by this check and fixed, each with a regression test or a CSS fix:
- A bare DOI or arXiv id was searched as keywords; it is now resolved exactly
  (`test_bare_identifier_is_resolved_exactly_and_ranked_first`).
- Matrix cells were stacked by a global `.pending` style; status classes are now namespaced.
- Title-only references were never looked up, and the title parser picked the venue
  (`tests/test_claims_unit.py`).
- The model's explanations were cut off mid-word by the schema length cap. They are now trimmed to
  whole sentences, and a verbatim quote is accepted from any retrieved passage, not only the
  labelled one.
- pdf.js's global stylesheet leaked a `.spread { white-space: nowrap }` rule into SLIP's own layout.
  Only the text-layer rules are kept now, scoped to the reader.

## Platform foundations

| Area | Status | Evidence / notes |
|---|---|---|
| Accounts: register, login, logout, sessions, password change, profile, audit log | TESTED | `tests/test_platform_security.py`; UI sign-in/registration `platform.test.tsx` (AuthGate) |
| Password hashing (scrypt), opaque session tokens stored as SHA-256 | TESTED | same |
| Cookie auth + CSRF header for unsafe methods; bearer tokens for API clients | TESTED | backend same; UI test asserts `X-SLIP-CSRF: 1` and `credentials: same-origin` |
| Per-user isolation of papers, search, PDFs, Q&A history, analyses | TESTED | same; search applies `allowed_paper_ids` as a hard boundary |
| Legacy data adoption by first account | TESTED | same |
| Rate limiting (auth per IP, AI per user), JSON body cap, security headers | TESTED (auth limit, body cap) | in-memory limiter: per-process only (documented limitation) |
| Background jobs (generic table, retry, interrupted-job recovery) | TESTED | matrix, writing, graph and claim tests; `fail_interrupted` on startup |
| LLM service (per-task options, schema retry, usage log without prompt text) | TESTED | via matrix, research, writing and claims tests |
| Cited field extractor with cache | TESTED | `tests/test_matrix_integration.py` |
| Migrations 0007 (platform) and 0008 (extraction cache) | TESTED | `tests/test_db_schema.py` (drift check + downgrade/upgrade); fresh-database upgrade above |
| Session expiry in the UI (401 → sign-in screen) | IMPLEMENTED | `slip:unauthorized` event in `api/client.ts`; not covered by an automated test |

## Features (prompt numbering)

| # | Feature | Backend | UI | Evidence / what is missing |
|---|---|---|---|---|
| 1 | Multi-source discovery, dedup, filters, saved searches, history | TESTED | TESTED (search, source status, import); browser-checked | `test_discovery_unit.py`, `test_discovery_integration.py`, `platform.test.tsx`. Live: OpenAlex, Crossref, PubMed, Europe PMC, arXiv confirmed. Semantic Scholar returned 429 (shared pool): **unverified** without `SLIP_SEMANTIC_SCHOLAR_API_KEY`. CORE **unverified** (needs `SLIP_CORE_API_KEY`) |
| 2 | Citation discovery (references, citing, related, recent citations) | TESTED (mocked) | IMPLEMENTED | `test_explore_citations_ranks_and_scopes`; UI buttons on each result |
| 3 | Recommendations (interests + library, explained, feedback) | TESTED (mocked) | IMPLEMENTED | `test_saved_searches_interests_feedback_and_recommendations` |
| 4 | Advanced filters | TESTED | IMPLEMENTED | applied after merging so every source obeys them |
| 5 | Projects, collections, notes, tasks, reading status | TESTED | IMPLEMENTED | `test_platform_security.py`; `ProjectsView` |
| 6 | PDF reader with highlights, notes, bookmarks, comments, replies, resolve | TESTED | IMPLEMENTED; browser-checked | backend annotations API + authorised PDF stream; pdf.js rendering is not exercised in jsdom, so there is no automated UI test |
| 7 | Literature matrix with CSV/XLSX/PDF export | TESTED | TESTED (cited cells, Not reported, edit); browser-checked with real model | `test_matrix_integration.py`, `platform.test.tsx` |
| 8 | Reference manager (6 styles; BibTeX/RIS/CSL-JSON; duplicates) | TESTED | IMPLEMENTED | `test_references_unit.py`, `test_references_integration.py`. Zotero/Mendeley work through BibTeX/RIS/CSL-JSON files; **direct account sync NOT_STARTED** |
| 9 | Methodology extraction and comparison | TESTED (scripted model) | IMPLEMENTED | `test_methodology_and_comparison` |
| 10 | Contradiction and evidence analysis | TESTED (scripted model) | IMPLEMENTED | `test_evidence_analysis_verifies_quotes` |
| 11 | Trend analysis | TESTED (mocked OpenAlex) | IMPLEMENTED | OpenAlex counts labelled indicative |
| 12 | Research gap engine | TESTED (scripted model) | IMPLEMENTED | every gap carries a novelty caution and human review; "Write a proposal" hands the gap to the writer |
| 13 | Proposal generator | TESTED (scripted model) | IMPLEMENTED | `test_proposal_from_gap_with_edits_and_conflicts` |
| 14 | Literature review writer | TESTED (scripted model) | IMPLEMENTED | `test_literature_review_generation_and_exports` |
| 15 | Writing assistant + citation suggestions | TESTED (scripted model) | IMPLEMENTED | `test_assistant_citations_and_quality` |
| 16 | DOCX / PDF / LaTeX export with templates | TESTED | IMPLEMENTED | `test_writing_unit.py`, `test_writing_integration.py`; tectonic compile (manual) |
| 17 | Quality checker | TESTED | IMPLEMENTED | explicitly not a plagiarism score or AI-text detector |
| 18 | Progress tracker | TESTED | IMPLEMENTED | `/projects/{id}/progress`; shown on the Projects page |
| 19 | Alerts and notifications | TESTED (mocked OpenAlex) | IMPLEMENTED | `test_alerts_integration.py`; real SMTP delivery **unverified** |
| 20 | Exports and integrations | TESTED (file exports) | IMPLEMENTED | matrix CSV/XLSX/PDF, references BibTeX/RIS/CSL-JSON, documents DOCX/PDF/LaTeX/Markdown, claims CSV. **Direct Zotero/Mendeley/Google Drive integrations NOT_STARTED** |
| 21 | Knowledge graph | TESTED | IMPLEMENTED; browser-checked | `test_knowledge_graph` |
| 22 | Claim verification engine | TESTED (scripted model) | TESTED (verdicts, evidence, override); browser-checked with real model | `test_claim_verification_pipeline`, `test_claims_from_upload_and_author_year`, `test_claims_unit.py`, `platform.test.tsx` |
| 23 | Collaborative workspaces (RBAC, invitations, activity, comments, notes with conflict detection) | TESTED | IMPLEMENTED | `test_platform_security.py`; RBAC is enforced on the server, so the UI only hides controls as a convenience |
| — | Writing version-conflict handling in the UI | — | TESTED | `platform.test.tsx` (409 is shown and the user's edits are not overwritten) |

## Blockers and limitations

- Semantic Scholar and CORE live behaviour cannot be confirmed without API keys.
- With the default `qwen2.5:3b` model, AI outputs are noticeably weaker than with larger models.
  In the browser check the claim verifier was conservative: a contradiction was downgraded to
  NOT_ENOUGH_EVIDENCE because the model's quote was not verbatim. No AI evaluation set with human
  labels exists yet for claim verdicts, gaps or matrix cells, so accuracy is **not measured**.
- The rate limiter is in-memory (single process). Multiple API replicas need a shared store.
- E-mail digests are implemented but real SMTP delivery has not been tested.
- No browser end-to-end test suite (e.g. Playwright) runs in CI. UI coverage comes from component
  tests plus the manual check above.

## Exact next steps

1. AI evaluation set: about 50 human-labelled claims (all six verdicts) and matrix cells; report
   verdict accuracy and cell precision for `qwen2.5:3b` and a larger local model.
2. Playwright smoke test for sign-in → import → matrix → claim check against the Docker stack.
3. Shared rate-limit store (PostgreSQL or Redis) before running several API processes.
4. Direct Zotero/Mendeley sync (file interchange works today); real SMTP delivery check.
