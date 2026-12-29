"""Collaborative workspaces: membership, invitations, RBAC, shared papers and the activity feed.

Invitations are single-use random tokens (only the SHA-256 is stored) bound to an email address:
only a signed-in user with that email can accept. Owners cannot be removed or demoted except by
transferring ownership; the last owner cannot leave.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ConflictError, InvalidInputError, NotFoundError
from app.core.security import hash_token, new_token
from app.db.models import Paper
from app.db.platform_models import (
    ROLE_RANK,
    Project,
    ResearchTask,
    User,
    Workspace,
    WorkspaceActivity,
    WorkspaceInvitation,
    WorkspaceMember,
    WorkspacePaper,
    WorkspaceRole,
)
from app.services.access import AccessService
from app.services.auth import PermissionDeniedError, normalize_email


def record_activity(
    session: Session,
    workspace_id: uuid.UUID | None,
    actor_id: uuid.UUID | None,
    verb: str,
    object_type: str,
    object_id: object,
    summary: str,
) -> None:
    """Append to a workspace's activity feed (no-op for personal resources)."""
    if workspace_id is None:
        return
    session.add(
        WorkspaceActivity(
            workspace_id=workspace_id,
            actor_id=actor_id,
            verb=verb,
            object_type=object_type,
            object_id=str(object_id) if object_id is not None else None,
            summary=summary[:500],
        )
    )


@dataclass(frozen=True)
class MemberView:
    user_id: uuid.UUID
    email: str
    display_name: str
    role: str
    joined_at: datetime


