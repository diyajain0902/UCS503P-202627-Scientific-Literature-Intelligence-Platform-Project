"""Platform models added by the product expansion (identity, organisation, intelligence, writing,
collaboration). The schema is owned by Alembic migrations 0007+.

Isolation model: a row is either *personal* (``owner_id`` set, ``workspace_id`` NULL: only the
owner may read it) or *shared* (``workspace_id`` set: members may read it, and write it according to
their role).
Every service enforces this through ``app.services.access``.
"""

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base, _values


def _now_column() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


def _updated_column() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


def _user_fk(nullable: bool = False, ondelete: str = "CASCADE") -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("users.id", ondelete=ondelete), index=True, nullable=nullable)


def _workspace_fk() -> Mapped[uuid.UUID | None]:
    return mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)


def _project_fk() -> Mapped[uuid.UUID | None]:
    return mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)


def _paper_fk(nullable: bool = True, ondelete: str = "CASCADE") -> Mapped[uuid.UUID | None]:
    return mapped_column(ForeignKey("papers.id", ondelete=ondelete), index=True, nullable=nullable)


# ---- identity ----------------------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index("uq_users_email_lower", text("lower(email)"), unique=True),
        CheckConstraint("length(email) >= 3", name="ck_users_email"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(256))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    preferences: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    """Recommendation, notification and writing preferences (validated by the API)."""
    created_at: Mapped[datetime] = _now_column()
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthSession(Base):
    """An opaque bearer/cookie session. Only the SHA-256 of the token is stored."""

    __tablename__ = "auth_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = _user_fk()
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _now_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = _now_column()
    user_agent: Mapped[str | None] = mapped_column(String(300))
    ip: Mapped[str | None] = mapped_column(String(64))


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_created", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = _user_fk(nullable=True, ondelete="SET NULL")
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str | None] = mapped_column(String(64))
    target_id: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _now_column()


# ---- collaboration -----------------------------------------------------------------------------


