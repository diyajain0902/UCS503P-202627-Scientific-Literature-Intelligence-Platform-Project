"""Accounts and sessions: register, login, logout, profile, password, sessions, audit log."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, Field

from app.api.v1.deps import (
    ERRORS,
    SESSION_COOKIE,
    ContainerDep,
    UserDep,
    client_ip,
    session_token,
)
from app.services.auth import AuthenticatedUser

router = APIRouter(prefix="/auth", tags=["auth"], responses=ERRORS)

_PREF_KEYS = {
    "citation_style",
    "recommendation_sources",
    "recommendation_recency_years",
    "recommendation_min_year",
    "email_notifications",
    "weekly_digest",
    "notify_kinds",
    "theme_density",
}


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)
    display_name: str = Field(min_length=1, max_length=120)


class LoginRequest(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    id: str
    email: str
    display_name: str
    preferences: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class SessionOut(BaseModel):
    user: UserOut
    token: str
    """Bearer token for API clients. Browsers use the HttpOnly cookie set on this response."""


class ProfileUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    preferences: dict[str, Any] | None = None


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class SessionInfo(BaseModel):
    id: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    user_agent: str | None
    ip: str | None
    current: bool


class AuditOut(BaseModel):
    action: str
    target_type: str | None
    target_id: str | None
    ip: str | None
    created_at: datetime


def _set_cookie(response: Response, token: str, container: ContainerDep) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=container.settings.session_ttl_hours * 3600,
        httponly=True,
        secure=container.settings.cookie_secure,
        samesite="lax",
        path="/api",
    )


def _user_out(container: ContainerDep, user: AuthenticatedUser) -> UserOut:
    record = container.auth.get_user(user.id)
    return UserOut(
        id=str(record.id),
        email=record.email,
        display_name=record.display_name,
        preferences=record.preferences or {},
        created_at=record.created_at,
    )


@router.post("/register", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
def register(
    body: RegisterRequest, request: Request, response: Response, container: ContainerDep
) -> SessionOut:
    ip = client_ip(request)
    container.limiter.check(f"auth:{ip}", container.settings.auth_rate_limit_per_minute, 60)
    user, token = container.auth.register(body.email, body.password, body.display_name, ip)
    _set_cookie(response, token, container)
    return SessionOut(user=_user_out(container, user), token=token)


@router.post("/login", response_model=SessionOut)
def login(
    body: LoginRequest, request: Request, response: Response, container: ContainerDep
) -> SessionOut:
    ip = client_ip(request)
    container.limiter.check(f"auth:{ip}", container.settings.auth_rate_limit_per_minute, 60)
    user, token = container.auth.login(
        body.email, body.password, ip, request.headers.get("user-agent")
    )
    _set_cookie(response, token, container)
    return SessionOut(user=_user_out(container, user), token=token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, container: ContainerDep, user: UserDep) -> Response:
    token, _ = session_token(request)
    if token:
        container.auth.logout(token)
    container.auth.audit("auth.logout", user.id, ip=client_ip(request))
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(SESSION_COOKIE, path="/api")
    return response


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(container: ContainerDep, user: UserDep) -> Response:
    container.auth.logout_everywhere(user.id)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(SESSION_COOKIE, path="/api")
    return response


@router.get("/me", response_model=UserOut)
def me(container: ContainerDep, user: UserDep) -> UserOut:
    return _user_out(container, user)


@router.patch("/me", response_model=UserOut)
def update_me(body: ProfileUpdate, container: ContainerDep, user: UserDep) -> UserOut:
    preferences = None
    if body.preferences is not None:
        preferences = {k: v for k, v in body.preferences.items() if k in _PREF_KEYS}
    container.auth.update_profile(user.id, body.display_name, preferences)
    return _user_out(container, user)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    body: PasswordChange, request: Request, container: ContainerDep, user: UserDep
) -> Response:
    container.limiter.check(
        f"auth:{client_ip(request)}", container.settings.auth_rate_limit_per_minute, 60
    )
    container.auth.change_password(
        user.id, body.current_password, body.new_password, user.session_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/sessions", response_model=list[SessionInfo])
def sessions(container: ContainerDep, user: UserDep) -> list[SessionInfo]:
    return [
        SessionInfo(
            id=str(s.id),
            created_at=s.created_at,
            last_seen_at=s.last_seen_at,
            expires_at=s.expires_at,
            user_agent=s.user_agent,
            ip=s.ip,
            current=s.id == user.session_id,
        )
        for s in container.auth.sessions_for(user.id)
    ]


@router.get("/audit", response_model=list[AuditOut])
def audit(
    container: ContainerDep, user: UserDep, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[AuditOut]:
    return [
        AuditOut(
            action=e.action,
            target_type=e.target_type,
            target_id=e.target_id,
            ip=e.ip,
            created_at=e.created_at,
        )
        for e in container.auth.audit_log(user.id, limit)
    ]
