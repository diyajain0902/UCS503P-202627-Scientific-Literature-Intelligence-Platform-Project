"""Corpus browsing and management (FR-07, FR-16, FR-17, FR-22)."""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import ColumnElement, Text, and_, delete, exists, extract, func, or_, select, true
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import InvalidInputError, NotFoundError
from app.db.models import Answer, Chunk, Document, IngestionJob, Paper, PaperSource, Query
from app.db.platform_models import LibraryItem, WorkspacePaper
from app.ingestion.storage import FileStore
from app.services.access import accessible_paper_ids_query


@dataclass(frozen=True)
class PaperSummary:
    paper: Paper
    page_count: int | None
    chunk_count: int


@dataclass(frozen=True)
class PaperFilter:
    """All fields optional; combined with AND (FR-16)."""

    source: str | None = None
    category: str | None = None
    year: int | None = None
    title: str | None = None
    user_id: uuid.UUID | None = None
    """Restrict to papers this user may read (always set by the API)."""
    author: str | None = None
    venue: str | None = None
    has_full_text: bool | None = None

    def conditions(self) -> list[ColumnElement[bool]]:
        conditions: list[ColumnElement[bool]] = []
        if self.user_id is not None:
            conditions.append(Paper.id.in_(accessible_paper_ids_query(self.user_id)))
        if self.author:
            escaped = self.author.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append(func.cast(Paper.authors, Text()).ilike(f"%{escaped}%", escape="\\"))
        if self.venue:
            escaped = self.venue.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append(Paper.venue.ilike(f"%{escaped}%", escape="\\"))
        if self.has_full_text is not None:
            has_doc = exists().where(Document.paper_id == Paper.id)
            conditions.append(has_doc if self.has_full_text else ~has_doc)
        if self.source:
            conditions.append(Paper.source == self.source)
        if self.category:
            conditions.append(Paper.categories.contains([self.category]))
        if self.year:
            conditions.append(
                or_(Paper.year == self.year, extract("year", Paper.published_at) == self.year)
            )
        if self.title:
            escaped = self.title.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append(Paper.title.ilike(f"%{escaped}%", escape="\\"))
        return conditions


@dataclass(frozen=True)
class CorpusStats:
    papers: int
    papers_by_source: dict[str, int]
    chunks: int
    pages: int
    jobs_by_state: dict[str, int]
    answers_by_status: dict[str, int] = field(default_factory=dict)


