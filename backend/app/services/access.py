"""Authorisation: who may read or change what. Every service calls into this module.

Rules
-----
* A paper is readable by a user if it is in their library or shared into a workspace they belong to.
* A *personal* resource (``workspace_id`` NULL) is readable and writable only by its owner.
* A *shared* resource follows the workspace role: viewers read, editors write, admins and owners
  also manage. Deleting someone else's shared item needs admin.
* Resources the user cannot read answer 404 (not 403), so their existence is not revealed.
"""

import uuid
from typing import Any, Literal

from sqlalchemy import Select, select, union
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import NotFoundError
from app.db.models import Paper
from app.db.platform_models import (
    ROLE_RANK,
    LibraryItem,
    Project,
    WorkspaceMember,
    WorkspacePaper,
    WorkspaceRole,
)
from app.services.auth import PermissionDeniedError

Need = Literal["read", "write", "manage"]
_NEED_ROLE = {
    "read": WorkspaceRole.VIEWER,
    "write": WorkspaceRole.EDITOR,
    "manage": WorkspaceRole.ADMIN,
}


def accessible_paper_ids_query(user_id: uuid.UUID) -> Select[tuple[uuid.UUID]]:
    """SELECT of paper IDs the user may read (library union member workspaces)."""
    library = select(LibraryItem.paper_id.label("paper_id")).where(LibraryItem.user_id == user_id)
    shared = (
        select(WorkspacePaper.paper_id.label("paper_id"))
        .join(WorkspaceMember, WorkspaceMember.workspace_id == WorkspacePaper.workspace_id)
        .where(WorkspaceMember.user_id == user_id)
    )
    combined = union(library, shared).subquery()
    return select(combined.c.paper_id)


class AccessService:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sessions = session_factory

    # ---- papers ---------------------------------------------------------------------------------

    def paper_ids(self, user_id: uuid.UUID) -> list[uuid.UUID]:
        with self._sessions() as session:
            return [
                uuid.UUID(str(pid)) for pid in session.scalars(accessible_paper_ids_query(user_id))
            ]

    def can_read_paper(self, session: Session, user_id: uuid.UUID, paper_id: uuid.UUID) -> bool:
        query = accessible_paper_ids_query(user_id).subquery()
        return (
            session.scalar(select(query.c.paper_id).where(query.c.paper_id == paper_id)) is not None
        )

    def require_papers(self, user_id: uuid.UUID, paper_ids: list[uuid.UUID]) -> None:
        """404 naming the first paper the user cannot read (or that does not exist)."""
        if not paper_ids:
            return
        with self._sessions() as session:
            query = accessible_paper_ids_query(user_id).subquery()
            allowed = set(
                session.scalars(
                    select(query.c.paper_id).where(query.c.paper_id.in_(paper_ids))
                ).all()
            )
        for paper_id in paper_ids:
            if paper_id not in allowed:
                raise NotFoundError(f"paper {paper_id} not found")

    def add_to_library(self, session: Session, user_id: uuid.UUID, paper_id: uuid.UUID) -> bool:
        """Add a paper to a library (idempotent). Returns True if it was newly added."""
        if session.get(LibraryItem, (user_id, paper_id)) is not None:
            return False
        if session.get(Paper, paper_id) is None:
            raise NotFoundError(f"paper {paper_id} not found")
        session.add(LibraryItem(user_id=user_id, paper_id=paper_id))
        return True

    # ---- workspaces -----------------------------------------------------------------------------

    @staticmethod
    def role_in(session: Session, user_id: uuid.UUID, workspace_id: uuid.UUID) -> str | None:
        return session.scalar(
            select(WorkspaceMember.role).where(
                WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id
            )
        )

    def require_workspace(
        self,
        session: Session,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
        need: Need = "read",
    ) -> WorkspaceRole:
        role = self.role_in(session, user_id, workspace_id)
        if role is None:
            raise NotFoundError(f"workspace {workspace_id} not found")
        actual = WorkspaceRole(role)
        if ROLE_RANK[actual] < ROLE_RANK[_NEED_ROLE[need]]:
            raise PermissionDeniedError(
                f"Your role ({actual.value}) does not allow this; "
                f"{_NEED_ROLE[need].value} or higher is required"
            )
        return actual

    def member_workspace_ids(self, session: Session, user_id: uuid.UUID) -> list[uuid.UUID]:
        return list(
            session.scalars(
                select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user_id)
            ).all()
        )

    # ---- generic owned/shared resources ---------------------------------------------------------

    def require_resource(
        self,
        session: Session,
        user_id: uuid.UUID,
        owner_id: uuid.UUID,
        workspace_id: uuid.UUID | None,
        need: Need = "read",
        label: str = "resource",
        resource_id: object = None,
    ) -> None:
        """Personal: owner only. Shared: workspace role. Deleting others' shared items: manage."""
        if workspace_id is None:
            if owner_id != user_id:
                raise NotFoundError(f"{label} {resource_id or ''} not found".replace("  ", " "))
            return
        try:
            self.require_workspace(session, user_id, workspace_id, need)
        except NotFoundError as exc:
            raise NotFoundError(f"{label} {resource_id or ''} not found") from exc

    def require_project(
        self, session: Session, user_id: uuid.UUID, project_id: uuid.UUID, need: Need = "read"
    ) -> Project:
        project = session.get(Project, project_id)
        if project is None:
            raise NotFoundError(f"project {project_id} not found")
        self.require_resource(
            session, user_id, project.owner_id, project.workspace_id, need, "project", project_id
        )
        return project

    def scope_filter(
        self, session: Session, user_id: uuid.UUID, owner_column: Any, workspace_column: Any
    ) -> Any:
        """SQL condition: personal rows of the user OR rows in one of their workspaces."""
        from sqlalchemy import and_, or_

        workspaces = self.member_workspace_ids(session, user_id)
        personal = and_(owner_column == user_id, workspace_column.is_(None))
        if not workspaces:
            return personal
        return or_(personal, workspace_column.in_(workspaces))
