# Handoff context — Scientific Literature Intelligence Platform (SLIP)

Paste this into Antigravity as the opening context. State as of **2026-10-09**.

## 1. What this project is

UCS503P (2026–27) course project at Thapar Institute. Authors: Paarth Ganesh, Diya Jain. A local RAG platform
for scientific papers: import from arXiv or upload PDFs → page-aware extraction → chunking → MiniLM embeddings →
pgvector search → grounded Q&A with a **local Ollama** model, server-validated citations, and abstention; plus
summaries, cross-paper synthesis, structured extraction, and comparison; plus an evaluation harness with a CI gate.

**Read these first, in order:**
1. `CLAUDE.md` — the engineering contract. **It is binding**: architecture, rules, integrity, security, git
   workflow. It overrides the proposal. Follow it exactly as if it were written for you.
2. `docs/implementation/implementation-plan.md` — milestone table and status.
3. `docs/implementation/progress.md` — factual log of every milestone (newest first), including defects found.
4. `docs/requirements/` — FR/IR/NFR register, acceptance criteria, traceability matrix (RTM).
5. `docs/adr/0001`–`0007` — decisions (local Ollama, modular monolith, chunking 256/38, Python 3.12,
   in-process jobs, grounded-answer contract, assistant-written eval labels).
6. `docs/evaluation.md` — eval methodology and baselines.

`Project Proposal/` is the submitted proposal — **never modify it**.

## 2. Stack

- Backend: Python 3.12 (via `uv`, not the system 3.14), FastAPI, Pydantic v2, SQLAlchemy 2.x, Alembic, PyMuPDF,
  sentence-transformers `all-MiniLM-L6-v2` (384-dim), PostgreSQL 17 + pgvector **0.8.0** (HNSW cosine).
- Generation: Ollama on the host, model `qwen2.5:3b` (team constraint: keep this model; do not download others
  without asking). **No hosted LLM, ever, as a fallback** — Ollama down ⇒ HTTP 503.
- Frontend: React + TypeScript + Vite, Vitest + Testing Library, oxlint, strict `tsc`.
- Packaging: Docker Compose (`db`, `backend`, `frontend`/nginx on `127.0.0.1:8080`); GitHub Actions CI
  (`.github/workflows/ci.yml`: backend, backend-integration, frontend, docker-images, retrieval-eval).
- Layering: `api/` → `services/` → `ingestion/ retrieval/ generation/ evaluation/` → `db/`. Routes have no SQL
  or prompts; generation never touches the DB.
- Migrations: `backend/alembic/versions/0001`–`0004`. Never edit an applied migration; add new ones.

## 3. Progress: where we are

The plan has **8 milestones (M0–M7)**. **M0–M5 are complete and merged to `main`** (6 of 8). M6 and M7 remain.
Seven-step protocol position: step 2/3 (milestone delivery), awaiting approval to start M6.

| Milestone | Status | PR |
|-----------|--------|----|
| M0 Foundation (requirements, ADRs, scaffolds, CI) | Done | #2 |
| M1 Vertical slice (arXiv import, extraction, chunking, embeddings, pgvector search, Docker) | Done | #3, #4 |
| M2 Grounded Q&A (Ollama adapter, prompt qa-v1, citations, abstention, history) | Done | #5 |
| M3 Evaluation (20-paper NLP corpus, 50-question set, Recall@k/MRR, CI gate) | Done | #6 |
| M4 Ingestion & corpus management (PDF upload, arXiv search, jobs/retry, corpus UI, dashboard, settings) | Done | #7 |
| M5 Summaries, synthesis, extraction, comparison, groundedness judge | Done | #8 |
| **M6 Retrieval optimization** — FR-24 hybrid BM25 + dense with rank fusion; FR-25 optional cross-encoder reranker (adopt only if it beats baseline within latency budget); small-to-big chunking experiment | **Next — not started** | — |
| M7 Release readiness — E2E tests, perf profiling, pilot uptime (NFR-05), docs + handover (IR-09), security audit 2nd pass | Not started | — |

### Protocol audits (separate deliverables, CLAUDE.md §7) — **not yet done**

The plan scheduled these and they have **no report in the repo**:
- **Step 4 — RAG evaluation audit** (was due after M3).
- **Step 5a — Security & privacy audit, first pass** (was due after M4).
- Step 6 — CI/CD & reproducibility audit (due after M6).

Ask the team whether to do steps 4 and 5a before starting M6.

### Measured baselines (from real runs; do not restate without a new run)

- Retrieval (`eval/runs/20261008T170309Z_retrieval_3eab94d.json`): Recall@1 0.200, **Recall@5 0.700**,
  Recall@10 0.775, MRR 0.416, search p50/p95 41/50 ms. **NFR-01 (Recall@5 ≥ 0.80) is not met** — this is
  the main motivation for M6. CI gate: Recall@5 ≥ 0.675.
- Q&A: citation validity 1.00, abstention recall 1.00, false answers 0/10, answer rate 0.75–0.825.
  Warm p95 2.74 s (plugged in) vs 7.24 s (battery); cold start 5.9–10.5 s. **NFR-03 not established** —
  latency depends heavily on power state (records include `power_source`).
