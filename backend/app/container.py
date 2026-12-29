"""Composition root: builds long-lived services from settings. Tests build their own."""

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.ratelimit import RateLimiter
from app.db.session import make_engine, make_session_factory
from app.generation.ollama import OllamaProvider
from app.generation.provider import GenerationProvider
from app.ingestion.arxiv import ArxivClient
from app.ingestion.chunking import ChunkingConfig
from app.ingestion.storage import FileStore
from app.retrieval.embedding import (
    ManagedEmbedder,
    SentenceTransformerEmbedder,
    required_input_tokens,
)
from app.retrieval.rerank import CrossEncoderReranker
from app.services.access import AccessService
from app.services.analysis import AnalysisService
from app.services.auth import AuthService
from app.services.background import BackgroundJobService
from app.services.corpus import CorpusService
from app.services.extraction import FieldExtractor
from app.services.ingestion import IngestionService
from app.services.jobs import JobRunner
from app.services.llm import LLMService
from app.services.projects import ProjectService
from app.services.qa import QALimits, QAService
from app.services.search import SearchService
from app.services.workspaces import WorkspaceService


@dataclass
class Container:
    settings: Settings
    session_factory: sessionmaker[Session]
    embedder: ManagedEmbedder
    ingestion: IngestionService
    search: SearchService
    corpus: CorpusService
    runner: JobRunner
    qa: QAService
    analysis: AnalysisService
    reranker: CrossEncoderReranker | None = None
    engine: Engine | None = None
    arxiv: ArxivClient | None = None
    ollama: OllamaProvider | None = None
    provider: GenerationProvider | None = None
    """The generation provider shared by every AI feature (Ollama in production)."""
    store: FileStore | None = None
    closed: bool = field(default=False)
    # Expansion services, built in __post_init__ from the fields above (tests may override).
    limiter: RateLimiter = field(default_factory=RateLimiter)
    auth: AuthService = field(init=False)
    access: AccessService = field(init=False)
    projects: ProjectService = field(init=False)
    workspaces: WorkspaceService = field(init=False)
    background: BackgroundJobService = field(init=False)
    llm: LLMService = field(init=False)
    extractor: FieldExtractor = field(init=False)
    extras: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        s = self.settings
        sessions = self.session_factory
        provider = self.provider or self.ollama
        if provider is None:
            raise ValueError("Container needs a generation provider")
        self.provider = provider
        self.auth = AuthService(sessions, timedelta(hours=s.session_ttl_hours), s.registration_open)
        self.access = AccessService(sessions)
        self.projects = ProjectService(sessions, self.access)
        self.workspaces = WorkspaceService(
            sessions, self.access, timedelta(hours=s.invitation_ttl_hours)
        )
        self.background = BackgroundJobService(sessions, s.background_workers)
        self.llm = LLMService(provider, sessions, s.llm_max_retries, s.llm_task_options)
        self.extractor = FieldExtractor(sessions, self.search, self.llm)
        from app.services.platform import build_platform_services

        build_platform_services(self)

    def close(self) -> None:
        if self.closed:
            return
        self.runner.shutdown(wait=False)
        self.background.shutdown()
        for closable in self.extras.values():
            close = getattr(closable, "close", None)
            if callable(close):
                close()
        if self.arxiv is not None:
            self.arxiv.close()
        if self.ollama is not None:
            self.ollama.close()
        if self.engine is not None:
            self.engine.dispose()
        self.closed = True


def build_container(settings: Settings) -> Container:
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    chunking = ChunkingConfig(settings.chunk_window_tokens, settings.chunk_overlap_tokens)
    store = FileStore(settings.storage_dir)
    embedder = SentenceTransformerEmbedder(
        model_name=settings.embedding_model,
        dimension=settings.embedding_dimension,
        device=settings.embedding_device,
        batch_size=settings.embedding_batch_size,
        min_input_tokens=required_input_tokens(settings.chunk_window_tokens),
    )
    arxiv = ArxivClient(
        api_url=str(settings.arxiv_api_url),
        pdf_base_url=str(settings.arxiv_pdf_base_url),
        allowed_hosts=settings.arxiv_allowed_hosts,
        timeout_seconds=settings.arxiv_timeout_seconds,
        min_interval_seconds=settings.arxiv_min_interval_seconds,
    )
    ingestion = IngestionService(
        session_factory=session_factory,
        arxiv=arxiv,
        embedder=embedder,
        tokenizer_provider=embedder.tokenizer,
        store=store,
        chunking=chunking,
        max_pdf_bytes=settings.max_pdf_bytes,
        max_pdf_pages=settings.max_pdf_pages,
    )
    reranker = (
        CrossEncoderReranker(model_name=settings.reranker_model)
        if settings.reranker_enabled
        else None
    )
    search = SearchService(
        session_factory=session_factory,
        embedder=embedder,
        max_top_k=settings.search_max_top_k,
        search_mode=settings.search_mode,
        rrf_k=settings.hybrid_rrf_k,
        candidate_multiplier=settings.hybrid_candidate_multiplier,
        reranker=reranker,
        dense_weight=settings.hybrid_dense_weight,
        sparse_weight=settings.hybrid_sparse_weight,
    )
    ollama = OllamaProvider(
        base_url=str(settings.ollama_base_url),
        model=settings.ollama_model,
        timeout_seconds=settings.ollama_timeout_seconds,
        num_ctx=settings.ollama_num_ctx,
        max_tokens=settings.ollama_max_tokens,
        temperature=settings.ollama_temperature,
        seed=settings.ollama_seed,
        keep_alive=settings.ollama_keep_alive,
    )
    return Container(
        settings=settings,
        session_factory=session_factory,
        embedder=embedder,
        ingestion=ingestion,
        search=search,
        corpus=CorpusService(session_factory, store),
        runner=JobRunner(settings.ingestion_workers, ingestion.run_job),
        qa=QAService(session_factory, search, ollama, qa_limits(settings)),
        analysis=AnalysisService(
            session_factory, search, ollama, max_context_chars=settings.qa_max_context_chars
        ),
        reranker=reranker,
        engine=engine,
        arxiv=arxiv,
        ollama=ollama,
        provider=ollama,
        store=store,
    )


def qa_limits(settings: Settings) -> QALimits:
    return QALimits(
        default_top_k=settings.qa_default_top_k,
        max_top_k=settings.qa_max_top_k,
        max_question_chars=settings.qa_max_question_chars,
        min_score=settings.qa_min_score,
        max_context_chars=settings.qa_max_context_chars,
    )
