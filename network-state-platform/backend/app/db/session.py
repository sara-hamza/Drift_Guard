"""Async SQLAlchemy engine + session factory + FastAPI dependency."""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

# pool_pre_ping validates a connection before handing it out, so a database restart
# or a proxy dropping idle connections surfaces as a reconnect rather than an error
# on the next query. Sizes are configurable because the right pool depends on how
# many API workers share one database.
engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_timeout=settings.db_pool_timeout,
    pool_recycle=settings.db_pool_recycle,
    echo=False,
)

AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield a database session (FastAPI dependency)."""
    async with AsyncSessionLocal() as session:
        yield session
