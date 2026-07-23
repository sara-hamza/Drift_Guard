"""FastAPI application entrypoint for the Network State Management Platform."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from app.api.router import api_router
from app.core.audit import AuditMiddleware
from app.core.bootstrap import bootstrap
from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.core.logging import RequestIdMiddleware, configure_logging
from app.db.session import engine

# JSON lines in deployed environments; human-readable text for local development.
configure_logging(settings.log_level, json_output=settings.environment != "development")
logger = logging.getLogger("nsmp")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Seed roles and the initial admin so a fresh deployment is loginable."""
    try:
        await bootstrap()
    except Exception:
        # A bootstrap failure must not stop the API from serving /health, or the
        # container would crash-loop and hide the underlying database problem.
        logger.exception("bootstrap failed")
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="Intelligence & automation layer over NetBox (intended) and Oxidized (actual).",
    docs_url="/docs",
    openapi_url=f"{settings.api_v1_prefix}/openapi.json",
    lifespan=lifespan,
)

register_exception_handlers(app)

# Middleware runs outermost-last, so RequestIdMiddleware is added last to run first:
# the correlation id must exist before auditing or any handler logs anything.
app.add_middleware(AuditMiddleware)
app.add_middleware(RequestIdMiddleware)

app.include_router(api_router, prefix=settings.api_v1_prefix)


@app.get("/health", tags=["system"])
async def health() -> dict:
    """Liveness/readiness probe with a live database check. Unauthenticated by design."""
    db_ok = True
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("DB health check failed: %s", exc)
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "service": settings.app_name,
        "environment": settings.environment,
        "database": "up" if db_ok else "down",
    }


@app.get("/", tags=["system"])
async def root() -> dict:
    return {"message": settings.app_name, "docs": "/docs", "health": "/health"}
