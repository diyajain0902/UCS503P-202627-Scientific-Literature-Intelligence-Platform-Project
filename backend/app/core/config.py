"""Environment-based application settings."""

from functools import lru_cache
from pathlib import Path

from pydantic import AnyHttpUrl, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings read from ``SLIP_``-prefixed environment variables or a ``.env`` file."""

    model_config = SettingsConfigDict(env_prefix="SLIP_", env_file=".env", extra="ignore")

    environment: str = Field(default="development", pattern="^(development|test|production)$")
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    log_level: str = Field(default="INFO", pattern="^(DEBUG|INFO|WARNING|ERROR)$")

    database_url: str = "postgresql+psycopg://slip:slip@127.0.0.1:5432/slip"
    storage_dir: Path = Path("../data/storage")

    ollama_base_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:11434")
    ollama_model: str = Field(default="qwen2.5:3b", min_length=1)
    ollama_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    # Bounded generation (AC-09.2). num_ctx must hold the prompt, the evidence, and the answer.
    ollama_num_ctx: int = Field(default=4096, ge=1024, le=32768)
    ollama_max_tokens: int = Field(default=512, ge=32, le=4096)
    ollama_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    ollama_seed: int = 0
    ollama_keep_alive: str = Field(default="30m", pattern=r"^-?\d+[smh]?$")
    ollama_warm_up: bool = True

    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dimension: int = Field(default=384, gt=0)
    embedding_batch_size: int = Field(default=32, ge=1, le=256)
    embedding_device: str = "cpu"

    # ADR-0003: window counts the model's special tokens; overlap is in content tokens.
    chunk_window_tokens: int = Field(default=256, ge=16, le=512)
    chunk_overlap_tokens: int = Field(default=38, ge=0)

    arxiv_api_url: AnyHttpUrl = AnyHttpUrl("https://export.arxiv.org/api/query")
    arxiv_pdf_base_url: AnyHttpUrl = AnyHttpUrl("https://arxiv.org/pdf/")
    arxiv_allowed_hosts: list[str] = Field(
        default_factory=lambda: ["export.arxiv.org", "arxiv.org"]
    )
    arxiv_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    arxiv_min_interval_seconds: float = Field(default=3.0, ge=0)

    max_pdf_bytes: int = Field(default=50 * 1024 * 1024, gt=0)
    max_pdf_pages: int = Field(default=200, gt=0)
    ingestion_workers: int = Field(default=1, ge=1, le=4)

    search_max_top_k: int = Field(default=50, ge=1, le=200)
    search_default_top_k: int = Field(default=10, ge=1)
    search_max_query_chars: int = Field(default=1000, ge=10)

    # Hybrid Search & Reranking (FR-24, FR-25)
    search_mode: str = Field(default="hybrid_rerank", pattern="^(dense|bm25|hybrid|hybrid_rerank)$")
    hybrid_rrf_k: int = Field(default=60, ge=1)
    hybrid_dense_weight: float = Field(default=1.0, ge=0.0)
    hybrid_sparse_weight: float = Field(default=1.0, ge=0.0)
    hybrid_candidate_multiplier: int = Field(default=4, ge=1, le=10)
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    reranker_enabled: bool = True

    qa_default_top_k: int = Field(default=6, ge=1)
    qa_max_top_k: int = Field(default=10, ge=1, le=20)
    qa_max_question_chars: int = Field(default=1000, ge=10)
    # Passages scoring below this cosine similarity are not shown to the model. Provisional value
    # for MiniLM; to be calibrated against the M3 evaluation set.
    qa_min_score: float = Field(default=0.30, ge=-1.0, le=1.0)
    qa_max_context_chars: int = Field(default=12000, ge=1000)

    # ---- Identity and security (expansion) ------------------------------------------------------
    session_ttl_hours: int = Field(default=24 * 7, ge=1, le=24 * 90)
    cookie_secure: bool = False
    """Set true when served over HTTPS so the session cookie is never sent in clear text."""
    registration_open: bool = True
    """When false, only the very first account can self-register; others need an invitation."""
    auth_rate_limit_per_minute: int = Field(default=10, ge=1, le=1000)
    ai_rate_limit_per_minute: int = Field(default=30, ge=1, le=10000)
    max_json_body_bytes: int = Field(default=2 * 1024 * 1024, ge=1024)
    invitation_ttl_hours: int = Field(default=24 * 7, ge=1, le=24 * 60)

    # ---- Background work and models -------------------------------------------------------------
    background_workers: int = Field(default=2, ge=1, le=8)
    llm_max_retries: int = Field(default=1, ge=0, le=3)
    """Extra attempts when the model returns output that does not match the schema."""
    llm_task_options: dict[str, dict[str, float | int]] = Field(default_factory=dict)
    """Per-task generation overrides, e.g. {"literature_review": {"num_predict": 1024}}."""

    # ---- Academic discovery providers (only search text / public IDs are sent) ------------------
    discovery_timeout_seconds: float = Field(default=12.0, gt=0, le=60)
    discovery_providers: list[str] = Field(
        default_factory=lambda: [
            "openalex",
            "semantic_scholar",
            "crossref",
            "arxiv",
            "pubmed",
            "europepmc",
            "core",
        ]
    )
    contact_email: str | None = None
    """Optional: sent to OpenAlex/Crossref/NCBI as the polite-pool contact. Not set by default."""
    semantic_scholar_api_key: str | None = None
    core_api_key: str | None = None
    """CORE requires a (free) key; the provider is skipped when unset."""
    ncbi_api_key: str | None = None

    # ---- Alerts and email -----------------------------------------------------------------------
    alerts_enabled: bool = True
    alerts_interval_minutes: int = Field(default=360, ge=5, le=10080)
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    smtp_starttls: bool = True
    public_base_url: str = "http://localhost:8080"
    """Used to build links in invitations and emails."""

    @model_validator(mode="after")
    def _check_consistency(self) -> "Settings":
        content_tokens = self.chunk_window_tokens - 2
        if self.chunk_overlap_tokens >= content_tokens:
            raise ValueError("chunk_overlap_tokens must be smaller than the chunk content window")
        if self.search_default_top_k > self.search_max_top_k:
            raise ValueError("search_default_top_k must not exceed search_max_top_k")
        if self.qa_default_top_k > self.qa_max_top_k:
            raise ValueError("qa_default_top_k must not exceed qa_max_top_k")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