class WorkspaceRole(enum.StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    EDITOR = "editor"
    VIEWER = "viewer"


ROLE_RANK = {
    WorkspaceRole.VIEWER: 0,
    WorkspaceRole.EDITOR: 1,
    WorkspaceRole.ADMIN: 2,
    WorkspaceRole.OWNER: 3,
}


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    topic: Mapped[str | None] = mapped_column(String(300))
    owner_id: Mapped[uuid.UUID] = _user_fk(ondelete="RESTRICT")
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _updated_column()


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"
    __table_args__ = (
        CheckConstraint(f"role IN ({_values(WorkspaceRole)})", name="ck_workspace_members_role"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(16))
    joined_at: Mapped[datetime] = _now_column()


class WorkspaceInvitation(Base):
    __tablename__ = "workspace_invitations"
    __table_args__ = (
        CheckConstraint(
            f"role IN ({_values(WorkspaceRole)}) AND role <> 'owner'",
            name="ck_workspace_invitations_role",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    invited_by: Mapped[uuid.UUID | None] = _user_fk(nullable=True, ondelete="SET NULL")
    created_at: Mapped[datetime] = _now_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspacePaper(Base):
    __tablename__ = "workspace_papers"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    paper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = _now_column()


class WorkspaceActivity(Base):
    __tablename__ = "workspace_activity"
    __table_args__ = (Index("ix_workspace_activity_ws_created", "workspace_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    verb: Mapped[str] = mapped_column(String(64))
    object_type: Mapped[str] = mapped_column(String(64))
    object_id: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now_column()


# ---- library and organisation ------------------------------------------------------------------


class ReadingStatus(enum.StrEnum):
    TO_READ = "to_read"
    READING = "reading"
    READ = "read"


class LibraryItem(Base):
    """A paper in a user's personal library: the unit of personal access to the shared store."""

    __tablename__ = "library_items"
    __table_args__ = (
        CheckConstraint(
            f"reading_status IN ({_values(ReadingStatus)})", name="ck_library_items_status"
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    paper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    reading_status: Mapped[str] = mapped_column(String(16), default=ReadingStatus.TO_READ.value)
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list)
    starred: Mapped[bool] = mapped_column(Boolean, default=False)
    added_at: Mapped[datetime] = _now_column()
    last_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectStatus(enum.StrEnum):
    PLANNING = "planning"
    ACTIVE = "active"
    WRITING = "writing"
    COMPLETED = "completed"
    ON_HOLD = "on_hold"


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint(f"status IN ({_values(ProjectStatus)})", name="ck_projects_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = _user_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    topic: Mapped[str | None] = mapped_column(String(300))
    objectives: Mapped[list[str]] = mapped_column(JSONB, default=list)
    research_questions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(16), default=ProjectStatus.ACTIVE.value)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _updated_column()


class ProjectPaper(Base):
    __tablename__ = "project_papers"
    __table_args__ = (
        CheckConstraint(
            f"reading_status IN ({_values(ReadingStatus)})", name="ck_project_papers_status"
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    paper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    reading_status: Mapped[str] = mapped_column(String(16), default=ReadingStatus.TO_READ.value)
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = _now_column()


class Collection(Base):
    """A (possibly nested) folder of papers, personal, in a project, or in a workspace."""

    __tablename__ = "collections"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = _user_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("collections.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now_column()


class CollectionPaper(Base):
    __tablename__ = "collection_papers"

    collection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True
    )
    paper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    added_at: Mapped[datetime] = _now_column()


class AnnotationKind(enum.StrEnum):
    HIGHLIGHT = "highlight"
    NOTE = "note"
    BOOKMARK = "bookmark"
    COMMENT = "comment"


class Annotation(Base):
    """Highlights, notes, bookmarks and comments on a paper page. ``rects`` are page-relative
    fractions (0..1) of the unrotated page box, so they survive zoom changes. Replies set
    ``parent_id``."""

    __tablename__ = "annotations"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_values(AnnotationKind)})", name="ck_annotations_kind"),
        CheckConstraint("page >= 1", name="ck_annotations_page"),
        Index("ix_annotations_paper_page", "paper_id", "page"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = _user_fk()
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("annotations.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    page: Mapped[int] = mapped_column(Integer)
    color: Mapped[str | None] = mapped_column(String(16))
    selected_text: Mapped[str | None] = mapped_column(Text)
    rects: Mapped[list[dict[str, float]]] = mapped_column(JSONB, default=list)
    body: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list)
    mentions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _updated_column()


class NoteKind(enum.StrEnum):
    NOTE = "note"
    FINDING = "finding"
    REVIEW = "review"


class ResearchNote(Base):
    """A note; ``version`` implements optimistic concurrency (an update must name the version it
    edits, otherwise 409)."""

    __tablename__ = "research_notes"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_values(NoteKind)})", name="ck_research_notes_kind"),
        CheckConstraint("version >= 1", name="ck_research_notes_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    author_id: Mapped[uuid.UUID] = _user_fk()
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    paper_id: Mapped[uuid.UUID | None] = _paper_fk(ondelete="SET NULL")
    page: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16), default=NoteKind.NOTE.value)
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _updated_column()


class TaskKind(enum.StrEnum):
    TASK = "task"
    MILESTONE = "milestone"
    EXPERIMENT = "experiment"
    GOAL = "goal"


class TaskStatus(enum.StrEnum):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    DONE = "done"


class TaskPriority(enum.StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    URGENT = "urgent"


class ResearchTask(Base):
    __tablename__ = "research_tasks"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_values(TaskKind)})", name="ck_research_tasks_kind"),
        CheckConstraint(f"status IN ({_values(TaskStatus)})", name="ck_research_tasks_status"),
        CheckConstraint(
            f"priority IN ({_values(TaskPriority)})", name="ck_research_tasks_priority"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_by: Mapped[uuid.UUID] = _user_fk()
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    paper_id: Mapped[uuid.UUID | None] = _paper_fk(ondelete="SET NULL")
    kind: Mapped[str] = mapped_column(String(16), default=TaskKind.TASK.value)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(16), default=TaskPriority.MEDIUM.value)
    status: Mapped[str] = mapped_column(String(16), default=TaskStatus.TODO.value)
    due_date: Mapped[date | None] = mapped_column(Date)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _updated_column()


# ---- references --------------------------------------------------------------------------------


class BibReference(Base):
    """A bibliographic reference (CSL-like). May point at a library paper; may also be imported
    from BibTeX/RIS without full text. Missing fields stay NULL: nothing is invented."""

    __tablename__ = "bib_references"
    __table_args__ = (Index("ix_bib_references_doi", text("lower(doi)")),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = _user_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    paper_id: Mapped[uuid.UUID | None] = _paper_fk(ondelete="SET NULL")
    citekey: Mapped[str] = mapped_column(String(120))
    entry_type: Mapped[str] = mapped_column(String(32), default="article")
    title: Mapped[str] = mapped_column(Text)
    authors: Mapped[list[dict[str, str]]] = mapped_column(JSONB, default=list)
    """[{"family": "...", "given": "..."}] or [{"literal": "Org name"}]."""
    year: Mapped[int | None] = mapped_column(Integer)
    journal: Mapped[str | None] = mapped_column(Text)
    booktitle: Mapped[str | None] = mapped_column(Text)
    volume: Mapped[str | None] = mapped_column(String(32))
    issue: Mapped[str | None] = mapped_column(String(32))
    pages: Mapped[str | None] = mapped_column(String(32))
    publisher: Mapped[str | None] = mapped_column(Text)
    doi: Mapped[str | None] = mapped_column(String(255))
    url: Mapped[str | None] = mapped_column(Text)
    arxiv_id: Mapped[str | None] = mapped_column(String(32))
    abstract: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list)
    extra: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _updated_column()


# ---- discovery ---------------------------------------------------------------------------------


class SavedSearch(Base):
    __tablename__ = "saved_searches"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = _user_fk()
    name: Mapped[str] = mapped_column(String(200))
    query: Mapped[str] = mapped_column(Text)
    filters: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = _now_column()


class SearchHistory(Base):
    __tablename__ = "search_history"
    __table_args__ = (Index("ix_search_history_user_created", "user_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    query: Mapped[str] = mapped_column(Text)
    filters: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    result_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _now_column()


class ResearchInterest(Base):
    __tablename__ = "research_interests"
    __table_args__ = (UniqueConstraint("user_id", "label", name="uq_research_interests_label"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = _user_fk()
    label: Mapped[str] = mapped_column(String(200))
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    created_at: Mapped[datetime] = _now_column()


class RecommendationFeedback(Base):
    __tablename__ = "recommendation_feedback"
    __table_args__ = (
        UniqueConstraint("user_id", "paper_key", name="uq_recommendation_feedback_key"),
        CheckConstraint(
            "action IN ('saved', 'dismissed', 'relevant', 'not_relevant')",
            name="ck_recommendation_feedback_action",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = _user_fk()
    paper_key: Mapped[str] = mapped_column(String(300))
    """Stable identity of a discovered paper (``doi:...``, ``arxiv:...``, ``openalex:...``)."""
    action: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(Text)
    paper: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = _now_column()


# ---- background jobs and LLM usage -------------------------------------------------------------


class BackgroundJobStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class BackgroundJob(Base):
    __tablename__ = "background_jobs"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_values(BackgroundJobStatus)})", name="ck_background_jobs_status"
        ),
        CheckConstraint("progress >= 0 AND progress <= 1", name="ck_background_jobs_progress"),
        Index("ix_background_jobs_user_created", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(16), default=BackgroundJobStatus.QUEUED.value)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str | None] = mapped_column(Text)
    params: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    result_ref: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    """Where the output lives, e.g. {"type": "gap_report", "id": "..."}."""
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _now_column()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LLMCall(Base):
    """One generation call: task, model, latency, tokens (for monitoring; no prompt text)."""

    __tablename__ = "llm_calls"
    __table_args__ = (Index("ix_llm_calls_created", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task: Mapped[str] = mapped_column(String(48))
    model: Mapped[str] = mapped_column(String(128))
    ok: Mapped[bool] = mapped_column(Boolean)
    error_code: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[float] = mapped_column(Float)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _now_column()


# ---- intelligence ------------------------------------------------------------------------------


class LitMatrix(Base):
    __tablename__ = "lit_matrices"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = _user_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _updated_column()


class LitMatrixColumn(Base):
    __tablename__ = "lit_matrix_columns"
    __table_args__ = (
        UniqueConstraint("matrix_id", "key", name="uq_lit_matrix_columns_key"),
        CheckConstraint("kind IN ('builtin', 'custom')", name="ck_lit_matrix_columns_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    matrix_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("lit_matrices.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(16))
    instruction: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer)


class LitMatrixRow(Base):
    __tablename__ = "lit_matrix_rows"
    __table_args__ = (UniqueConstraint("matrix_id", "paper_id", name="uq_lit_matrix_rows_paper"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    matrix_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("lit_matrices.id", ondelete="CASCADE"), index=True
    )
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    added_at: Mapped[datetime] = _now_column()


class CellStatus(enum.StrEnum):
    PENDING = "pending"
    FOUND = "found"
    NOT_REPORTED = "not_reported"
    MANUAL = "manual"
    ERROR = "error"


class LitMatrixCell(Base):
    """``citations``: [{label, chunk_id, page_start, page_end, text}] snapshot of the passages the
    value was extracted from."""

    __tablename__ = "lit_matrix_cells"
    __table_args__ = (
        UniqueConstraint("row_id", "column_id", name="uq_lit_matrix_cells_row_column"),
        CheckConstraint(f"status IN ({_values(CellStatus)})", name="ck_lit_matrix_cells_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    row_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("lit_matrix_rows.id", ondelete="CASCADE"), index=True
    )
    column_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("lit_matrix_columns.id", ondelete="CASCADE"), index=True
    )
    value: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default=CellStatus.PENDING.value)
    citations: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    source: Mapped[str] = mapped_column(String(16), default="ai")
    model: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = _updated_column()


class ResearchAnalysis(Base):
    """Results of multi-paper analyses: methodology comparison, evidence analysis, trends,
    manuscript quality checks. ``result`` holds the structured output with provenance."""

    __tablename__ = "research_analyses"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('methodology_comparison', 'evidence', 'trends', 'quality_check')",
            name="ck_research_analyses_kind",
        ),
        CheckConstraint(
            "status IN ('running', 'completed', 'insufficient_evidence', 'failed')",
            name="ck_research_analyses_status",
        ),
        Index("ix_research_analyses_owner_created", "owner_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    kind: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(300))
    question: Mapped[str | None] = mapped_column(Text)
    paper_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(32), default="running")
    reason: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _updated_column()


class GapType(enum.StrEnum):
    EXPLICIT = "explicit"
    """Acknowledged by the authors (limitations / future work)."""
    INFERRED = "inferred"
    """Derived by the system from patterns across papers."""
    OPPORTUNITY = "opportunity"
    """A potential direction (e.g. an untested method x dataset combination)."""


class GapReport(Base):
    __tablename__ = "gap_reports"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'completed', 'insufficient_evidence', 'failed')",
            name="ck_gap_reports_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = _user_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    title: Mapped[str] = mapped_column(String(300))
    topic: Mapped[str] = mapped_column(Text)
    paper_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(32), default="running")
    reason: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    """Per-paper extracted fields, recurring limitation clusters, method x dataset coverage."""
    created_at: Mapped[datetime] = _now_column()


class ResearchGap(Base):
    __tablename__ = "research_gaps"
    __table_args__ = (
        CheckConstraint(f"gap_type IN ({_values(GapType)})", name="ck_research_gaps_type"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_research_gaps_confidence"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("gap_reports.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    gap_type: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    why_it_matters: Mapped[str | None] = mapped_column(Text)
    research_questions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    methodological_directions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    related_work: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    confidence: Mapped[float] = mapped_column(Float)
    evidence_coverage: Mapped[float] = mapped_column(Float)
    """Share of analysed papers that contribute evidence to this gap."""
    novelty_note: Mapped[str] = mapped_column(Text)
    user_status: Mapped[str | None] = mapped_column(String(16))
    """Optional reviewer decision: accepted / rejected."""


class GapEvidence(Base):
    __tablename__ = "gap_evidence"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    gap_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_gaps.id", ondelete="CASCADE"), index=True
    )
    paper_id: Mapped[uuid.UUID | None] = _paper_fk(ondelete="SET NULL")
    paper_title: Mapped[str] = mapped_column(Text)
    chunk_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("chunks.id", ondelete="SET NULL"))
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    passage: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(32))


class WritingDocument(Base):
    """Proposals, literature reviews and manuscripts. ``sections``: [{id, heading, content,
    citations: [{key, paper_id, chunk_id, page_start, page_end}], generated, kind}]."""

    __tablename__ = "writing_documents"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('proposal', 'literature_review', 'manuscript')",
            name="ck_writing_documents_kind",
        ),
        CheckConstraint("version >= 1", name="ck_writing_documents_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = _user_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    kind: Mapped[str] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(Text)
    abstract: Mapped[str | None] = mapped_column(Text)
    keywords: Mapped[list[str]] = mapped_column(JSONB, default=list)
    authors: Mapped[list[str]] = mapped_column(JSONB, default=list)
    citation_style: Mapped[str] = mapped_column(String(16), default="apa")
    template: Mapped[str] = mapped_column(String(16), default="generic")
    paper_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    sections: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    meta: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    """Generation inputs and status (e.g. themes, outline, model)."""
    status: Mapped[str] = mapped_column(String(16), default="draft")
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _updated_column()


# ---- knowledge graph ---------------------------------------------------------------------------


class KGNode(Base):
    """``scope``: ``user:<id>`` or ``workspace:<id>``; a graph never mixes scopes."""

    __tablename__ = "kg_nodes"
    __table_args__ = (
        UniqueConstraint("scope", "node_type", "key", name="uq_kg_nodes_scope_type_key"),
        Index("ix_kg_nodes_scope_label", "scope", text("lower(label)")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    scope: Mapped[str] = mapped_column(String(64), index=True)
    node_type: Mapped[str] = mapped_column(String(24))
    key: Mapped[str] = mapped_column(String(400))
    label: Mapped[str] = mapped_column(Text)
    properties: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    paper_id: Mapped[uuid.UUID | None] = _paper_fk(ondelete="CASCADE")
    created_at: Mapped[datetime] = _now_column()


class KGEdge(Base):
    """``verified``: from bibliographic metadata (authorship, venue, citation lists) or a user.
    Otherwise AI-extracted or computed; ``provenance`` says how."""

    __tablename__ = "kg_edges"
    __table_args__ = (
        UniqueConstraint(
            "scope", "source_id", "target_id", "edge_type", name="uq_kg_edges_scope_pair_type"
        ),
        CheckConstraint(
            "origin IN ('metadata', 'extraction', 'computed', 'user')", name="ck_kg_edges_origin"
        ),
        Index("ix_kg_edges_source", "source_id"),
        Index("ix_kg_edges_target", "target_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    scope: Mapped[str] = mapped_column(String(64), index=True)
    source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_nodes.id", ondelete="CASCADE"))
    target_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_nodes.id", ondelete="CASCADE"))
    edge_type: Mapped[str] = mapped_column(String(24))
    verified: Mapped[bool] = mapped_column(Boolean)
    origin: Mapped[str] = mapped_column(String(16))
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    provenance: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = _now_column()


# ---- claim verification ------------------------------------------------------------------------


class ClaimVerdict(enum.StrEnum):
    SUPPORTED = "SUPPORTED"
    PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    NOT_ENOUGH_EVIDENCE = "NOT_ENOUGH_EVIDENCE"
    CITATION_NOT_FOUND = "CITATION_NOT_FOUND"
    CITATION_MISMATCH = "CITATION_MISMATCH"


class ClaimReport(Base):
    __tablename__ = "claim_reports"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'completed', 'failed')", name="ck_claim_reports_status"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = _user_fk()
    workspace_id: Mapped[uuid.UUID | None] = _workspace_fk()
    project_id: Mapped[uuid.UUID | None] = _project_fk()
    title: Mapped[str] = mapped_column(String(300))
    source_kind: Mapped[str] = mapped_column(String(16))
    """``upload`` (a manuscript file), ``text`` (pasted) or ``draft`` (a writing document)."""
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("writing_documents.id", ondelete="SET NULL")
    )
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="running")
    reason: Mapped[str | None] = mapped_column(Text)
    references: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    """Parsed reference list with resolution results (stage 3)."""
    created_at: Mapped[datetime] = _now_column()


class ClaimItem(Base):
    __tablename__ = "claim_items"
    __table_args__ = (
        CheckConstraint(f"verdict IN ({_values(ClaimVerdict)})", name="ck_claim_items_verdict"),
        CheckConstraint(
            f"human_verdict IS NULL OR human_verdict IN ({_values(ClaimVerdict)})",
            name="ck_claim_items_human_verdict",
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_claim_items_confidence"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("claim_reports.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    claim_text: Mapped[str] = mapped_column(Text)
    citation_text: Mapped[str | None] = mapped_column(Text)
    reference: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    paper_id: Mapped[uuid.UUID | None] = _paper_fk(ondelete="SET NULL")
    verdict: Mapped[str] = mapped_column(String(24))
    confidence: Mapped[float] = mapped_column(Float)
    explanation: Mapped[str] = mapped_column(Text)
    evidence: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    stages: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    """Per-stage diagnostics (retrieval scores, quote verification, model judgments)."""
    suggested_correction: Mapped[str | None] = mapped_column(Text)
    human_verdict: Mapped[str | None] = mapped_column(String(24))
    human_note: Mapped[str | None] = mapped_column(Text)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---- alerts ------------------------------------------------------------------------------------


class SubscriptionKind(enum.StrEnum):
    TOPIC = "topic"
    KEYWORD = "keyword"
    AUTHOR = "author"
    PAPER_CITATIONS = "paper_citations"


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", "value", name="uq_subscriptions_user_kind_value"),
        CheckConstraint(f"kind IN ({_values(SubscriptionKind)})", name="ck_subscriptions_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = _user_fk()
    kind: Mapped[str] = mapped_column(String(24))
    value: Mapped[str] = mapped_column(String(400))
    """Topic/keyword text, author name, or the DOI / OpenAlex ID of a followed paper."""
    label: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now_column()


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("user_id", "dedupe_key", name="uq_notifications_user_dedupe"),
        Index("ix_notifications_user_created", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    subscription_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    dedupe_key: Mapped[str] = mapped_column(String(400))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now_column()


# ---- extraction cache --------------------------------------------------------------------------


class FieldExtraction(Base):
    """Cached, cited extraction of one field from one document (shared by the literature matrix,
    methodology extraction and the gap engine). Derived only from the paper's own text, so any
    user who may read the paper may reuse it. Re-ingesting a paper replaces its document, which
    drops the cache rows."""

    __tablename__ = "field_extractions"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "field_key", "spec_hash", name="uq_field_extractions_doc_field_spec"
        ),
        CheckConstraint("status IN ('found', 'not_reported')", name="ck_field_extractions_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    field_key: Mapped[str] = mapped_column(String(64))
    spec_hash: Mapped[str] = mapped_column(String(64))
    value: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))
    citations: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    model: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = _now_column()
