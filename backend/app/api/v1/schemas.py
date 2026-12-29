"""Request/response schemas for the v1 API."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.db.models import IngestionJob
from app.services.corpus import PaperSummary
from app.services.search import SearchResult


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class ArxivImportRequest(BaseModel):
    arxiv_id: str = Field(min_length=1, max_length=64, examples=["1706.03762"])


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    state: str
    source_ref: str
    display_name: str | None
    paper_id: uuid.UUID | None
    error: str | None
    attempts: int
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None

    @classmethod
    def of(cls, job: IngestionJob) -> "JobOut":
        return cls.model_validate(job)


class PaperOut(BaseModel):
    id: uuid.UUID
    source: str
    arxiv_id: str | None
    arxiv_version: int | None
    title: str
    authors: list[str]
    abstract: str | None
    categories: list[str]
    published_at: datetime | None
    page_count: int | None
    chunk_count: int
    created_at: datetime
    # Bibliographic metadata (expansion). Null means unknown; never invented.
    doi: str | None = None
    venue: str | None = None
    year: int | None = None
    publication_type: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None
    url: str | None = None
    open_access: bool | None = None
    citation_count: int | None = None
    keywords: list[str] = Field(default_factory=list)
    external_ids: dict[str, str] = Field(default_factory=dict)
    provenance: list[str] = Field(default_factory=list)
    has_full_text: bool = False

    @classmethod
    def of(cls, summary: PaperSummary) -> "PaperOut":
        paper = summary.paper
        return cls(
            doi=paper.doi,
            venue=paper.venue,
            year=paper.year or (paper.published_at.year if paper.published_at else None),
            publication_type=paper.publication_type,
            volume=paper.volume,
            issue=paper.issue,
            pages=paper.pages,
            publisher=paper.publisher,
            url=paper.url,
            open_access=paper.open_access,
            citation_count=paper.citation_count,
            keywords=paper.keywords or [],
            external_ids=paper.external_ids or {},
            provenance=paper.provenance or [],
            has_full_text=summary.page_count is not None,
            id=paper.id,
            source=paper.source,
            arxiv_id=paper.arxiv_id,
            arxiv_version=paper.arxiv_version,
            title=paper.title,
            authors=paper.authors,
            abstract=paper.abstract,
            categories=paper.categories,
            published_at=paper.published_at,
            page_count=summary.page_count,
            chunk_count=summary.chunk_count,
            created_at=paper.created_at,
        )


class PaperMetadataUpdate(BaseModel):
    """Edit title/authors/abstract on an uploaded paper (FR-16). At least one field must be set."""

    title: str | None = Field(default=None, min_length=1, max_length=300)
    authors: list[str] | None = Field(default=None, max_length=50)
    abstract: str | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "PaperMetadataUpdate":
        if self.title is None and self.authors is None and self.abstract is None:
            raise ValueError("at least one of title, authors, abstract must be set")
        return self


class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    top_k: int | None = Field(default=None, ge=1)
    paper_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)
    search_mode: str | None = Field(default=None, pattern="^(dense|bm25|hybrid|hybrid_rerank)$")


class SearchPaperRef(BaseModel):
    id: uuid.UUID
    title: str
    arxiv_id: str | None
    arxiv_version: int | None


class SearchHitOut(BaseModel):
    rank: int
    chunk_id: uuid.UUID
    score: float
    """Cosine similarity of query and chunk (all search modes)."""
    rank_score: float | None
    """Ordering score of the search mode (BM25, RRF, or cross-encoder); null for dense."""
    text: str
    page_start: int
    page_end: int
    char_start: int
    char_end: int
    paper: SearchPaperRef


class SearchResponse(BaseModel):
    query: str
    top_k: int
    embedding_model: str
    took_ms: float
    results: list[SearchHitOut]

    @classmethod
    def of(cls, query: str, top_k: int, result: SearchResult) -> "SearchResponse":
        return cls(
            query=query,
            top_k=top_k,
            embedding_model=result.embedding_model,
            took_ms=result.took_ms,
            results=[
                SearchHitOut(
                    rank=rank,
                    chunk_id=hit.chunk.id,
                    score=round(hit.score, 6),
                    rank_score=None if hit.rank_score is None else round(hit.rank_score, 6),
                    text=hit.chunk.text,
                    page_start=hit.chunk.page_start,
                    page_end=hit.chunk.page_end,
                    char_start=hit.chunk.char_start,
                    char_end=hit.chunk.char_end,
                    paper=SearchPaperRef(
                        id=hit.paper.id,
                        title=hit.paper.title,
                        arxiv_id=hit.paper.arxiv_id,
                        arxiv_version=hit.paper.arxiv_version,
                    ),
                )
                for rank, hit in enumerate(result.hits, start=1)
            ],
        )


class CheckOut(BaseModel):
    ok: bool
    detail: str


class ReadinessResponse(BaseModel):
    status: str
    checks: dict[str, CheckOut]
