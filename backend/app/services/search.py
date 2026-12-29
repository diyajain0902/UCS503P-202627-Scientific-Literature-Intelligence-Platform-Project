"""Hybrid and dense semantic search service (FR-08, FR-24, FR-25)."""

import time
import uuid
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import DependencyUnavailableError, InvalidInputError
from app.retrieval.embedding import Embedder
from app.retrieval.rerank import RerankerProtocol
from app.retrieval.search import (
    MAX_EXPANSION_TITLES,
    ChunkHit,
    dominant_paper,
    installed_pgvector_version,
    paper_rows,
    papers_owning_terms,
    pgvector_version_problem,
    search_bm25_chunks,
    search_chunks,
    search_hybrid_chunks,
    titles_named_in,
)


@dataclass(frozen=True)
class SearchResult:
    hits: list[ChunkHit]
    embedding_model: str
    took_ms: float
    expanded_titles: tuple[str, ...] = ()
    """Papers whose title-expanded query added candidates (named in the question, or dominant)."""
    named_titles: tuple[str, ...] = ()
    """Papers the question names; retrieval was restricted to them (empty if not restricted)."""


def _cosine(hit: ChunkHit, vector: list[float]) -> float:
    """Cosine similarity of unit vectors (the embedder normalises queries and chunks)."""
    return float(sum(a * b for a, b in zip(hit.chunk.embedding, vector, strict=True)))


