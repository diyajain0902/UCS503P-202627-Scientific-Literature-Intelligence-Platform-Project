"""Ingestion pipeline for arXiv imports and PDF uploads (FR-02, FR-03, FR-04 to FR-07, FR-17).

Each job moves through explicit states; progress is committed per state so clients can poll it. All
derived data for a paper (document + chunks) is written in a single transaction, so a failed run
never leaves partial chunks behind.
"""

import hashlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import AppError, ConflictError, DocumentRejectedError, NotFoundError
from app.db.models import (
    TERMINAL_JOB_STATES,
    Chunk,
    Document,
    IngestionJob,
    JobKind,
    JobState,
    Paper,
    PaperSource,
)
from app.db.platform_models import LibraryItem
from app.ingestion.arxiv import ArxivId, ArxivMetadata, ArxivSource
from app.ingestion.chunking import ChunkingConfig, ChunkSpec, Tokenizer, chunk_document
from app.ingestion.pdf import EXTRACTOR_VERSION, ExtractedDocument, extract_pdf, inspect_pdf
from app.ingestion.storage import FileStore
from app.retrieval.embedding import Embedder

logger = logging.getLogger(__name__)

_MAX_ERROR_CHARS = 1000
_MAX_TITLE_CHARS = 300


def _now() -> datetime:
    return datetime.now(UTC)


def _apply_metadata(paper: Paper, meta: ArxivMetadata) -> None:
    paper.arxiv_version = meta.version
    paper.title = meta.title
    paper.authors = meta.authors
    paper.abstract = meta.abstract
    paper.categories = meta.categories
    paper.published_at = meta.published_at
    paper.source_updated_at = meta.updated_at
    if meta.published_at is not None:
        paper.year = meta.published_at.year
    paper.url = paper.url or f"https://arxiv.org/abs/{meta.arxiv_id}"
    paper.open_access = True
    if "arxiv" not in (paper.provenance or []):
        paper.provenance = [*(paper.provenance or []), "arxiv"]


def clean_title(raw: str | None) -> str | None:
    cleaned = " ".join((raw or "").split())[:_MAX_TITLE_CHARS]
    return cleaned or None


@dataclass(frozen=True)
class _Prepared:
    """A PDF that has been extracted, chunked, and embedded, ready to persist."""

    data: bytes
    sha256: str
    extracted: ExtractedDocument
    chunker_version: str
    specs: list[ChunkSpec]
    vectors: list[list[float]]


