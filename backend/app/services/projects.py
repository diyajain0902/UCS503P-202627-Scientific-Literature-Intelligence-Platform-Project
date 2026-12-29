"""ORGANISE: research projects, the personal library, collections, notes, tasks, annotations and
progress tracking. Papers are referenced, never copied: a paper can sit in any number of projects
and collections while its document and chunks exist once.
"""

import re
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ConflictError, InvalidInputError, NotFoundError
from app.db.models import Paper, Query
from app.db.platform_models import (
    Annotation,
    AnnotationKind,
    Collection,
    CollectionPaper,
    LibraryItem,
    LitMatrix,
    LitMatrixCell,
    LitMatrixRow,
    NoteKind,
    Project,
    ProjectPaper,
    ProjectStatus,
    ReadingStatus,
    ResearchNote,
    ResearchTask,
    TaskKind,
    TaskPriority,
    TaskStatus,
    User,
    WorkspaceMember,
    WorkspacePaper,
    WritingDocument,
)
from app.services.access import AccessService, Need, accessible_paper_ids_query
from app.services.auth import PermissionDeniedError
from app.services.workspaces import record_activity

_MENTION = re.compile(r"@([A-Za-z0-9._-]{2,64})")
HIGHLIGHT_COLOURS = {"yellow", "green", "blue", "pink", "purple", "orange"}


def _clean_list(values: Sequence[str] | None, limit: int = 20) -> list[str]:
    out: list[str] = []
    for raw in values or []:
        text = " ".join(str(raw).split())
        if text and text not in out:
            out.append(text[:500])
    return out[:limit]


