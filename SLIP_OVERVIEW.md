# Scientific Literature Intelligence Platform (SLIP) — Repository Overview & Future Roadmap

**Course**: UCS503P (2026–27), Thapar Institute of Engineering and Technology  
**Authors**: Paarth Ganesh, Diya Jain  

---

## 1. Directory Structure & Folder Explanations

| Directory | Description & Contents |
|---|---|
| **`backend/`** | **Python 3.12 FastAPI Server & Core Engine**<br>• `app/api/`: REST API routes & Pydantic v2 request/response schemas.<br>• `app/services/`: Core application services (`IngestionService`, `SearchService`, `QAService`, `AnalysisService`, `CorpusService`, `JobRunner`).<br>• `app/retrieval/`: MiniLM-L6-v2 dense embeddings, PostgreSQL BM25 full-text search, Reciprocal Rank Fusion (RRF), and Cross-Encoder reranker.<br>• `app/generation/`: Local Ollama adapter (`qwen2.5:3b`), grounded Q&A prompt templates, citation resolvers, and abstention logic.<br>• `app/db/`: SQLAlchemy 2.x ORM models (`Paper`, `Document`, `Chunk`, `IngestionJob`, `Query`, `Answer`, `Analysis`).<br>• `alembic/`: Database schema migrations (0001–0005).<br>• `tests/`: Unit and integration test suites (`pytest`). |
| **`frontend/`** | **React + TypeScript + Vite Single-Page Application (SPA)**<br>• Modern UI styled with custom Vanilla CSS.<br>• Features: Dashboard, Grounded Ask Q&A, Semantic & Hybrid Search, Corpus Manager & Uploads, Multi-paper Summarisation & Comparison, Query History, and Settings.<br>• Built with Vitest, oxlint, and strict `tsc`. Reverse-proxied via Nginx in Docker. |
| **`report/`** | **76-Page TIET Academic Course Project Report**<br>• Complete LaTeX document (`main.tex`, compiled output `main.pdf`, `figures.pdf`).<br>• Includes 5 custom TikZ UML diagrams (Use Case, Domain/Services Class, Sequence, Activity, Communication), 10 structured chapters, appendices, verified BibTeX references, and static validation script (`check_report.py`). |
| **`docs/`** | **Engineering Documentation & Decision Records**<br>• `docs/requirements/`: Canonical FR (FR-01 to FR-26), IR, and NFR register, plus the Requirements Traceability Matrix (`requirements-traceability-matrix.md`).<br>• `docs/adr/`: Architecture Decision Records (ADR-0001 to ADR-0008).<br>• `docs/implementation/`: Milestone implementation plan (`implementation-plan.md`) and factual execution progress log (`progress.md`).<br>• `docs/evaluation/`: RAG evaluation audit report, dataset methodology, and failure mode documentation. |
| **`eval/`** | **RAG Evaluation Harness & Benchmark Corpus**<br>• Pinned 20-paper NLP arXiv dataset (`corpus.json`) and 50-question gold dataset (`qa_v1.json`).<br>• `eval/runs/`: Reproducible evaluation run JSON logs recording Recall@k, MRR, latency, and groundedness metrics. |
| **`docker/`** | **Containerization Configuration**<br>• `docker-compose.yml`: Multi-container orchestrator bringing up PostgreSQL 17 + pgvector 0.8.0 (`db`), `backend`, and `frontend`/Nginx proxy on `127.0.0.1:8080`. |
| **`data/`** | **Local File Storage**<br>• Persists raw downloaded arXiv PDFs and uploaded PDF files. Git-ignored for privacy. |
| **`Project Proposal/`** | **Original Submitted Proposal**<br>• Initial proposal document (`main.tex`, `main.pdf`). Preserved unchanged as historical reference. |

---

## 2. How the Prototype Works (End-to-End Workflow)

