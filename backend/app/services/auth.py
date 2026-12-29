"""Accounts, sessions and the audit log.

Sessions are opaque random tokens; only SHA-256 hashes are stored. Login failures use one message
for "unknown email" and "wrong password" so the endpoint does not reveal which emails exist.
"""

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import AppError, ConflictError, InvalidInputError
from app.core.security import (
    hash_password,
    hash_token,
    new_token,
    password_problem,
    verify_password,
)
from app.db.models import Analysis, Paper, Query
from app.db.platform_models import AuditEvent, AuthSession, LibraryItem, User

logger = logging.getLogger(__name__)

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
# A real hash, so a login for an unknown email costs the same time as a wrong password.
_DUMMY_HASH = hash_password("dummy-password-for-timing")


class AuthenticationError(AppError):
    status_code = 401
    code = "unauthenticated"


class PermissionDeniedError(AppError):
    status_code = 403
    code = "forbidden"


def normalize_email(raw: str) -> str:
    email = raw.strip().lower()
    if not _EMAIL.match(email) or len(email) > 320:
        raise InvalidInputError("enter a valid email address")
    return email


@dataclass(frozen=True)
class AuthenticatedUser:
    id: uuid.UUID
    email: str
    display_name: str
    session_id: uuid.UUID | None = None