class ProjectService:
    def __init__(self, session_factory: sessionmaker[Session], access: AccessService) -> None:
        self._sessions = session_factory
        self._access = access

    # ---- projects -------------------------------------------------------------------------------

    def require(self, user_id: uuid.UUID, project_id: uuid.UUID, need: Need = "read") -> Project:
        with self._sessions() as session:
            return self._access.require_project(session, user_id, project_id, need)

    def create(self, user_id: uuid.UUID, data: dict[str, Any]) -> Project:
        workspace_id = data.get("workspace_id")
        with self._sessions() as session:
            if workspace_id is not None:
                self._access.require_workspace(session, user_id, workspace_id, "write")
            project = Project(
                owner_id=user_id,
                workspace_id=workspace_id,
                name=data["name"].strip(),
                description=data.get("description"),
                topic=data.get("topic"),
                objectives=_clean_list(data.get("objectives")),
                research_questions=_clean_list(data.get("research_questions")),
                status=ProjectStatus(data.get("status") or "active").value,
            )
            session.add(project)
            session.flush()
            record_activity(
                session,
                workspace_id,
                user_id,
                "project_created",
                "project",
                project.id,
                f"created the project “{project.name}”",
            )
            session.commit()
            return project

    def list_projects(
        self,
        user_id: uuid.UUID,
        include_archived: bool = False,
        q: str | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> list[tuple[Project, int]]:
        counts = (
            select(ProjectPaper.project_id, func.count().label("n"))
            .group_by(ProjectPaper.project_id)
            .subquery()
        )
        with self._sessions() as session:
            scope = self._access.scope_filter(
                session, user_id, Project.owner_id, Project.workspace_id
            )
            statement = (
                select(Project, func.coalesce(counts.c.n, 0))
                .outerjoin(counts, counts.c.project_id == Project.id)
                .where(scope)
            )
            if workspace_id is not None:
                statement = statement.where(Project.workspace_id == workspace_id)
            if not include_archived:
                statement = statement.where(Project.archived_at.is_(None))
            if q:
                like = f"%{q.replace('%', '').replace('_', '')}%"
                statement = statement.where(
                    or_(
                        Project.name.ilike(like),
                        Project.topic.ilike(like),
                        Project.description.ilike(like),
                    )
                )
            rows = session.execute(statement.order_by(Project.updated_at.desc())).all()
        return [(p, int(n)) for p, n in rows]

    def update(self, user_id: uuid.UUID, project_id: uuid.UUID, data: dict[str, Any]) -> Project:
        with self._sessions() as session:
            project = self._access.require_project(session, user_id, project_id, "write")
            for key in ("name", "description", "topic"):
                if key in data and data[key] is not None:
                    setattr(project, key, data[key].strip() if key == "name" else data[key])
            if data.get("objectives") is not None:
                project.objectives = _clean_list(data["objectives"])
            if data.get("research_questions") is not None:
                project.research_questions = _clean_list(data["research_questions"])
            if data.get("status") is not None:
                project.status = ProjectStatus(data["status"]).value
            if "archived" in data and data["archived"] is not None:
                project.archived_at = datetime.now(UTC) if data["archived"] else None
            project.updated_at = datetime.now(UTC)
            session.commit()
            return project

    def delete(self, user_id: uuid.UUID, project_id: uuid.UUID) -> None:
        with self._sessions() as session:
            project = self._access.require_project(session, user_id, project_id, "read")
            if project.owner_id != user_id:
                self._access.require_project(session, user_id, project_id, "manage")
            record_activity(
                session,
                project.workspace_id,
                user_id,
                "project_deleted",
                "project",
                project.id,
                f"deleted the project “{project.name}”",
            )
            session.delete(project)
            session.commit()

    # ---- project papers -------------------------------------------------------------------------

    def add_papers(
        self, user_id: uuid.UUID, project_id: uuid.UUID, paper_ids: list[uuid.UUID]
    ) -> int:
        self._access.require_papers(user_id, paper_ids)
        added = 0
        with self._sessions() as session:
            project = self._access.require_project(session, user_id, project_id, "write")
            for paper_id in dict.fromkeys(paper_ids):
                if session.get(ProjectPaper, (project_id, paper_id)) is not None:
                    continue
                session.add(
                    ProjectPaper(project_id=project_id, paper_id=paper_id, added_by=user_id)
                )
                if (
                    project.workspace_id is not None
                    and session.get(WorkspacePaper, (project.workspace_id, paper_id)) is None
                ):
                    # A shared project's papers must be readable by the workspace members.
                    session.add(
                        WorkspacePaper(
                            workspace_id=project.workspace_id, paper_id=paper_id, added_by=user_id
                        )
                    )
                title = session.scalar(select(Paper.title).where(Paper.id == paper_id))
                record_activity(
                    session,
                    project.workspace_id,
                    user_id,
                    "paper_added",
                    "paper",
                    paper_id,
                    f"added “{title}” to {project.name}",
                )
                added += 1
            project.updated_at = datetime.now(UTC)
            session.commit()
        return added

    def remove_paper(self, user_id: uuid.UUID, project_id: uuid.UUID, paper_id: uuid.UUID) -> None:
        with self._sessions() as session:
            project = self._access.require_project(session, user_id, project_id, "write")
            link = session.get(ProjectPaper, (project_id, paper_id))
            if link is None:
                raise NotFoundError(f"paper {paper_id} is not in this project")
            title = session.scalar(select(Paper.title).where(Paper.id == paper_id))
            session.delete(link)
            record_activity(
                session,
                project.workspace_id,
                user_id,
                "paper_removed",
                "paper",
                paper_id,
                f"removed “{title}” from {project.name}",
            )
            session.commit()

    def set_reading_status(
        self, user_id: uuid.UUID, project_id: uuid.UUID, paper_id: uuid.UUID, status: str
    ) -> None:
        with self._sessions() as session:
            self._access.require_project(session, user_id, project_id, "write")
            link = session.get(ProjectPaper, (project_id, paper_id))
            if link is None:
                raise NotFoundError(f"paper {paper_id} is not in this project")
            link.reading_status = ReadingStatus(status).value
            session.commit()

    def paper_links(self, user_id: uuid.UUID, project_id: uuid.UUID) -> list[ProjectPaper]:
        with self._sessions() as session:
            self._access.require_project(session, user_id, project_id, "read")
            return list(
                session.scalars(
                    select(ProjectPaper)
                    .where(ProjectPaper.project_id == project_id)
                    .order_by(ProjectPaper.added_at.desc())
                )
            )

    def paper_ids(self, user_id: uuid.UUID, project_id: uuid.UUID) -> list[uuid.UUID]:
        return [link.paper_id for link in self.paper_links(user_id, project_id)]

    # ---- search within a project ----------------------------------------------------------------

    def search(
        self, user_id: uuid.UUID, project_id: uuid.UUID, q: str
    ) -> dict[str, list[dict[str, Any]]]:
        """Plain-text search across the project's papers, notes, tasks and annotations."""
        term = " ".join(q.split())
        if len(term) < 2:
            raise InvalidInputError("search for at least 2 characters")
        like = f"%{term.replace('%', '').replace('_', '')}%"
        with self._sessions() as session:
            self._access.require_project(session, user_id, project_id, "read")
            papers = session.scalars(
                select(Paper)
                .join(ProjectPaper, ProjectPaper.paper_id == Paper.id)
                .where(
                    ProjectPaper.project_id == project_id,
                    or_(Paper.title.ilike(like), Paper.abstract.ilike(like)),
                )
                .limit(25)
            ).all()
            notes = session.scalars(
                select(ResearchNote)
                .where(
                    ResearchNote.project_id == project_id,
                    or_(ResearchNote.title.ilike(like), ResearchNote.body.ilike(like)),
                )
                .limit(25)
            ).all()
            tasks = session.scalars(
                select(ResearchTask)
                .where(
                    ResearchTask.project_id == project_id,
                    or_(ResearchTask.title.ilike(like), ResearchTask.description.ilike(like)),
                )
                .limit(25)
            ).all()
            annotations = session.scalars(
                select(Annotation)
                .where(
                    Annotation.project_id == project_id,
                    or_(Annotation.selected_text.ilike(like), Annotation.body.ilike(like)),
                    or_(Annotation.workspace_id.is_not(None), Annotation.user_id == user_id),
                )
                .limit(25)
            ).all()
        return {
            "papers": [{"id": str(p.id), "title": p.title} for p in papers],
            "notes": [{"id": str(n.id), "title": n.title} for n in notes],
            "tasks": [{"id": str(t.id), "title": t.title, "status": t.status} for t in tasks],
            "annotations": [
                {
                    "id": str(a.id),
                    "paper_id": str(a.paper_id),
                    "page": a.page,
                    "text": (a.selected_text or a.body or "")[:200],
                }
                for a in annotations
            ],
        }

    # ---- progress -------------------------------------------------------------------------------

    def progress(self, user_id: uuid.UUID, project_id: uuid.UUID) -> dict[str, Any]:
        """Real counts from the project's papers, tasks, matrices and drafts."""
        with self._sessions() as session:
            project = self._access.require_project(session, user_id, project_id, "read")
            reading = dict(
                session.execute(
                    select(ProjectPaper.reading_status, func.count())
                    .where(ProjectPaper.project_id == project_id)
                    .group_by(ProjectPaper.reading_status)
                ).all()
            )
            tasks = session.scalars(
                select(ResearchTask).where(ResearchTask.project_id == project_id)
            ).all()
            matrix_cells = dict(
                session.execute(
                    select(LitMatrixCell.status, func.count())
                    .join(LitMatrixRow, LitMatrixRow.id == LitMatrixCell.row_id)
                    .join(LitMatrix, LitMatrix.id == LitMatrixRow.matrix_id)
                    .where(LitMatrix.project_id == project_id)
                    .group_by(LitMatrixCell.status)
                ).all()
            )
            reviews = session.scalars(
                select(WritingDocument).where(
                    WritingDocument.project_id == project_id,
                    WritingDocument.kind == "literature_review",
                )
            ).all()
        today = date.today()
        by_kind: dict[str, dict[str, int]] = {}
        overdue: list[dict[str, str]] = []
        upcoming: list[dict[str, str]] = []
        for task in tasks:
            bucket = by_kind.setdefault(task.kind, {s.value: 0 for s in TaskStatus})
            bucket[task.status] += 1
            if task.due_date and task.status != TaskStatus.DONE.value:
                entry = {
                    "id": str(task.id),
                    "title": task.title,
                    "kind": task.kind,
                    "due_date": task.due_date.isoformat(),
                    "status": task.status,
                }
                (overdue if task.due_date < today else upcoming).append(entry)
        total_papers = sum(int(v) for v in reading.values())
        filled = sum(
            int(v) for k, v in matrix_cells.items() if k in {"found", "not_reported", "manual"}
        )
        total_cells = sum(int(v) for v in matrix_cells.values())
        review_sections = [s for r in reviews for s in r.sections]
        written = [s for s in review_sections if str(s.get("content") or "").strip()]
        done_tasks = sum(1 for t in tasks if t.status == TaskStatus.DONE.value)
        return {
            "project_id": str(project.id),
            "papers": {
                "total": total_papers,
                **{s.value: int(reading.get(s.value, 0)) for s in ReadingStatus},
            },
            "tasks": {
                "total": len(tasks),
                "done": done_tasks,
                "by_kind": by_kind,
                "overdue": sorted(overdue, key=lambda e: e["due_date"]),
                "upcoming": sorted(upcoming, key=lambda e: e["due_date"])[:10],
            },
            "literature_matrix": {"cells": total_cells, "filled": filled},
            "literature_review": {
                "documents": len(reviews),
                "sections": len(review_sections),
                "written_sections": len(written),
            },
            "completion": {
                "reading": (int(reading.get("read", 0)) / total_papers) if total_papers else 0.0,
                "tasks": (done_tasks / len(tasks)) if tasks else 0.0,
                "matrix": (filled / total_cells) if total_cells else 0.0,
                "review": (len(written) / len(review_sections)) if review_sections else 0.0,
            },
        }

    # ---- library --------------------------------------------------------------------------------

    def library_item(self, user_id: uuid.UUID, paper_id: uuid.UUID) -> LibraryItem | None:
        with self._sessions() as session:
            return session.get(LibraryItem, (user_id, paper_id))

    def update_library_item(
        self, user_id: uuid.UUID, paper_id: uuid.UUID, data: dict[str, Any]
    ) -> LibraryItem:
        with self._sessions() as session:
            item = session.get(LibraryItem, (user_id, paper_id))
            if item is None:
                if not self._access.can_read_paper(session, user_id, paper_id):
                    raise NotFoundError(f"paper {paper_id} not found")
                item = LibraryItem(user_id=user_id, paper_id=paper_id)
                session.add(item)
            if data.get("reading_status") is not None:
                item.reading_status = ReadingStatus(data["reading_status"]).value
            if data.get("tags") is not None:
                item.tags = _clean_list(data["tags"], 30)
            if data.get("starred") is not None:
                item.starred = bool(data["starred"])
            if data.get("opened"):
                item.last_opened_at = datetime.now(UTC)
            session.commit()
            return item

    def add_to_library(self, user_id: uuid.UUID, paper_id: uuid.UUID) -> bool:
        with self._sessions() as session:
            if not self._access.can_read_paper(session, user_id, paper_id):
                raise NotFoundError(f"paper {paper_id} not found")
            added = self._access.add_to_library(session, user_id, paper_id)
            session.commit()
            return added

    def recent_papers(self, user_id: uuid.UUID, limit: int = 8) -> list[tuple[Paper, LibraryItem]]:
        with self._sessions() as session:
            return [
                (p, i)
                for p, i in session.execute(
                    select(Paper, LibraryItem)
                    .join(LibraryItem, LibraryItem.paper_id == Paper.id)
                    .where(LibraryItem.user_id == user_id, LibraryItem.last_opened_at.is_not(None))
                    .order_by(LibraryItem.last_opened_at.desc())
                    .limit(limit)
                ).all()
            ]

    def library_states(
        self, user_id: uuid.UUID, paper_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, LibraryItem]:
        if not paper_ids:
            return {}
        with self._sessions() as session:
            return {
                i.paper_id: i
                for i in session.scalars(
                    select(LibraryItem).where(
                        LibraryItem.user_id == user_id, LibraryItem.paper_id.in_(paper_ids)
                    )
                )
            }

    # ---- collections ----------------------------------------------------------------------------

    def _require_collection(
        self, session: Session, user_id: uuid.UUID, collection_id: uuid.UUID, need: Need
    ) -> Collection:
        collection = session.get(Collection, collection_id)
        if collection is None:
            raise NotFoundError(f"collection {collection_id} not found")
        self._access.require_resource(
            session,
            user_id,
            collection.owner_id,
            collection.workspace_id,
            need,
            "collection",
            collection_id,
        )
        return collection

    def create_collection(self, user_id: uuid.UUID, data: dict[str, Any]) -> Collection:
        with self._sessions() as session:
            workspace_id = data.get("workspace_id")
            project_id = data.get("project_id")
            parent_id = data.get("parent_id")
            if project_id is not None:
                project = self._access.require_project(session, user_id, project_id, "write")
                workspace_id = project.workspace_id
            elif workspace_id is not None:
                self._access.require_workspace(session, user_id, workspace_id, "write")
            if parent_id is not None:
                parent = self._require_collection(session, user_id, parent_id, "write")
                if parent.workspace_id != workspace_id:
                    raise InvalidInputError("a sub-collection must be in its parent's workspace")
                project_id = project_id or parent.project_id
            collection = Collection(
                owner_id=user_id,
                workspace_id=workspace_id,
                project_id=project_id,
                parent_id=parent_id,
                name=data["name"].strip(),
                description=data.get("description"),
            )
            session.add(collection)
            session.flush()
            record_activity(
                session,
                workspace_id,
                user_id,
                "collection_created",
                "collection",
                collection.id,
                f"created the collection “{collection.name}”",
            )
            session.commit()
            return collection

    def list_collections(
        self,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> list[tuple[Collection, int]]:
        counts = (
            select(CollectionPaper.collection_id, func.count().label("n"))
            .group_by(CollectionPaper.collection_id)
            .subquery()
        )
        with self._sessions() as session:
            scope = self._access.scope_filter(
                session, user_id, Collection.owner_id, Collection.workspace_id
            )
            statement = (
                select(Collection, func.coalesce(counts.c.n, 0))
                .outerjoin(counts, counts.c.collection_id == Collection.id)
                .where(scope)
            )
            if project_id is not None:
                statement = statement.where(Collection.project_id == project_id)
            if workspace_id is not None:
                statement = statement.where(Collection.workspace_id == workspace_id)
            rows = session.execute(statement.order_by(Collection.name)).all()
        return [(c, int(n)) for c, n in rows]

    def update_collection(
        self, user_id: uuid.UUID, collection_id: uuid.UUID, data: dict[str, Any]
    ) -> Collection:
        with self._sessions() as session:
            collection = self._require_collection(session, user_id, collection_id, "write")
            if data.get("name"):
                collection.name = data["name"].strip()
            if "description" in data:
                collection.description = data["description"]
            if "parent_id" in data:
                parent_id = data["parent_id"]
                if parent_id is not None:
                    # Refuse cycles: walk up from the new parent.
                    cursor: uuid.UUID | None = parent_id
                    while cursor is not None:
                        if cursor == collection_id:
                            raise InvalidInputError("a collection cannot be inside itself")
                        node = self._require_collection(session, user_id, cursor, "read")
                        cursor = node.parent_id
                collection.parent_id = parent_id
            session.commit()
            return collection

    def delete_collection(self, user_id: uuid.UUID, collection_id: uuid.UUID) -> None:
        with self._sessions() as session:
            collection = self._require_collection(session, user_id, collection_id, "write")
            if collection.owner_id != user_id:
                self._require_collection(session, user_id, collection_id, "manage")
            session.delete(collection)
            session.commit()

    def collection_papers(self, user_id: uuid.UUID, collection_id: uuid.UUID) -> list[uuid.UUID]:
        with self._sessions() as session:
            self._require_collection(session, user_id, collection_id, "read")
            return list(
                session.scalars(
                    select(CollectionPaper.paper_id)
                    .where(CollectionPaper.collection_id == collection_id)
                    .order_by(CollectionPaper.added_at.desc())
                )
            )

    def add_to_collection(
        self, user_id: uuid.UUID, collection_id: uuid.UUID, paper_ids: list[uuid.UUID]
    ) -> int:
        self._access.require_papers(user_id, paper_ids)
        added = 0
        with self._sessions() as session:
            collection = self._require_collection(session, user_id, collection_id, "write")
            for paper_id in dict.fromkeys(paper_ids):
                if session.get(CollectionPaper, (collection_id, paper_id)) is None:
                    session.add(CollectionPaper(collection_id=collection_id, paper_id=paper_id))
                    if (
                        collection.workspace_id is not None
                        and session.get(WorkspacePaper, (collection.workspace_id, paper_id)) is None
                    ):
                        session.add(
                            WorkspacePaper(
                                workspace_id=collection.workspace_id,
                                paper_id=paper_id,
                                added_by=user_id,
                            )
                        )
                    added += 1
            session.commit()
        return added

    def remove_from_collection(
        self, user_id: uuid.UUID, collection_id: uuid.UUID, paper_id: uuid.UUID
    ) -> None:
        with self._sessions() as session:
            self._require_collection(session, user_id, collection_id, "write")
            session.execute(
                delete(CollectionPaper).where(
                    CollectionPaper.collection_id == collection_id,
                    CollectionPaper.paper_id == paper_id,
                )
            )
            session.commit()

    # ---- notes (optimistic concurrency) ---------------------------------------------------------

    def _note_scope(
        self,
        session: Session,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None,
        workspace_id: uuid.UUID | None,
        need: Need,
    ) -> uuid.UUID | None:
        if project_id is not None:
            project = self._access.require_project(session, user_id, project_id, need)
            return project.workspace_id
        if workspace_id is not None:
            self._access.require_workspace(session, user_id, workspace_id, need)
        return workspace_id

    def create_note(self, user_id: uuid.UUID, data: dict[str, Any]) -> ResearchNote:
        with self._sessions() as session:
            workspace_id = self._note_scope(
                session, user_id, data.get("project_id"), data.get("workspace_id"), "write"
            )
            if data.get("paper_id") is not None and not self._access.can_read_paper(
                session, user_id, data["paper_id"]
            ):
                raise NotFoundError(f"paper {data['paper_id']} not found")
            note = ResearchNote(
                author_id=user_id,
                updated_by=user_id,
                project_id=data.get("project_id"),
                workspace_id=workspace_id,
                paper_id=data.get("paper_id"),
                page=data.get("page"),
                kind=NoteKind(data.get("kind") or "note").value,
                title=data["title"].strip(),
                body=data.get("body") or "",
                version=1,
            )
            session.add(note)
            session.flush()
            record_activity(
                session,
                workspace_id,
                user_id,
                "note_created",
                "note",
                note.id,
                f"created the note “{note.title}”",
            )
            session.commit()
            return note

    def list_notes(
        self,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
        paper_id: uuid.UUID | None = None,
        kind: str | None = None,
    ) -> list[ResearchNote]:
        with self._sessions() as session:
            scope = self._access.scope_filter(
                session, user_id, ResearchNote.author_id, ResearchNote.workspace_id
            )
            statement = select(ResearchNote).where(scope)
            if project_id is not None:
                self._access.require_project(session, user_id, project_id, "read")
                statement = statement.where(ResearchNote.project_id == project_id)
            if workspace_id is not None:
                statement = statement.where(ResearchNote.workspace_id == workspace_id)
            if paper_id is not None:
                statement = statement.where(ResearchNote.paper_id == paper_id)
            if kind:
                statement = statement.where(ResearchNote.kind == kind)
            return list(session.scalars(statement.order_by(ResearchNote.updated_at.desc())))

    def update_note(
        self, user_id: uuid.UUID, note_id: uuid.UUID, expected_version: int, data: dict[str, Any]
    ) -> ResearchNote:
        """Optimistic concurrency: a stale ``expected_version`` gets 409 with the current text,
        so a concurrent edit is never silently overwritten."""
        with self._sessions() as session:
            note = session.get(ResearchNote, note_id, with_for_update=True)
            if note is None:
                raise NotFoundError(f"note {note_id} not found")
            self._access.require_resource(
                session, user_id, note.author_id, note.workspace_id, "write", "note", note_id
            )
            if note.version != expected_version:
                raise ConflictError(
                    f"This note was changed by someone else (now version {note.version}); "
                    "reload it and re-apply your edit"
                )
            if data.get("title"):
                note.title = data["title"].strip()
            if data.get("body") is not None:
                note.body = data["body"]
            if data.get("kind") is not None:
                note.kind = NoteKind(data["kind"]).value
            note.version += 1
            note.updated_by = user_id
            note.updated_at = datetime.now(UTC)
            record_activity(
                session,
                note.workspace_id,
                user_id,
                "note_updated",
                "note",
                note.id,
                f"updated the note “{note.title}”",
            )
            session.commit()
            return note

    def delete_note(self, user_id: uuid.UUID, note_id: uuid.UUID) -> None:
        with self._sessions() as session:
            note = session.get(ResearchNote, note_id)
            if note is None:
                raise NotFoundError(f"note {note_id} not found")
            need: Need = "write" if note.author_id == user_id else "manage"
            self._access.require_resource(
                session, user_id, note.author_id, note.workspace_id, need, "note", note_id
            )
            session.delete(note)
            session.commit()

    # ---- tasks ----------------------------------------------------------------------------------

    def _check_assignee(
        self,
        session: Session,
        workspace_id: uuid.UUID | None,
        user_id: uuid.UUID,
        assignee_id: uuid.UUID | None,
    ) -> None:
        if assignee_id is None:
            return
        if workspace_id is None:
            if assignee_id != user_id:
                raise InvalidInputError("personal tasks can only be assigned to yourself")
            return
        if session.get(WorkspaceMember, (workspace_id, assignee_id)) is None:
            raise InvalidInputError("the assignee is not a member of this workspace")

    def create_task(self, user_id: uuid.UUID, data: dict[str, Any]) -> ResearchTask:
        with self._sessions() as session:
            workspace_id = self._note_scope(
                session, user_id, data.get("project_id"), data.get("workspace_id"), "write"
            )
            self._check_assignee(session, workspace_id, user_id, data.get("assignee_id"))
            task = ResearchTask(
                created_by=user_id,
                project_id=data.get("project_id"),
                workspace_id=workspace_id,
                assignee_id=data.get("assignee_id"),
                paper_id=data.get("paper_id"),
                kind=TaskKind(data.get("kind") or "task").value,
                title=data["title"].strip(),
                description=data.get("description"),
                priority=TaskPriority(data.get("priority") or "medium").value,
                status=TaskStatus(data.get("status") or "todo").value,
                due_date=data.get("due_date"),
            )
            session.add(task)
            session.flush()
            summary = f"created the {task.kind} “{task.title}”"
            if task.assignee_id:
                name = session.scalar(select(User.display_name).where(User.id == task.assignee_id))
                summary += f" and assigned it to {name}"
            record_activity(
                session,
                workspace_id,
                user_id,
                "task_assigned" if task.assignee_id else "task_created",
                "task",
                task.id,
                summary,
            )
            session.commit()
            return task

    def list_tasks(
        self,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
        status: str | None = None,
        assignee_id: uuid.UUID | None = None,
        kind: str | None = None,
        priority: str | None = None,
    ) -> list[ResearchTask]:
        with self._sessions() as session:
            scope = self._access.scope_filter(
                session, user_id, ResearchTask.created_by, ResearchTask.workspace_id
            )
            statement = select(ResearchTask).where(scope)
            for column, value in (
                (ResearchTask.project_id, project_id),
                (ResearchTask.workspace_id, workspace_id),
                (ResearchTask.status, status),
                (ResearchTask.assignee_id, assignee_id),
                (ResearchTask.kind, kind),
                (ResearchTask.priority, priority),
            ):
                if value is not None:
                    statement = statement.where(column == value)
            return list(
                session.scalars(
                    statement.order_by(
                        ResearchTask.status == TaskStatus.DONE.value,
                        ResearchTask.due_date.asc().nulls_last(),
                        ResearchTask.created_at.desc(),
                    )
                )
            )

    def update_task(
        self, user_id: uuid.UUID, task_id: uuid.UUID, data: dict[str, Any]
    ) -> ResearchTask:
        with self._sessions() as session:
            task = session.get(ResearchTask, task_id)
            if task is None:
                raise NotFoundError(f"task {task_id} not found")
            # Viewers may update tasks assigned to them (status only); editors anything.
            try:
                self._access.require_resource(
                    session, user_id, task.created_by, task.workspace_id, "write", "task", task_id
                )
            except PermissionDeniedError:
                if task.assignee_id != user_id or set(data) - {"status"}:
                    raise
            if "assignee_id" in data:
                self._check_assignee(session, task.workspace_id, user_id, data["assignee_id"])
                task.assignee_id = data["assignee_id"]
            for key in ("title", "description", "due_date", "paper_id"):
                if key in data:
                    setattr(task, key, data[key])
            if data.get("priority"):
                task.priority = TaskPriority(data["priority"]).value
            if data.get("kind"):
                task.kind = TaskKind(data["kind"]).value
            if data.get("status"):
                previous = task.status
                task.status = TaskStatus(data["status"]).value
                if task.status == TaskStatus.DONE.value and previous != task.status:
                    task.completed_at = datetime.now(UTC)
                    record_activity(
                        session,
                        task.workspace_id,
                        user_id,
                        "task_completed",
                        "task",
                        task.id,
                        f"completed “{task.title}”",
                    )
                elif task.status != TaskStatus.DONE.value:
                    task.completed_at = None
            session.commit()
            return task

    def delete_task(self, user_id: uuid.UUID, task_id: uuid.UUID) -> None:
        with self._sessions() as session:
            task = session.get(ResearchTask, task_id)
            if task is None:
                raise NotFoundError(f"task {task_id} not found")
            need: Need = "write" if task.created_by == user_id else "manage"
            self._access.require_resource(
                session, user_id, task.created_by, task.workspace_id, need, "task", task_id
            )
            session.delete(task)
            session.commit()

    # ---- annotations ----------------------------------------------------------------------------

    def create_annotation(self, user_id: uuid.UUID, data: dict[str, Any]) -> Annotation:
        paper_id = data["paper_id"]
        kind = AnnotationKind(data["kind"])
        with self._sessions() as session:
            if not self._access.can_read_paper(session, user_id, paper_id):
                raise NotFoundError(f"paper {paper_id} not found")
            workspace_id = data.get("workspace_id")
            project_id = data.get("project_id")
            parent_id = data.get("parent_id")
            if parent_id is not None:
                parent = session.get(Annotation, parent_id)
                if parent is None or parent.paper_id != paper_id:
                    raise NotFoundError("annotation to reply to not found")
                self._require_annotation_read(session, user_id, parent)
                workspace_id, project_id = parent.workspace_id, parent.project_id
                kind = AnnotationKind.COMMENT
            elif project_id is not None:
                project = self._access.require_project(session, user_id, project_id, "write")
                workspace_id = project.workspace_id
            elif workspace_id is not None:
                self._access.require_workspace(session, user_id, workspace_id, "write")
            if (
                workspace_id is not None
                and session.get(WorkspacePaper, (workspace_id, paper_id)) is None
            ):
                raise InvalidInputError(
                    "share the paper with the workspace before annotating it there"
                )
            if workspace_id is not None:
                # Replies in a shared thread need at least editor (viewers only read).
                self._access.require_workspace(session, user_id, workspace_id, "write")
            color = data.get("color")
            if color is not None and color not in HIGHLIGHT_COLOURS:
                raise InvalidInputError(f"colour must be one of {sorted(HIGHLIGHT_COLOURS)}")
            body = data.get("body")
            mentions = self._mentions(session, workspace_id, body)
            annotation = Annotation(
                user_id=user_id,
                paper_id=paper_id,
                project_id=project_id,
                workspace_id=workspace_id,
                parent_id=parent_id,
                kind=kind.value,
                page=int(data["page"]),
                color=color,
                selected_text=data.get("selected_text"),
                rects=data.get("rects") or [],
                body=body,
                tags=_clean_list(data.get("tags"), 20),
                mentions=mentions,
            )
            session.add(annotation)
            session.flush()
            title = session.scalar(select(Paper.title).where(Paper.id == paper_id))
            record_activity(
                session,
                workspace_id,
                user_id,
                "comment_added" if parent_id else "annotation_created",
                "annotation",
                annotation.id,
                f"{'replied on' if parent_id else 'annotated'} “{title}” p. {annotation.page}",
            )
            session.commit()
            return annotation

    @staticmethod
    def _mentions(session: Session, workspace_id: uuid.UUID | None, body: str | None) -> list[str]:
        """Resolve @handles (display name without spaces, or email local part) to member IDs."""
        if not body or workspace_id is None:
            return []
        handles = {h.lower() for h in _MENTION.findall(body)}
        if not handles:
            return []
        members = session.execute(
            select(User.id, User.display_name, User.email)
            .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .where(WorkspaceMember.workspace_id == workspace_id)
        ).all()
        found = []
        for uid, name, email in members:
            keys = {name.replace(" ", "").lower(), email.split("@")[0].lower()}
            if keys & handles:
                found.append(str(uid))
        return found

    def _require_annotation_read(self, session: Session, user_id: uuid.UUID, a: Annotation) -> None:
        self._access.require_resource(
            session, user_id, a.user_id, a.workspace_id, "read", "annotation", a.id
        )

    def list_annotations(
        self,
        user_id: uuid.UUID,
        paper_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
        kind: str | None = None,
        tag: str | None = None,
        include_resolved: bool = True,
        limit: int = 500,
    ) -> list[tuple[Annotation, str, str]]:
        with self._sessions() as session:
            scope = self._access.scope_filter(
                session, user_id, Annotation.user_id, Annotation.workspace_id
            )
            statement = (
                select(Annotation, User.display_name, Paper.title)
                .join(User, User.id == Annotation.user_id)
                .join(Paper, Paper.id == Annotation.paper_id)
                .where(scope)
                .where(Annotation.paper_id.in_(accessible_paper_ids_query(user_id)))
            )
            if paper_id is not None:
                statement = statement.where(Annotation.paper_id == paper_id)
            if project_id is not None:
                statement = statement.where(Annotation.project_id == project_id)
            if workspace_id is not None:
                statement = statement.where(Annotation.workspace_id == workspace_id)
            if kind:
                statement = statement.where(Annotation.kind == kind)
            if tag:
                statement = statement.where(Annotation.tags.contains([tag]))
            if not include_resolved:
                statement = statement.where(Annotation.resolved.is_(False))
            rows = session.execute(
                statement.order_by(Annotation.page, Annotation.created_at).limit(limit)
            ).all()
        return [(a, name, title) for a, name, title in rows]

    def update_annotation(
        self, user_id: uuid.UUID, annotation_id: uuid.UUID, data: dict[str, Any]
    ) -> Annotation:
        with self._sessions() as session:
            annotation = session.get(Annotation, annotation_id)
            if annotation is None:
                raise NotFoundError(f"annotation {annotation_id} not found")
            self._require_annotation_read(session, user_id, annotation)
            only_resolve = set(data) <= {"resolved"}
            if annotation.user_id != user_id:
                # Others may only resolve/reopen threads, and need editor rights to do so.
                if not only_resolve or annotation.workspace_id is None:
                    raise PermissionDeniedError("Only the author can edit this annotation")
                self._access.require_workspace(session, user_id, annotation.workspace_id, "write")
            if "body" in data:
                annotation.body = data["body"]
                annotation.mentions = self._mentions(session, annotation.workspace_id, data["body"])
            if data.get("color") is not None:
                if data["color"] not in HIGHLIGHT_COLOURS:
                    raise InvalidInputError(f"colour must be one of {sorted(HIGHLIGHT_COLOURS)}")
                annotation.color = data["color"]
            if data.get("tags") is not None:
                annotation.tags = _clean_list(data["tags"], 20)
            if data.get("resolved") is not None:
                annotation.resolved = bool(data["resolved"])
            annotation.updated_at = datetime.now(UTC)
            session.commit()
            return annotation

    def delete_annotation(self, user_id: uuid.UUID, annotation_id: uuid.UUID) -> None:
        with self._sessions() as session:
            annotation = session.get(Annotation, annotation_id)
            if annotation is None:
                raise NotFoundError(f"annotation {annotation_id} not found")
            self._require_annotation_read(session, user_id, annotation)
            if annotation.user_id != user_id:
                if annotation.workspace_id is None:
                    raise NotFoundError(f"annotation {annotation_id} not found")
                self._access.require_workspace(session, user_id, annotation.workspace_id, "manage")
            session.delete(annotation)
            session.commit()

    # ---- dashboard helpers ----------------------------------------------------------------------

    def recent_questions(self, user_id: uuid.UUID, project_id: uuid.UUID) -> int:
        with self._sessions() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(Query)
                    .where(and_(Query.user_id == user_id, Query.project_id == project_id))
                )
                or 0
            )