class WorkspaceService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        access: AccessService,
        invitation_ttl: timedelta,
    ) -> None:
        self._sessions = session_factory
        self._access = access
        self._invitation_ttl = invitation_ttl

    # ---- workspaces -----------------------------------------------------------------------------

    def create(
        self, user_id: uuid.UUID, name: str, description: str | None, topic: str | None
    ) -> Workspace:
        with self._sessions() as session:
            workspace = Workspace(
                name=name.strip(), description=description, topic=topic, owner_id=user_id
            )
            session.add(workspace)
            session.flush()
            session.add(
                WorkspaceMember(
                    workspace_id=workspace.id, user_id=user_id, role=WorkspaceRole.OWNER.value
                )
            )
            record_activity(
                session,
                workspace.id,
                user_id,
                "created",
                "workspace",
                workspace.id,
                f"created the workspace “{workspace.name}”",
            )
            session.commit()
            return workspace

    def list_for(self, user_id: uuid.UUID) -> list[tuple[Workspace, str, int]]:
        member_count = (
            select(WorkspaceMember.workspace_id, func.count().label("n"))
            .group_by(WorkspaceMember.workspace_id)
            .subquery()
        )
        with self._sessions() as session:
            rows = session.execute(
                select(Workspace, WorkspaceMember.role, member_count.c.n)
                .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                .join(member_count, member_count.c.workspace_id == Workspace.id)
                .where(WorkspaceMember.user_id == user_id)
                .order_by(Workspace.updated_at.desc())
            ).all()
        return [(w, str(role), int(n)) for w, role, n in rows]

    def get(self, user_id: uuid.UUID, workspace_id: uuid.UUID) -> tuple[Workspace, str]:
        with self._sessions() as session:
            role = self._access.require_workspace(session, user_id, workspace_id, "read")
            workspace = session.get(Workspace, workspace_id)
            if workspace is None:
                raise RuntimeError("workspace is missing")
            return workspace, role.value

    def update(
        self, user_id: uuid.UUID, workspace_id: uuid.UUID, **changes: str | None
    ) -> Workspace:
        with self._sessions() as session:
            self._access.require_workspace(session, user_id, workspace_id, "manage")
            workspace = session.get(Workspace, workspace_id)
            if workspace is None:
                raise RuntimeError("workspace is missing")
            for key in ("name", "description", "topic"):
                if key in changes and changes[key] is not None:
                    setattr(workspace, key, changes[key])
            record_activity(
                session,
                workspace_id,
                user_id,
                "updated",
                "workspace",
                workspace_id,
                "updated the workspace settings",
            )
            session.commit()
            return workspace

    def delete(self, user_id: uuid.UUID, workspace_id: uuid.UUID) -> None:
        with self._sessions() as session:
            role = self._access.require_workspace(session, user_id, workspace_id, "read")
            if role != WorkspaceRole.OWNER:
                raise PermissionDeniedError("Only the owner can delete a workspace")
            workspace = session.get(Workspace, workspace_id)
            session.delete(workspace)
            session.commit()

    # ---- members --------------------------------------------------------------------------------

    def members(self, user_id: uuid.UUID, workspace_id: uuid.UUID) -> list[MemberView]:
        with self._sessions() as session:
            self._access.require_workspace(session, user_id, workspace_id, "read")
            rows = session.execute(
                select(WorkspaceMember, User)
                .join(User, User.id == WorkspaceMember.user_id)
                .where(WorkspaceMember.workspace_id == workspace_id)
                .order_by(WorkspaceMember.joined_at)
            ).all()
        return [MemberView(u.id, u.email, u.display_name, m.role, m.joined_at) for m, u in rows]

    def change_role(
        self, user_id: uuid.UUID, workspace_id: uuid.UUID, member_id: uuid.UUID, role: str
    ) -> None:
        new_role = WorkspaceRole(role)
        with self._sessions() as session:
            actor = self._access.require_workspace(session, user_id, workspace_id, "manage")
            member = session.get(WorkspaceMember, (workspace_id, member_id))
            if member is None:
                raise NotFoundError("member not found")
            current = WorkspaceRole(member.role)
            touches_owner = WorkspaceRole.OWNER in (new_role, current)
            if touches_owner and actor != WorkspaceRole.OWNER:
                raise PermissionDeniedError("Only the owner can transfer ownership")
            # Admins manage editors and viewers, not other admins.
            if actor == WorkspaceRole.ADMIN and ROLE_RANK[current] >= ROLE_RANK[actor]:
                raise PermissionDeniedError("Admins cannot change another admin's role")
            if actor == WorkspaceRole.ADMIN and ROLE_RANK[new_role] >= ROLE_RANK[actor]:
                raise PermissionDeniedError("Admins can grant at most the editor role")
            if new_role == WorkspaceRole.OWNER:
                # Ownership transfer: the previous owner becomes an admin.
                previous = session.get(WorkspaceMember, (workspace_id, user_id))
                if previous is None:
                    raise RuntimeError("previous is missing")
                previous.role = WorkspaceRole.ADMIN.value
                workspace = session.get(Workspace, workspace_id)
                if workspace is None:
                    raise RuntimeError("workspace is missing")
                workspace.owner_id = member_id
            elif current == WorkspaceRole.OWNER:
                raise ConflictError("Transfer ownership to another member first")
            member.role = new_role.value
            name = session.scalar(select(User.display_name).where(User.id == member_id))
            record_activity(
                session,
                workspace_id,
                user_id,
                "role_changed",
                "member",
                member_id,
                f"changed {name}'s role to {new_role.value}",
            )
            session.commit()

    def remove_member(
        self, user_id: uuid.UUID, workspace_id: uuid.UUID, member_id: uuid.UUID
    ) -> None:
        with self._sessions() as session:
            leaving_self = member_id == user_id
            actor = self._access.require_workspace(
                session, user_id, workspace_id, "read" if leaving_self else "manage"
            )
            member = session.get(WorkspaceMember, (workspace_id, member_id))
            if member is None:
                raise NotFoundError("member not found")
            if member.role == WorkspaceRole.OWNER.value:
                raise ConflictError("The owner cannot leave; transfer ownership or delete it")
            if (
                not leaving_self
                and actor == WorkspaceRole.ADMIN
                and member.role == WorkspaceRole.ADMIN.value
            ):
                raise PermissionDeniedError("Admins cannot remove other admins")
            name = session.scalar(select(User.display_name).where(User.id == member_id))
            session.delete(member)
            # Unassign their open tasks in this workspace so nothing points at a non-member.
            for task in session.scalars(
                select(ResearchTask).where(
                    ResearchTask.workspace_id == workspace_id,
                    ResearchTask.assignee_id == member_id,
                )
            ):
                task.assignee_id = None
            record_activity(
                session,
                workspace_id,
                user_id,
                "member_left" if leaving_self else "member_removed",
                "member",
                member_id,
                f"{name} left the workspace" if leaving_self else f"removed {name}",
            )
            session.commit()

    # ---- invitations ----------------------------------------------------------------------------

    def invite(
        self, user_id: uuid.UUID, workspace_id: uuid.UUID, email: str, role: str
    ) -> tuple[WorkspaceInvitation, str]:
        email = normalize_email(email)
        invited_role = WorkspaceRole(role)
        if invited_role == WorkspaceRole.OWNER:
            raise InvalidInputError("invite as admin, editor or viewer; transfer ownership later")
        with self._sessions() as session:
            actor = self._access.require_workspace(session, user_id, workspace_id, "manage")
            if actor == WorkspaceRole.ADMIN and invited_role == WorkspaceRole.ADMIN:
                raise PermissionDeniedError("Only the owner can invite admins")
            existing_user = session.scalars(
                select(User).where(func.lower(User.email) == email)
            ).first()
            if existing_user and session.get(WorkspaceMember, (workspace_id, existing_user.id)):
                raise ConflictError("This person is already a member")
            now = datetime.now(UTC)
            # Re-inviting revokes earlier pending invitations to the same address.
            for pending in session.scalars(
                select(WorkspaceInvitation).where(
                    WorkspaceInvitation.workspace_id == workspace_id,
                    func.lower(WorkspaceInvitation.email) == email,
                    WorkspaceInvitation.accepted_at.is_(None),
                    WorkspaceInvitation.revoked_at.is_(None),
                )
            ):
                pending.revoked_at = now
            token = new_token()
            invitation = WorkspaceInvitation(
                workspace_id=workspace_id,
                email=email,
                role=invited_role.value,
                token_hash=hash_token(token),
                invited_by=user_id,
                expires_at=now + self._invitation_ttl,
            )
            session.add(invitation)
            record_activity(
                session,
                workspace_id,
                user_id,
                "invited",
                "invitation",
                None,
                f"invited {email} as {invited_role.value}",
            )
            session.commit()
            return invitation, token

    def invitations(self, user_id: uuid.UUID, workspace_id: uuid.UUID) -> list[WorkspaceInvitation]:
        with self._sessions() as session:
            self._access.require_workspace(session, user_id, workspace_id, "manage")
            return list(
                session.scalars(
                    select(WorkspaceInvitation)
                    .where(WorkspaceInvitation.workspace_id == workspace_id)
                    .order_by(WorkspaceInvitation.created_at.desc())
                )
            )

    def revoke(self, user_id: uuid.UUID, workspace_id: uuid.UUID, invitation_id: uuid.UUID) -> None:
        with self._sessions() as session:
            self._access.require_workspace(session, user_id, workspace_id, "manage")
            invitation = session.get(WorkspaceInvitation, invitation_id)
            if invitation is None or invitation.workspace_id != workspace_id:
                raise NotFoundError("invitation not found")
            if invitation.accepted_at is not None:
                raise ConflictError("This invitation was already accepted")
            invitation.revoked_at = datetime.now(UTC)
            session.commit()

    def preview_invitation(self, token: str) -> tuple[WorkspaceInvitation, Workspace]:
        with self._sessions() as session:
            invitation = session.scalars(
                select(WorkspaceInvitation).where(
                    WorkspaceInvitation.token_hash == hash_token(token)
                )
            ).first()
            if invitation is None:
                raise NotFoundError("invitation not found")
            workspace = session.get(Workspace, invitation.workspace_id)
            if workspace is None:
                raise RuntimeError("workspace is missing")
            return invitation, workspace

    def accept(self, user_id: uuid.UUID, email: str, token: str) -> Workspace:
        now = datetime.now(UTC)
        with self._sessions() as session:
            invitation = session.scalars(
                select(WorkspaceInvitation)
                .where(WorkspaceInvitation.token_hash == hash_token(token))
                .with_for_update()
            ).first()
            if invitation is None:
                raise NotFoundError("invitation not found")
            if invitation.revoked_at is not None:
                raise ConflictError("This invitation was revoked")
            if invitation.accepted_at is not None:
                raise ConflictError("This invitation was already used")
            if invitation.expires_at <= now:
                raise ConflictError("This invitation has expired; ask for a new one")
            if invitation.email.lower() != email.lower():
                raise PermissionDeniedError("This invitation was sent to a different email address")
            if session.get(WorkspaceMember, (invitation.workspace_id, user_id)) is None:
                session.add(
                    WorkspaceMember(
                        workspace_id=invitation.workspace_id, user_id=user_id, role=invitation.role
                    )
                )
            invitation.accepted_at = now
            invitation.accepted_by = user_id
            name = session.scalar(select(User.display_name).where(User.id == user_id))
            record_activity(
                session,
                invitation.workspace_id,
                user_id,
                "member_joined",
                "member",
                user_id,
                f"{name} joined as {invitation.role}",
            )
            session.commit()
            workspace = session.get(Workspace, invitation.workspace_id)
            if workspace is None:
                raise RuntimeError("workspace is missing")
            return workspace

    # ---- shared papers --------------------------------------------------------------------------

    def add_paper(self, user_id: uuid.UUID, workspace_id: uuid.UUID, paper_id: uuid.UUID) -> bool:
        with self._sessions() as session:
            self._access.require_workspace(session, user_id, workspace_id, "write")
            if not self._access.can_read_paper(session, user_id, paper_id):
                raise NotFoundError(f"paper {paper_id} not found")
            if session.get(WorkspacePaper, (workspace_id, paper_id)) is not None:
                return False
            session.add(
                WorkspacePaper(workspace_id=workspace_id, paper_id=paper_id, added_by=user_id)
            )
            title = session.scalar(select(Paper.title).where(Paper.id == paper_id)) or "a paper"
            record_activity(
                session,
                workspace_id,
                user_id,
                "paper_added",
                "paper",
                paper_id,
                f"added “{title}”",
            )
            session.commit()
            return True

    def remove_paper(
        self, user_id: uuid.UUID, workspace_id: uuid.UUID, paper_id: uuid.UUID
    ) -> None:
        with self._sessions() as session:
            role = self._access.require_workspace(session, user_id, workspace_id, "write")
            link = session.get(WorkspacePaper, (workspace_id, paper_id))
            if link is None:
                raise NotFoundError(f"paper {paper_id} not found in this workspace")
            if link.added_by != user_id and ROLE_RANK[role] < ROLE_RANK[WorkspaceRole.ADMIN]:
                raise PermissionDeniedError("Only admins can remove papers others added")
            title = session.scalar(select(Paper.title).where(Paper.id == paper_id)) or "a paper"
            session.delete(link)
            record_activity(
                session,
                workspace_id,
                user_id,
                "paper_removed",
                "paper",
                paper_id,
                f"removed “{title}”",
            )
            session.commit()

    def papers(self, user_id: uuid.UUID, workspace_id: uuid.UUID) -> list[uuid.UUID]:
        with self._sessions() as session:
            self._access.require_workspace(session, user_id, workspace_id, "read")
            return list(
                session.scalars(
                    select(WorkspacePaper.paper_id)
                    .where(WorkspacePaper.workspace_id == workspace_id)
                    .order_by(WorkspacePaper.added_at.desc())
                )
            )

    # ---- activity -------------------------------------------------------------------------------

    def activity(
        self,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID | None,
        limit: int = 50,
        before: datetime | None = None,
    ) -> list[tuple[WorkspaceActivity, str | None, str]]:
        """Activity of one workspace, or of every workspace the user belongs to."""
        with self._sessions() as session:
            if workspace_id is not None:
                self._access.require_workspace(session, user_id, workspace_id, "read")
                ids = [workspace_id]
            else:
                ids = self._access.member_workspace_ids(session, user_id)
            if not ids:
                return []
            statement = (
                select(WorkspaceActivity, User.display_name, Workspace.name)
                .outerjoin(User, User.id == WorkspaceActivity.actor_id)
                .join(Workspace, Workspace.id == WorkspaceActivity.workspace_id)
                .where(WorkspaceActivity.workspace_id.in_(ids))
            )
            if before is not None:
                statement = statement.where(WorkspaceActivity.created_at < before)
            rows = session.execute(
                statement.order_by(WorkspaceActivity.created_at.desc()).limit(limit)
            ).all()
        return [(a, name, ws) for a, name, ws in rows]

    def dashboard(self, user_id: uuid.UUID, workspace_id: uuid.UUID) -> dict[str, object]:
        with self._sessions() as session:
            self._access.require_workspace(session, user_id, workspace_id, "read")
            tasks = session.execute(
                select(ResearchTask.status, func.count())
                .where(ResearchTask.workspace_id == workspace_id)
                .group_by(ResearchTask.status)
            ).all()
            projects = session.scalar(
                select(func.count())
                .select_from(Project)
                .where(Project.workspace_id == workspace_id, Project.archived_at.is_(None))
            )
            papers = session.scalar(
                select(func.count())
                .select_from(WorkspacePaper)
                .where(WorkspacePaper.workspace_id == workspace_id)
            )
        return {
            "tasks_by_status": {str(k): int(v) for k, v in tasks},
            "active_projects": int(projects or 0),
            "papers": int(papers or 0),
        }