class CorpusService:
    def __init__(self, session_factory: sessionmaker[Session], store: FileStore) -> None:
        self._sessions = session_factory
        self._store = store

    def _summaries(
        self, session: Session, conditions: list[ColumnElement[bool]], limit: int, offset: int
    ) -> list[PaperSummary]:
        chunk_counts = (
            select(Chunk.document_id, func.count().label("n"))
            .group_by(Chunk.document_id)
            .subquery()
        )
        statement = (
            select(Paper, Document.page_count, func.coalesce(chunk_counts.c.n, 0))
            .outerjoin(Document, Document.paper_id == Paper.id)
            .outerjoin(chunk_counts, chunk_counts.c.document_id == Document.id)
            .order_by(Paper.created_at.desc(), Paper.id)
            .limit(limit)
            .offset(offset)
        )
        if conditions:
            statement = statement.where(and_(*conditions))
        return [
            PaperSummary(paper=paper, page_count=pages, chunk_count=int(count))
            for paper, pages, count in session.execute(statement).all()
        ]

    def list_papers(
        self, limit: int, offset: int, filters: PaperFilter | None = None
    ) -> tuple[list[PaperSummary], int]:
        conditions = (filters or PaperFilter()).conditions()
        with self._sessions() as session:
            count = select(func.count()).select_from(Paper)
            if conditions:
                count = count.where(and_(*conditions))
            total = session.scalar(count) or 0
            return self._summaries(session, conditions, limit, offset), int(total)

    def get_paper(self, paper_id: uuid.UUID, user_id: uuid.UUID | None = None) -> PaperSummary:
        conditions: list[ColumnElement[bool]] = [Paper.id == paper_id]
        if user_id is not None:
            conditions.append(Paper.id.in_(accessible_paper_ids_query(user_id)))
        with self._sessions() as session:
            found = self._summaries(session, conditions, 1, 0)
        if not found:
            raise NotFoundError(f"paper {paper_id} not found")
        return found[0]

    def update_metadata(
        self,
        paper_id: uuid.UUID,
        *,
        title: str | None,
        authors: list[str] | None,
        abstract: str | None,
        user_id: uuid.UUID | None = None,
    ) -> PaperSummary:
        """Edit title/authors/abstract on an uploaded paper (FR-16).

        arXiv metadata is canonical (fetched from arXiv at import time) and not user-editable here.
        """
        if user_id is not None:
            self.get_paper(paper_id, user_id)
        with self._sessions() as session:
            paper = session.get(Paper, paper_id)
            if paper is None:
                raise NotFoundError(f"paper {paper_id} not found")
            if paper.source not in (PaperSource.UPLOAD, PaperSource.METADATA):
                raise InvalidInputError(
                    "only uploaded papers' metadata can be edited; arXiv metadata is canonical"
                )
            if title is not None:
                paper.title = title
            if authors is not None:
                paper.authors = authors
            if abstract is not None:
                paper.abstract = abstract
            session.commit()
        return self.get_paper(paper_id, user_id)

    def delete_paper(self, paper_id: uuid.UUID, user_id: uuid.UUID | None = None) -> bool:
        """Remove a paper from the user's library; delete it with its document, chunks, and stored
        file once no library or workspace references it (AC-07.3, AC-16.2). Returns True if the
        paper itself was deleted.

        Q&A history keeps its evidence snapshots (foreign keys become NULL).
        """
        with self._sessions() as session:
            paper = session.get(Paper, paper_id)
            if paper is None:
                raise NotFoundError(f"paper {paper_id} not found")
            if user_id is not None:
                if session.get(LibraryItem, (user_id, paper_id)) is None:
                    raise NotFoundError(f"paper {paper_id} not found")
                session.execute(
                    delete(LibraryItem).where(
                        LibraryItem.user_id == user_id, LibraryItem.paper_id == paper_id
                    )
                )
                still_used = session.scalar(
                    select(
                        exists().where(LibraryItem.paper_id == paper_id)
                        | exists().where(WorkspacePaper.paper_id == paper_id)
                    )
                )
                if still_used:
                    session.commit()
                    return False
            key = paper.document.storage_key if paper.document is not None else None
            session.delete(paper)
            session.commit()
        if key is not None:
            self._store.delete(key)
        return True

    def get_job(self, job_id: uuid.UUID, user_id: uuid.UUID | None = None) -> IngestionJob:
        with self._sessions() as session:
            job = session.get(IngestionJob, job_id)
        if job is None or (user_id is not None and str(user_id) not in (job.requested_by or [])):
            raise NotFoundError(f"job {job_id} not found")
        return job

    def list_jobs(
        self, limit: int, state: str | None = None, user_id: uuid.UUID | None = None
    ) -> list[IngestionJob]:
        with self._sessions() as session:
            statement = select(IngestionJob).order_by(
                IngestionJob.created_at.desc(), IngestionJob.id
            )
            if user_id is not None:
                statement = statement.where(IngestionJob.requested_by.contains([str(user_id)]))
            if state:
                statement = statement.where(IngestionJob.state == state)
            return list(session.scalars(statement.limit(limit)).all())

    def categories(self, user_id: uuid.UUID | None = None) -> list[str]:
        statement = select(func.jsonb_array_elements_text(Paper.categories).label("c")).distinct()
        if user_id is not None:
            statement = statement.where(Paper.id.in_(accessible_paper_ids_query(user_id)))
        with self._sessions() as session:
            rows = session.execute(statement).all()
        return sorted(str(r.c) for r in rows)

    def stats(self, user_id: uuid.UUID | None = None) -> CorpusStats:
        """Counts over the papers, jobs and answers visible to ``user_id`` (all if None)."""
        papers_cond: list[ColumnElement[bool]] = []
        jobs_cond: list[ColumnElement[bool]] = []
        answers_cond: list[ColumnElement[bool]] = []
        if user_id is not None:
            papers_cond.append(Paper.id.in_(accessible_paper_ids_query(user_id)))
            jobs_cond.append(IngestionJob.requested_by.contains([str(user_id)]))
            answers_cond.append(
                Answer.query_id.in_(select(Query.id).where(Query.user_id == user_id))
            )
        with self._sessions() as session:

            def grouped(
                column: ColumnElement[str], conditions: list[ColumnElement[bool]]
            ) -> dict[str, int]:
                statement = select(column, func.count()).group_by(column)
                if conditions:
                    statement = statement.where(and_(*conditions))
                rows = session.execute(statement).all()
                return {str(key): int(n) for key, n in rows}

            doc_scope = (
                select(Document.id)
                .join(Paper, Paper.id == Document.paper_id)
                .where(and_(*papers_cond) if papers_cond else true())
            )
            chunks = select(func.count()).select_from(Chunk).where(Chunk.document_id.in_(doc_scope))
            pages = select(func.sum(Document.page_count)).where(Document.id.in_(doc_scope))
            paper_count = select(func.count()).select_from(Paper)
            if papers_cond:
                paper_count = paper_count.where(and_(*papers_cond))
            return CorpusStats(
                papers=int(session.scalar(paper_count) or 0),
                papers_by_source=grouped(Paper.source, papers_cond),  # type: ignore[arg-type]
                chunks=int(session.scalar(chunks) or 0),
                pages=int(session.scalar(pages) or 0),
                jobs_by_state=grouped(IngestionJob.state, jobs_cond),  # type: ignore[arg-type]
                answers_by_status=grouped(Answer.status, answers_cond),  # type: ignore[arg-type]
            )
