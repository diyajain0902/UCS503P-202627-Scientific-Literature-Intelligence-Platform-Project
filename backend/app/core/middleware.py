"""HTTP hardening middleware: request body caps and security headers for direct API access.

nginx already caps bodies and sets headers for the browser path; these protect the API when it is
reached directly (risk S4 in docs/security.md).
"""

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject non-multipart bodies whose declared length exceeds ``max_json_bytes`` (413)."""

    def __init__(self, app: ASGIApp, max_json_bytes: int) -> None:
        super().__init__(app)
        self._max = max_json_bytes

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        content_type = request.headers.get("content-type", "")
        length = request.headers.get("content-length")
        if length and not content_type.startswith("multipart/form-data"):
            try:
                too_big = int(length) > self._max
            except ValueError:
                too_big = True
            if too_big:
                return JSONResponse(
                    status_code=413,
                    content={
                        "error": {
                            "code": "payload_too_large",
                            "message": f"Request body exceeds {self._max} bytes",
                        }
                    },
                )
        return await call_next(request)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/api/") and "docs" not in request.url.path:
            response.headers.setdefault("Cache-Control", "no-store")
        return response
