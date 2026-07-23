"""Uniform error responses.

Without these handlers an unhandled exception returns FastAPI's bare
`Internal Server Error` — a different shape from every deliberate `HTTPException`, and
with the traceback rendered to the client when debug is on. Clients then have to parse
two different error formats, and a stack trace leaks internal paths and library
versions to whoever triggered the fault.

Every error now returns the same envelope, and every 500 carries the request id so a
user-reported failure maps to exact log lines.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import REQUEST_ID_HEADER, request_id_var

logger = logging.getLogger("nsmp.errors")


def _envelope(status_code: int, detail: object, **extra: object) -> JSONResponse:
    """Build the single error shape the API returns."""
    body: dict[str, object] = {"detail": detail}
    request_id = request_id_var.get()
    if request_id:
        body["request_id"] = request_id
    body.update(extra)

    headers = {REQUEST_ID_HEADER: request_id} if request_id else None
    return JSONResponse(status_code=status_code, content=body, headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
    """Install handlers so every error path returns the same envelope."""

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Preserve auth challenge headers (WWW-Authenticate) that 401s rely on.
        response = _envelope(exc.status_code, exc.detail)
        for key, value in (exc.headers or {}).items():
            response.headers[key] = value
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _envelope(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Request validation failed",
            errors=exc.errors(),
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Log the full traceback server-side; return only the request id to the caller.
        logger.exception("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        return _envelope(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Internal server error. Quote the request_id when reporting this.",
        )
