"""Structured logging and request correlation.

Logs are emitted as one JSON object per line so they can be shipped and queried without
regex parsing. Every log line produced while handling a request carries the same
`request_id`, which is also returned in the `X-Request-ID` response header — so a user
reporting a failure gives an identifier that finds the exact lines that produced it.

This is log *structure*, not metrics: no exporter, no scrape endpoint. Prometheus and
Grafana remain out of scope (design §0).
"""

from __future__ import annotations

import json
import logging
import uuid
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

#: Set per request; read by the log formatter on whichever task is logging.
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

REQUEST_ID_HEADER = "X-Request-ID"

#: LogRecord attributes that are standard library noise rather than useful context.
_STANDARD_ATTRS = frozenset(
    """args asctime created exc_info exc_text filename funcName levelname levelno lineno
    module msecs message msg name pathname process processName relativeCreated stack_info
    thread threadName taskName""".split()
)


class JsonFormatter(logging.Formatter):
    """Render each record as a single-line JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        request_id = request_id_var.get()
        if request_id:
            payload["request_id"] = request_id

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        # Anything passed via logger.info(..., extra={...}) is preserved.
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload.setdefault(key, value)

        return json.dumps(payload, default=str)


def configure_logging(level: str, *, json_output: bool = True) -> None:
    """Install the formatter on the root logger.

    Plain-text output stays available for local development, where a human is reading
    the terminal rather than a log aggregator.
    """
    handler = logging.StreamHandler()
    if json_output:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s"))

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # uvicorn installs its own handlers; let them propagate to ours instead so every
    # line goes through one formatter.
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Attach a correlation id to every request, log line and response."""

    async def dispatch(self, request: Request, call_next):
        # Honour an upstream id (load balancer, calling service) so a trace survives
        # across hops; otherwise mint one.
        request_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
        token = request_id_var.set(request_id)
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response