class SearchService:
    title_candidate_multiplier = 2
    """Title-expanded candidates added per requested hit (see ``_add_title_candidates``)."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        embedder: Embedder,
        max_top_k: int,
        search_mode: str = "hybrid_rerank",
        rrf_k: int = 60,
        candidate_multiplier: int = 4,
        reranker: RerankerProtocol | None = None,
        dense_weight: float = 1.0,
        sparse_weight: float = 1.0,
    ) -> None:
        self._sessions = session_factory
        self._embedder = embedder
        self._max_top_k = max_top_k
        self._search_mode = search_mode
        self._rrf_k = rrf_k
        self._candidate_multiplier = candidate_multiplier
        self._reranker = reranker
        self._dense_weight = dense_weight
        self._sparse_weight = sparse_weight
        self._pgvector_checked = False

    @property
    def embedding_model(self) -> str:
        return self._embedder.model_name

    @property
    def search_mode(self) -> str:
        return self._search_mode

    def describe(self, search_mode: str | None = None) -> dict[str, Any]:
        """Retrieval configuration recorded with answers, analyses, and evaluation runs (NFR-09)."""
        mode = search_mode or self._search_mode
        config: dict[str, Any] = {"search_mode": mode, "embedding_model": self.embedding_model}
        if mode in {"hybrid", "hybrid_rerank"}:
            config.update(
                rrf_k=self._rrf_k,
                candidate_multiplier=self._candidate_multiplier,
                dense_weight=self._dense_weight,
                sparse_weight=self._sparse_weight,
            )
        if mode == "hybrid_rerank":
            config["reranker_model"] = self._reranker.model_name if self._reranker else None
        return config

    def validate(self, query: str, top_k: int) -> str:
        """Cheap input checks (no database); returns the whitespace-normalised query."""
        cleaned = " ".join(query.split())
        if not cleaned:
            raise InvalidInputError("query must contain text")
        if not 1 <= top_k <= self._max_top_k:
            raise InvalidInputError(f"top_k must be between 1 and {self._max_top_k}")
        return cleaned

    def search(
        self,
        query: str,
        top_k: int,
        paper_ids: list[uuid.UUID] | None = None,
        search_mode: str | None = None,
        expand_titles: bool = False,
        allowed_paper_ids: list[uuid.UUID] | None = None,
    ) -> SearchResult:
        """``allowed_paper_ids`` is the access boundary (the papers the caller may read). It is
        applied outside every other scoping rule, so title scoping (ADR-0009) behaves exactly as
        before *within* the boundary. ``None`` means no boundary (internal callers, evaluation)."""
        cleaned = self.validate(query, top_k)

        mode = search_mode or self._search_mode
        if mode not in {"dense", "bm25", "hybrid", "hybrid_rerank"}:
            raise InvalidInputError(
                f"invalid search_mode '{mode}'; expected 'dense', 'bm25', 'hybrid', or "
                "'hybrid_rerank'"
            )

        started = time.perf_counter()
        boundary: list[uuid.UUID] | None = None
        if allowed_paper_ids is not None:
            allowed = set(allowed_paper_ids)
            if paper_ids:
                paper_ids = [pid for pid in paper_ids if pid in allowed]
            if not allowed or (paper_ids is not None and not paper_ids):
                return SearchResult(hits=[], embedding_model=self._embedder.model_name, took_ms=0.0)
            boundary = list(allowed)
        restrict = paper_ids or boundary

        named: list[str] = []
        named_ids: list[uuid.UUID] = []
        folded = cleaned.casefold()
        expand = expand_titles and mode == "hybrid_rerank"
        with self._sessions() as session:
            self._require_supported_pgvector(session)
            if expand:
                rows = paper_rows(session, restrict)
                titles = [title for _, title in rows]
                named = [title for title in titles if title.casefold() in folded]
                for title in [
                    *titles_named_in(cleaned, titles),
                    *papers_owning_terms(session, cleaned, restrict),
                ]:
                    if title not in named:
                        named.append(title)
                named = named[:MAX_EXPANSION_TITLES]
                named_ids = [pid for pid, title in rows if title in named]

        # A question that names papers is answered from those papers: a passage from another
        # paper cannot say how much energy training *DistilBERT* used (measured wrong-paper
        # answers, ADR-0009). An explicit paper filter from the caller always wins.
        scope = paper_ids or named_ids or boundary
        vector = self._embedder.embed([cleaned])[0]
        candidates = self._candidates(cleaned, vector, top_k, scope, mode)
        expanded: list[str] = []
        if expand:
            expanded = [title for title in named if title.casefold() not in folded]
            if not named:
                # Paper-level feedback: if one paper dominates the first results, the question
                # is about that paper even though it does not name it. Inferred, so not scoped.
                dominant = dominant_paper(candidates[:top_k])
                if dominant is not None and dominant.casefold() not in folded:
                    expanded = [dominant]
            if expanded:
                candidates = self._add_title_candidates(
                    cleaned, vector, expanded, candidates, top_k, scope
                )

        if mode == "hybrid_rerank" and self._reranker is not None:
            # Runs after the session is released: inference does not need a DB connection.
            hits = self._reranker.rerank(cleaned, candidates, top_k)
        else:
            hits = candidates[:top_k]

        return SearchResult(
            hits=hits,
            embedding_model=self._embedder.model_name,
            took_ms=round((time.perf_counter() - started) * 1000, 1),
            expanded_titles=tuple(expanded),
            named_titles=tuple(named) if named_ids and not paper_ids else (),
        )

    def _candidates(
        self,
        query: str,
        vector: list[float],
        top_k: int,
        paper_ids: list[uuid.UUID] | None,
        mode: str,
    ) -> list[ChunkHit]:
        """Ranked candidates: the final list for dense, bm25 and hybrid; the re-ranker's input
        (``max(top_k * multiplier, 20)`` fused hits) for hybrid_rerank."""
        with self._sessions() as session:
            if mode == "dense":
                return search_chunks(session, vector, top_k, paper_ids)
            if mode == "bm25":
                return search_bm25_chunks(session, query, vector, top_k, paper_ids)
            candidate_k = max(top_k * self._candidate_multiplier, 20)
            return search_hybrid_chunks(
                session=session,
                query_vector=vector,
                query_text=query,
                top_k=candidate_k if mode == "hybrid_rerank" else top_k,
                paper_ids=paper_ids,
                candidate_k=candidate_k,
                rrf_k=self._rrf_k,
                dense_weight=self._dense_weight,
                sparse_weight=self._sparse_weight,
            )

    def _add_title_candidates(
        self,
        question: str,
        vector: list[float],
        titles: list[str],
        candidates: list[ChunkHit],
        top_k: int,
        paper_ids: list[uuid.UUID] | None,
    ) -> list[ChunkHit]:
        """Add the best ``top_k`` hits for the question plus the paper's title to the candidates.

        Additive, never a replacement: replacing the query with a title-expanded one was measured
        to push detail passages out (answer rate 0.95 -> 0.825 on eval/qa_v1.json). The re-ranker
        then orders the union against the original question. Each candidate's ``score`` becomes
        the higher of its cosine with the question and with the expanded question, so a passage
        about the named paper (a bare "LLaMA" embeds far from its abstract) can pass the evidence
        threshold.
        """
        expanded = " ".join([question, *titles])
        expanded_vector = self._embedder.embed([expanded])[0]
        extra_k = top_k * self.title_candidate_multiplier
        extra = self._candidates(expanded, expanded_vector, extra_k, paper_ids, "hybrid")
        merged = {hit.chunk.id: hit for hit in candidates}
        for hit in extra:
            merged.setdefault(hit.chunk.id, hit)
        return [
            replace(hit, score=max(_cosine(hit, vector), _cosine(hit, expanded_vector)))
            for hit in merged.values()
        ]

    def _require_supported_pgvector(self, session: Session) -> None:
        """Fail with a clear 503 instead of a database error on an unsupported pgvector version."""
        if self._pgvector_checked:
            return
        problem = pgvector_version_problem(installed_pgvector_version(session))
        if problem is not None:
            raise DependencyUnavailableError(f"Search unavailable: {problem}")
        self._pgvector_checked = True