class AuthService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        session_ttl: timedelta,
        registration_open: bool,
    ) -> None:
        self._sessions = session_factory
        self._ttl = session_ttl
        self._registration_open = registration_open

    # ---- audit ----------------------------------------------------------------------------------

    def audit(
        self,
        action: str,
        user_id: uuid.UUID | None,
        target_type: str | None = None,
        target_id: object = None,
        ip: str | None = None,
        **detail: object,
    ) -> None:
        with self._sessions() as session:
            session.add(
                AuditEvent(
                    user_id=user_id,
                    action=action,
                    target_type=target_type,
                    target_id=str(target_id) if target_id is not None else None,
                    detail={k: v for k, v in detail.items() if v is not None},
                    ip=ip,
                )
            )
            session.commit()

    # ---- accounts -------------------------------------------------------------------------------

    def register(
        self, email: str, password: str, display_name: str, ip: str | None = None
    ) -> tuple[AuthenticatedUser, str]:
        email = normalize_email(email)
        name = " ".join(display_name.split())
        if not 1 <= len(name) <= 120:
            raise InvalidInputError("display name must be 1 to 120 characters")
        problem = password_problem(password)
        if problem:
            raise InvalidInputError(problem)
        with self._sessions() as session:
            first = session.scalar(select(func.count()).select_from(User)) == 0
            if not first and not self._registration_open:
                raise PermissionDeniedError(
                    "Self-registration is closed on this server; ask an administrator"
                )
            if session.scalar(select(User.id).where(func.lower(User.email) == email)):
                raise ConflictError("An account with this email already exists")
            user = User(email=email, display_name=name, password_hash=hash_password(password))
            session.add(user)
            session.flush()
            if first:
                self._adopt_legacy_data(session, user.id)
            session.commit()
            user_id = user.id
        self.audit("auth.register", user_id, "user", user_id, ip, first_account=first or None)
        return self._open_session(user_id, ip, None)

    @staticmethod
    def _adopt_legacy_data(session: Session, user_id: uuid.UUID) -> None:
        """Rows created before accounts existed belong to the first account (single-user installs
        keep their corpus, history and analyses)."""
        orphan_papers = select(Paper.id).where(
            ~select(LibraryItem.paper_id).where(LibraryItem.paper_id == Paper.id).exists()
        )
        for (paper_id,) in session.execute(orphan_papers).all():
            session.add(LibraryItem(user_id=user_id, paper_id=paper_id))
        session.execute(update(Query).where(Query.user_id.is_(None)).values(user_id=user_id))
        session.execute(update(Analysis).where(Analysis.user_id.is_(None)).values(user_id=user_id))
        logger.info("legacy_data_adopted", extra={"user_id": str(user_id)})

    def login(
        self, email: str, password: str, ip: str | None = None, user_agent: str | None = None
    ) -> tuple[AuthenticatedUser, str]:
        try:
            email = normalize_email(email)
        except InvalidInputError:
            email = ""
        with self._sessions() as session:
            user = session.scalars(select(User).where(func.lower(User.email) == email)).first()
            ok = verify_password(password, user.password_hash if user else _DUMMY_HASH)
            if user is None or not ok or not user.is_active:
                self.audit("auth.login_failed", user.id if user else None, ip=ip)
                raise AuthenticationError("Incorrect email or password")
            user.last_login_at = datetime.now(UTC)
            session.commit()
            user_id = user.id
        self.audit("auth.login", user_id, ip=ip)
        return self._open_session(user_id, ip, user_agent)

    def _open_session(
        self, user_id: uuid.UUID, ip: str | None, user_agent: str | None
    ) -> tuple[AuthenticatedUser, str]:
        token = new_token()
        now = datetime.now(UTC)
        with self._sessions() as session:
            record = AuthSession(
                user_id=user_id,
                token_hash=hash_token(token),
                expires_at=now + self._ttl,
                ip=ip,
                user_agent=(user_agent or "")[:300] or None,
            )
            session.add(record)
            # Opportunistic clean-up of this user's expired sessions.
            session.execute(
                delete(AuthSession).where(
                    AuthSession.user_id == user_id, AuthSession.expires_at < now
                )
            )
            session.commit()
            user = session.get(User, user_id)
            if user is None:
                raise RuntimeError("user is missing")
            return (
                AuthenticatedUser(user.id, user.email, user.display_name, record.id),
                token,
            )

    def resolve(self, token: str) -> AuthenticatedUser:
        now = datetime.now(UTC)
        with self._sessions() as session:
            row = session.execute(
                select(AuthSession, User)
                .join(User, User.id == AuthSession.user_id)
                .where(AuthSession.token_hash == hash_token(token))
            ).first()
            if row is None:
                raise AuthenticationError("Sign in to continue")
            record, user = row
            if record.expires_at <= now or not user.is_active:
                raise AuthenticationError("Your session has expired; sign in again")
            if (now - record.last_seen_at).total_seconds() > 300:
                record.last_seen_at = now
                session.commit()
            return AuthenticatedUser(user.id, user.email, user.display_name, record.id)

    def logout(self, token: str) -> None:
        with self._sessions() as session:
            session.execute(delete(AuthSession).where(AuthSession.token_hash == hash_token(token)))
            session.commit()

    def logout_everywhere(self, user_id: uuid.UUID) -> int:
        with self._sessions() as session:
            result = session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
            session.commit()
        self.audit("auth.logout_all", user_id)
        return int(getattr(result, "rowcount", 0) or 0)

    def change_password(
        self, user_id: uuid.UUID, current: str, new: str, keep_session: uuid.UUID | None
    ) -> None:
        problem = password_problem(new)
        if problem:
            raise InvalidInputError(problem)
        with self._sessions() as session:
            user = session.get(User, user_id)
            if user is None or not verify_password(current, user.password_hash):
                raise AuthenticationError("Current password is incorrect")
            user.password_hash = hash_password(new)
            # Every other session ends: a changed password must lock out a thief's session.
            statement = delete(AuthSession).where(AuthSession.user_id == user_id)
            if keep_session is not None:
                statement = statement.where(AuthSession.id != keep_session)
            session.execute(statement)
            session.commit()
        self.audit("auth.password_changed", user_id)

    def update_profile(
        self, user_id: uuid.UUID, display_name: str | None, preferences: dict[str, object] | None
    ) -> User:
        with self._sessions() as session:
            user = session.get(User, user_id)
            if user is None:
                raise RuntimeError("user is missing")
            if display_name is not None:
                name = " ".join(display_name.split())
                if not 1 <= len(name) <= 120:
                    raise InvalidInputError("display name must be 1 to 120 characters")
                user.display_name = name
            if preferences is not None:
                user.preferences = {**(user.preferences or {}), **preferences}
            session.commit()
            return user

    def get_user(self, user_id: uuid.UUID) -> User:
        with self._sessions() as session:
            user = session.get(User, user_id)
            if user is None:
                raise RuntimeError("user is missing")
            return user

    def sessions_for(self, user_id: uuid.UUID) -> list[AuthSession]:
        with self._sessions() as session:
            return list(
                session.scalars(
                    select(AuthSession)
                    .where(
                        AuthSession.user_id == user_id, AuthSession.expires_at > datetime.now(UTC)
                    )
                    .order_by(AuthSession.last_seen_at.desc())
                ).all()
            )

    def audit_log(self, user_id: uuid.UUID, limit: int = 50) -> list[AuditEvent]:
        with self._sessions() as session:
            return list(
                session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.user_id == user_id)
                    .order_by(AuditEvent.created_at.desc())
                    .limit(limit)
                ).all()
            )