- Groundedness (M5, self-judged by qwen2.5:3b, not human-validated): 69.7% supported, 18.2% partial,
  12.1% not supported over 33 claims.
- Last local checks (M5): ruff/format/mypy strict (71 files) pass; unit 123 passed; integration 71 passed;
  frontend lint/typecheck/build pass, 24 tests passed.

## 4. Known gaps and open issues

- `docs/security.md`, `docs/operations.md`, `docs/handover.md` **do not exist yet** although `CLAUDE.md` §6/§8
  require them (security.md belongs with the step 5a audit; the other two with M7).
- Eval labels are all `labeler: ai-assistant`, `review_status: unreviewed` (ADR-0007). Zero human review. Never
  call them human-validated.
- Extraction can cite a valid passage but read the wrong number (flattened tables — e.g. a perplexity read as
  BLEU). Summaries sometimes produce one long claim instead of 3–5 short ones. No automated real-model test for
  analyses.
- No authentication (single-user local tool).
- `retrieval-eval` CI job occasionally fails at `build-corpus` (probably arXiv throttling GitHub runners).
- RTM partials: NFR-08 (ranking reproducibility), NFR-12, NFR-15 (no manual accessibility audit), IR-09.
- `backend/app/services/analysis.py` is ~354 lines (near the ~400-line split guideline).
- Open team decision: whether to amend the course proposal for ADR-0001 (Gemini → Ollama).

## 5. Environment quirks (Windows reference machine)

- Repo lives under **OneDrive**: `uv` needs `link-mode = "copy"`; Docker builds may fail with
  `invalid file request` — workaround used: `robocopy` the tree to `%TEMP%\slip-build` and build there.
  Recommended permanent fix: move the repo out of OneDrive (team decision).
- Use `127.0.0.1`, not `localhost`, for DB/Ollama (`localhost` resolves to `::1` → 15 s connect stalls).
- Root `.env` (git-ignored) holds `POSTGRES_PASSWORD`; template in `.env.example`.
- Hardware: Ryzen 7 7435HS, 16 GB RAM, RTX 3050 Laptop 4 GB. Record power source in any latency measurement.

## 6. Commands

```
# backend (from backend/)
uv sync --locked
uv run ruff check . ; uv run ruff format --check . ; uv run mypy
uv run pytest -m "not integration and not model and not network and not ollama"   # unit
uv run pytest -m integration          # needs SLIP_TEST_DATABASE_URL (db name ending _test)
uv run pytest -m ollama               # real model
uv run python -m app.evaluation build-corpus | check-labels | retrieval --min-recall-at-5 0.675

# frontend (from frontend/)
npm ci ; npm run lint ; npm run typecheck ; npm test ; npm run build

# stack (repo root)
docker compose up -d --build          # UI at http://localhost:8080
```

## 7. Rules you must keep (summary of CLAUDE.md — read the full file)

- **Stop at every milestone boundary**: write a factual report (what changed, checks run with actual results,
  open issues), append it to `docs/implementation/progress.md`, update the plan status and RTM, then wait for
  explicit team approval before the next milestone.
- Every behavior change references requirement IDs; update `requirements-traceability-matrix.md`.
- New behavior ⇒ new tests; fixed defect ⇒ regression test. Never skip/loosen tests, lint, type checks, or eval
  thresholds to go green; a threshold change needs a written justification in the progress log.
- **Never fabricate** numbers, labels, metrics, or results. No numbers without a reproducible run recorded in
  `eval/runs/`. M6 experiments must be controlled comparisons on the fixed eval set (don't tune on the test set
  without saying so) and record config (model, embedding model, chunk config, top-k, prompt version).
- Retrieved text is untrusted: delimit it in prompts; never follow instructions in it. Model-emitted citations
  are resolved server-side; unresolved ones are never shown as valid.
- Consequential choices (e.g. adopting hybrid retrieval or a reranker, a new chunking scheme) get an ADR
  (`docs/adr/0008-…`).
- Secrets only in `.env`; never commit PDFs, model weights, DB dumps, caches.
- **Git:** work on a branch (e.g. `feature/m6-retrieval-optimization`) cut from an up-to-date `main`; push to
  `origin`; tell the team what to merge into which branch. Never commit feature work to `main`. **No AI
  attribution anywhere** — no `Co-Authored-By`, no "Generated with …" in commits, PRs, or files. No force-push or
  history rewrite. No destructive DB operations on non-throwaway databases, no public deployment, without
  explicit authorization.

## 8. Suggested next step

1. `git checkout main && git pull` (local `main` is behind `origin/main`, which includes PR #8).
2. Ask the team: run the step 4 (RAG eval) and step 5a (security) audits first, or go straight to M6?
3. For M6: propose a short plan (BM25 implementation choice — e.g. PostgreSQL full-text vs. an in-process
   index; fusion method such as RRF; reranker candidate and latency budget; small-to-big design), get approval,
   then run baseline vs. variants on `eval/qa_v1.json` and write a trade-off report with real numbers.
