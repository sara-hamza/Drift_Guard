"""Audit logging middleware.

Design §6 requires an `audit_logs` row for every mutating request. Implemented as
middleware rather than a per-route dependency so a new mutating endpoint is covered the
moment it is added, instead of relying on the author remembering to opt in.

The middleware runs *after* the route, so `request.state.user_id` — set by
`get_current_user` — is populated by the time the row is written. Failed and rejected
attempts are recorded too: a 401/403 on a mutating call is exactly what an audit trail
is for.
"""

import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.db.session import AsyncSessionLocal
from app.models.security import AuditLog

logger = logging.getLogger("nsmp.audit")

MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _client_ip(request: Request) -> str | None:
    """Caller IP, preferring the proxy header since the API sits behind nginx."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


class AuditMiddleware(BaseHTTPMiddleware):
    """Record every mutating API call in `audit_logs`."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)

        if request.method not in MUTATING_METHODS:
            return response
        if not request.url.path.startswith("/api/"):
            return response

        try:
            async with AsyncSessionLocal() as session:
                session.add(
                    AuditLog(
                        user_id=getattr(request.state, "user_id", None),
                        action=f"{request.method} {request.url.path}",
                        resource_type=_resource_type(request.url.path),
                        resource_id=_resource_id(request.url.path),
                        ip=_client_ip(request),
                        detail={
                            "status_code": response.status_code,
                            "username": getattr(request.state, "username", None),
                            "query": str(request.url.query) or None,
                        },
                    )
                )
                await session.commit()
        except Exception:
            # Auditing must never take the API down; a failure here is logged loudly
            # but the caller still gets their response.
            logger.exception(
                "failed to write audit log for %s %s", request.method, request.url.path
            )

        return response


def _segments(path: str) -> list[str]:
    """Path segments after the `/api/v1` prefix."""
    parts = [p for p in path.split("/") if p]
    if parts[:2] == ["api", "v1"]:
        parts = parts[2:]
    return parts


def _resource_type(path: str) -> str | None:
    parts = _segments(path)
    return parts[0] if parts else None


def _resource_id(path: str) -> str | None:
    """The first numeric segment, e.g. `/drift/42` -> "42"."""
    for part in _segments(path)[1:]:
        if part.isdigit():
            return part
    return None