class IngestionService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        arxiv: ArxivSource,
        embedder: Embedder,
        tokenizer_provider: Callable[[], Tokenizer],
        store: FileStore,
        chunking: ChunkingConfig,
        max_pdf_bytes: int,
        max_pdf_pages: int,
    ) -> None:
        self._sessions = session_factory
        self._arxiv = arxiv
        self._embedder = embedder
        self._tokenizer_provider = tokenizer_provider
        self._store = store
        self._chunking = chunking
        self._max_pdf_bytes = max_pdf_bytes
        self._max_pdf_pages = max_pdf_pages

    def search_arxiv(self, text: str, max_results: int) -> list[tuple[ArxivMetadata, int | None]]:
        """arXiv search results with the stored version of each paper, if already imported."""
        results = self._arxiv.search(text, max_results)
        ids = [meta.arxiv_id for meta in results]
        with self._sessions() as session:
            stored = dict(
                session.execute(
                    select(Paper.arxiv_id, Paper.arxiv_version).where(Paper.arxiv_id.in_(ids))
                ).all()
            )
        return [(meta, stored.get(meta.arxiv_id)) for meta in results]

    # ---- requests -------------------------------------------------------------------------------

    def request_arxiv_import(
        self, raw_id: str, user_id: uuid.UUID | None = None
    ) -> tuple[IngestionJob, bool]:
        """Create a queued job, or return the in-flight job for the same identifier."""
        return self._request(JobKind.ARXIV_IMPORT, str(ArxivId.parse(raw_id)), None, user_id)

    def request_upload(
        self,
        data: bytes,
        filename: str | None,
        title: str | None,
        user_id: uuid.UUID | None = None,
        target_paper_id: uuid.UUID | None = None,
    ) -> tuple[IngestionJob, bool]:
        """Validate an uploaded PDF, store it under a content hash, and queue a job (FR-03).

        ``target_paper_id`` attaches the PDF to an existing metadata-only paper (the caller must
        have checked access). A PDF already in the store is not duplicated: the uploader, who holds
        the identical bytes, gets the existing paper in their library and a 409 naming it.
        """
        if len(data) > self._max_pdf_bytes:
            raise DocumentRejectedError(
                f"File is larger than the {self._max_pdf_bytes // (1024 * 1024)} MB limit"
            )
        embedded_title = inspect_pdf(data, self._max_pdf_pages)
        sha256 = hashlib.sha256(data).hexdigest()
        with self._sessions() as session:
            existing = session.execute(
                select(Paper.id, Paper.title)
                .join(Document, Document.paper_id == Paper.id)
                .where(Document.sha256 == sha256)
            ).first()
        if existing is not None:
            added = False
            if user_id is not None:
                with self._sessions() as session:
                    if session.get(LibraryItem, (user_id, existing.id)) is None:
                        session.add(LibraryItem(user_id=user_id, paper_id=existing.id))
                        session.commit()
                        added = True
            suffix = "; it has been added to your library" if added else ""
            raise ConflictError(
                f"This PDF is already in the corpus as '{existing.title}' "
                f"(paper {existing.id}){suffix}"
            )
        if target_paper_id is not None:
            with self._sessions() as session:
                target = session.get(Paper, target_paper_id)
                if target is None:
                    raise NotFoundError(f"paper {target_paper_id} not found")
                if target.document is not None:
                    raise ConflictError("This paper already has a PDF")
                title = title or target.title
        name = clean_title(title) or embedded_title or clean_title(filename) or "Untitled upload"
        self._store.save(sha256, data)
        return self._request(JobKind.PDF_UPLOAD, sha256, name, user_id, target_paper_id)

    def retry(
        self, job_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> tuple[IngestionJob, bool]:
        """Re-queue a failed job (AC-17.2)."""
        with self._sessions() as session:
            job = session.get(IngestionJob, job_id)
        if job is None or (user_id is not None and str(user_id) not in (job.requested_by or [])):
            raise NotFoundError(f"job {job_id} not found")
        if job.state != JobState.FAILED.value:
            raise ConflictError(f"Only failed jobs can be retried (job is {job.state})")
        if job.kind == JobKind.PDF_UPLOAD.value:
            if not self._store.exists(FileStore.key_for(job.source_ref)):
                raise ConflictError("The uploaded file is no longer stored; upload it again")
            return self._request(
                JobKind.PDF_UPLOAD, job.source_ref, job.display_name, user_id, job.target_paper_id
            )
        return self.request_arxiv_import(job.source_ref, user_id)

    def _request(
        self,
        kind: JobKind,
        source_ref: str,
        display_name: str | None,
        user_id: uuid.UUID | None = None,
        target_paper_id: uuid.UUID | None = None,
    ) -> tuple[IngestionJob, bool]:
        requester = [str(user_id)] if user_id is not None else []
        with self._sessions() as session:
            existing = self._active_job(session, source_ref)
            if existing is not None:
                self._add_requester(session, existing, user_id)
                return existing, False
            job = IngestionJob(
                kind=kind.value,
                state=JobState.QUEUED.value,
                source_ref=source_ref,
                display_name=display_name,
                attempts=0,
                requested_by=requester,
                target_paper_id=target_paper_id,
            )
            session.add(job)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = self._active_job(session, source_ref)
                if existing is None:
                    raise
                self._add_requester(session, existing, user_id)
                return existing, False
            return job, True

    @staticmethod
    def _add_requester(session: Session, job: IngestionJob, user_id: uuid.UUID | None) -> None:
        if user_id is not None and str(user_id) not in (job.requested_by or []):
            job.requested_by = [*(job.requested_by or []), str(user_id)]
            session.commit()
            session.refresh(job)

    @staticmethod
    def _active_job(session: Session, source_ref: str) -> IngestionJob | None:
        terminal = [state.value for state in TERMINAL_JOB_STATES]
        return session.scalars(
            select(IngestionJob).where(
                IngestionJob.source_ref == source_ref, IngestionJob.state.not_in(terminal)
            )
        ).first()

    # ---- execution ------------------------------------------------------------------------------

    def run_job(self, job_id: uuid.UUID) -> None:
        """Execute a job to completion. Never raises; failures are recorded on the job."""
        kind: str | None = None
        try:
            job = self._transition(job_id, JobState.FETCHING, start=True)
            kind = job.kind
            if kind == JobKind.PDF_UPLOAD.value:
                self._run_upload(job)
            else:
                self._run_arxiv(job)
        except AppError as exc:
            logger.info("ingestion_job_failed", extra={"job_id": str(job_id), "reason": exc.code})
            if kind == JobKind.PDF_UPLOAD.value and isinstance(exc, DocumentRejectedError):
                # Permanent rejection: retrying cannot help. Discard before reporting failure so
                # clients never observe a failed job whose file still exists.
                self._discard_upload(job_id)
            self._fail(job_id, exc.message)
        except Exception:
            logger.exception("ingestion_job_crashed", extra={"job_id": str(job_id)})
            self._fail(job_id, "Unexpected internal error during ingestion; see server logs.")

    def _transition(
        self, job_id: uuid.UUID, state: JobState, *, start: bool = False
    ) -> IngestionJob:
        with self._sessions() as session:
            job = session.get(IngestionJob, job_id)
            if job is None:
                raise RuntimeError(f"job {job_id} disappeared")
            job.state = state.value
            if start:
                job.attempts += 1
            session.commit()
            return job

    def _fail(self, job_id: uuid.UUID, message: str) -> None:
        with self._sessions() as session:
            job = session.get(IngestionJob, job_id)
            if job is None:
                return
            job.state = JobState.FAILED.value
            job.error = message[:_MAX_ERROR_CHARS]
            job.finished_at = _now()
            session.commit()

    def _discard_upload(self, job_id: uuid.UUID) -> None:
        with self._sessions() as session:
            job = session.get(IngestionJob, job_id)
        if job is not None:
            key = FileStore.key_for(job.source_ref)
            if not self._key_referenced(key):
                self._store.delete(key)

    def _prepare(self, job_id: uuid.UUID, data: bytes) -> _Prepared:
        sha256 = hashlib.sha256(data).hexdigest()
        tokenizer = self._tokenizer_provider()
        self._transition(job_id, JobState.EXTRACTING)
        extracted = extract_pdf(data, self._max_pdf_pages)
        self._transition(job_id, JobState.CHUNKING)
        specs = chunk_document(extracted, sha256, tokenizer, self._chunking)
        if not specs:
            raise DocumentRejectedError("No text chunks could be produced from this PDF")
        self._transition(job_id, JobState.EMBEDDING)
        vectors = self._embedder.embed([spec.text for spec in specs])
        return _Prepared(
            data, sha256, extracted, self._chunking.version(tokenizer.name), specs, vectors
        )

    def _run_arxiv(self, job: IngestionJob) -> None:
        meta = self._arxiv.fetch_metadata(ArxivId.parse(job.source_ref))
        chunker_version = self._chunking.version(self._tokenizer_provider().name)
        if self._finish_if_unchanged(job.id, meta, chunker_version):
            return
        pdf = self._arxiv.download_pdf(meta.arxiv_id, meta.version, self._max_pdf_bytes)
        prepared = self._prepare(job.id, pdf)

        def locate(session: Session) -> Paper:
            paper = session.scalars(
                select(Paper).where(Paper.arxiv_id == meta.arxiv_id)
            ).one_or_none()
            if paper is None:
                paper = Paper(source=PaperSource.ARXIV.value, arxiv_id=meta.arxiv_id)
                session.add(paper)
            _apply_metadata(paper, meta)
            return paper

        self._persist(job.id, prepared, locate)
        logger.info(
            "ingestion_job_ready",
            extra={"job_id": str(job.id), "arxiv_id": f"{meta.arxiv_id}v{meta.version}"},
        )

    def _run_upload(self, job: IngestionJob) -> None:
        key = FileStore.key_for(job.source_ref)
        if not self._store.exists(key):
            raise ConflictError("The uploaded file is no longer stored; upload it again")
        prepared = self._prepare(job.id, self._store.read(key))

        def locate(session: Session) -> Paper:
            if job.target_paper_id is not None:
                target = session.get(Paper, job.target_paper_id)
                if target is not None:
                    # Attaching full text to a metadata-only paper keeps its bibliographic data.
                    target.source = PaperSource.UPLOAD.value
                    return target
            paper = Paper(
                source=PaperSource.UPLOAD.value,
                title=job.display_name or "Untitled upload",
                authors=[],
                categories=[],
                keywords=[],
                external_ids={},
                provenance=["upload"],
            )
            session.add(paper)
            return paper

        self._persist(job.id, prepared, locate)
        logger.info("ingestion_job_ready", extra={"job_id": str(job.id), "source": "upload"})

    def _persist(
        self, job_id: uuid.UUID, prepared: _Prepared, locate: Callable[[Session], Paper]
    ) -> None:
        """Store the file and write paper, document, and chunks in one transaction."""
        key = self._store.save(prepared.sha256, prepared.data)
        old_key: str | None = None
        try:
            with self._sessions() as session:
                paper = locate(session)
                if paper.document is not None:
                    old_key = paper.document.storage_key
                    session.delete(paper.document)
                    session.flush()
                duplicate = session.scalars(
                    select(Document).where(Document.sha256 == prepared.sha256)
                ).first()
                if duplicate is not None:
                    raise DocumentRejectedError("This PDF is already stored for another paper")
                document = Document(
                    paper=paper,
                    sha256=prepared.sha256,
                    storage_key=key,
                    byte_size=len(prepared.data),
                    page_count=prepared.extracted.page_count,
                    extractor_version=EXTRACTOR_VERSION,
                    chunker_version=prepared.chunker_version,
                    embedding_model=self._embedder.model_name,
                )
                session.add(document)
                session.flush()
                session.add_all(
                    Chunk(
                        id=spec.id,
                        document_id=document.id,
                        ordinal=spec.ordinal,
                        page_start=spec.page_start,
                        page_end=spec.page_end,
                        char_start=spec.char_start,
                        char_end=spec.char_end,
                        token_count=spec.token_count,
                        text=spec.text,
                        embedding=vector,
                    )
                    for spec, vector in zip(prepared.specs, prepared.vectors, strict=True)
                )
                self._mark_ready(session, job_id, paper.id)
                session.commit()
        except BaseException:
            if not self._key_referenced(key):
                self._store.delete(key)
            raise
        if old_key is not None and old_key != key:
            self._store.delete(old_key)

    def _finish_if_unchanged(
        self, job_id: uuid.UUID, meta: ArxivMetadata, chunker_version: str
    ) -> bool:
        """Idempotency (AC-02.1): same version, chunker, and embedder ⇒ refresh metadata only."""
        with self._sessions() as session:
            paper = session.scalars(
                select(Paper).where(Paper.arxiv_id == meta.arxiv_id)
            ).one_or_none()
            if paper is None or paper.document is None:
                return False
            document = paper.document
            if (
                paper.arxiv_version != meta.version
                or document.chunker_version != chunker_version
                or document.embedding_model != self._embedder.model_name
                or document.extractor_version != EXTRACTOR_VERSION
            ):
                return False
            _apply_metadata(paper, meta)
            self._mark_ready(session, job_id, paper.id)
            session.commit()
            return True

    @staticmethod
    def _mark_ready(session: Session, job_id: uuid.UUID, paper_id: uuid.UUID) -> None:
        job = session.get(IngestionJob, job_id)
        if job is None:
            raise RuntimeError(f"job {job_id} disappeared")
        session.flush()
        for raw in job.requested_by or []:
            requester = uuid.UUID(raw)
            if session.get(LibraryItem, (requester, paper_id)) is None:
                session.add(LibraryItem(user_id=requester, paper_id=paper_id))
        job.paper_id = paper_id
        job.state = JobState.READY.value
        job.error = None
        job.finished_at = _now()

    def _key_referenced(self, key: str) -> bool:
        with self._sessions() as session:
            return (
                session.scalars(select(Document.id).where(Document.storage_key == key)).first()
                is not None
            )
