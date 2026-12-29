"""Shared API dependencies: the service container, the authenticated user, and rate limits.

Authentication accepts ``Authorization: Bearer <token>`` (API clients) or the ``slip_session``
cookie (browser). Cookie-authenticated unsafe requests must also send ``X-SLIP-CSRF: 1``: browsers
cannot add a custom header to a cross-site request without a CORS pre-flight, which the CORS
allow-list refuses, so a forged form post or image request is rejected.
"""

from typing import Annotated

from fastapi import Depends, Request

from app.api.v1.schemas import ErrorResponse
from app.container import Container
from app.services.auth import AuthenticatedUser, AuthenticationError, PermissionDeniedError

ERRORS: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorResponse} for code in (401, 403, 404, 422, 429, 502, 503)
}

SESSION_COOKIE = "slip_session"
CSRF_HEADER = "x-slip-csrf"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


def session_token(request: Request) -> tuple[str | None, bool]:
    """(token, from_cookie)."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None, False
    cookie = request.cookies.get(SESSION_COOKIE)
    return (cookie or None), True


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def current_user(request: Request, container: ContainerDep) -> AuthenticatedUser:
    token, from_cookie = session_token(request)
    if not token:
        raise AuthenticationError("Sign in to continue")
    csrf_ok = request.headers.get(CSRF_HEADER) == "1"
    if from_cookie and request.method not in _SAFE_METHODS and not csrf_ok:
        raise PermissionDeniedError("Missing CSRF header (X-SLIP-CSRF)")
    user = container.auth.resolve(token)
    request.state.user = user
    return user


UserDep = Annotated[AuthenticatedUser, Depends(current_user)]


def ai_rate_limit(request: Request, user: UserDep, container: ContainerDep) -> AuthenticatedUser:
    """Per-user limit for endpoints that run the local model or call external providers."""
    container.limiter.check(
        f"ai:{user.id}", container.settings.ai_rate_limit_per_minute, window_seconds=60
    )
    return user


AIUserDep = Annotated[AuthenticatedUser, Depends(ai_rate_limit)]