```
[ arXiv ID / PDF Upload ]
           │
           ▼
[ Ingestion Pipeline ] ──► PyMuPDF Page Extraction ──► Token-Window Chunking (256/38)
                                                                 │
                                                                 ▼
                                                  MiniLM Embeddings (384-dim)
                                                                 │
                                                                 ▼
[ PostgreSQL 17 + pgvector ] ◄────────────────── Persisted Chunks & Metadata
           │
           ├──────────────────────────────┬──────────────────────────────┐
           ▼                              ▼                              ▼
  [ Dense HNSW Search ]        [ BM25 Sparse FTS ]           [ RRF Rank Fusion ]
           │                              │                              │
           └──────────────────────────────┴──────────────────────────────┘
                                          │
                                          ▼
                         [ Cross-Encoder Reranker ]
                                          │
                                          ▼
                               [ Grounded Context ]
                                          │
                                          ▼
                         [ Local Ollama (qwen2.5:3b) ]
                                          │
                                          ▼
                     [ Grounded Answer + Validated Citations ]
```

1. **Ingestion & Page-Aware Extraction**:
   - Papers are imported via arXiv ID or validated PDF upload (checking magic bytes, encryption, scanned state, and page limits).
   - PyMuPDF extracts text page-by-page, recording exact page spans and character offsets.

2. **Chunking & Vector Encoding**:
   - Text is split into deterministic 256-token windows with 38-token overlap (`all-MiniLM-L6-v2` tokenizer).
   - Dense 384-dimensional embeddings are generated locally and saved to PostgreSQL using `pgvector` HNSW cosine indexing.

3. **Hybrid Retrieval & Reranking**:
   - Queries execute dual-path search: **Dense Vector (HNSW)** + **Sparse Keyword (PostgreSQL BM25 Full-Text Search)**.
   - Candidates are merged using **Reciprocal Rank Fusion (RRF)** ($k=60$) and re-ordered using a **Cross-Encoder Reranker** (`ms-marco-MiniLM-L-6-v2`).
   - Achieves **Recall@5 = 0.875** and **MRR = 0.701** (meeting NFR-01).

4. **Grounded Generation & Server-Side Citation Verification**:
   - Retrieved passages are supplied as untrusted data inside strict context delimiters.
   - Local Ollama (`qwen2.5:3b`) generates answer claims with passage tags (`[P1]`, `[P2]`).
   - Server validates claims against retrieved context; unverified citations are stripped or flagged, and insufficient evidence triggers explicit abstention.

---

## 3. The Academic Report (`report/main.pdf`)

The repository includes a complete **76-page formal academic course project report** adhering to TIET standards:

- **Compiled PDF**: `report/main.pdf` (with accompanying `report/figures.pdf`).
- **UML Diagrams (TikZ)**:
  1. **Use Case Diagram**: Actors (Researcher, System Administrator) interacting with 18 functional use cases.
  2. **Domain & Services Class Diagrams**: Entity structures (`Paper`, `Document`, `Chunk`, `Answer`) and core service boundaries.
  3. **Sequence Diagram**: Complete step-by-step Q&A execution trace from UI click to Ollama generation and citation validation.
  4. **Activity Diagram**: PDF/arXiv ingestion pipeline with decision gates and retry loops.
  5. **Communication Diagram**: In-memory job queue and service interactions.
- **Chapters**: Covers Introduction, Literature Review, Requirements, Architecture, UML Design, Implementation, Testing & Evaluation, Security & Privacy, Results & Limitations, and Conclusion.

---

## 4. Future Development Roadmap

### Phase 1: Short-Term Enhancements
- **Multi-Modal Extraction (Tables & Figures)**: Integrate LayoutLM / OCR / PDF table parsers to extract structured tables directly, preventing value misreads in flattened text.
- **Streaming Response Generation**: Implement Server-Sent Events (SSE) / WebSockets in FastAPI and React for real-time token streaming during LLM Q&A.

### Phase 2: System & Scale Expansion
- **Multi-User Support & RBAC**: Add JWT/OAuth2 authentication, user workspace separation, role-based access control, and user query analytics.
- **Hierarchical & Small-to-Big Chunking**: Implement parent-child chunking where 128-token granular chunks are used for vector retrieval, but expanded 512-token parent section contexts are fed to the LLM.

### Phase 3: Advanced Intelligence & Integration
- **Graph RAG & Entity Linkage**: Build a knowledge graph linking authors, concepts, methods, datasets, and citation networks across imported papers.
- **External Database Connectors**: Add automated connectors to Semantic Scholar, PubMed, and IEEE Xplore APIs.
