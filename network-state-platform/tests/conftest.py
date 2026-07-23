"""Shared fixtures for integration and API tests.

These run the real FastAPI application against a real PostgreSQL database, because the
things most worth protecting — RBAC enforcement, the drift upsert lifecycle, JSONB
round-trips, timezone-aware columns — are exactly the things a mocked database would
not catch.

Isolation strategy
------------------
A dedicated `<db>_test` database is created once per session and the schema built from
`Base.metadata`. Each test then runs inside a transaction that is rolled back at the
end, with the session joined via SAVEPOINT so that application code calling
`session.commit()` behaves normally without escaping the test's isolation.

Nothing here touches the development database.
"""

import asyncio
from collections.abc import AsyncGenerator
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.rbac import Role as RoleName
from app.core.security import hash_password
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.security import Role, User

TEST_DB_SUFFIX = "_test"


def _split_dsn(dsn: str) -> tuple[str, str]:
    """Split an async DSN into (dsn_without_database, database_name)."""
    parts = urlsplit(dsn)
    database = parts.path.lstrip("/")
    base = urlunsplit((parts.scheme, parts.netloc, "/", parts.query, parts.fragment))
    return base, database


def _asyncpg_dsn(dsn: str) -> str:
    """Strip SQLAlchemy's driver suffix so asyncpg can consume the DSN directly."""
    return dsn.replace("postgresql+asyncpg://", "postgresql://")


async def _create_test_database(base_dsn: str, test_db: str) -> None:
    """Drop and recreate the test database, then build the schema."""
    maintenance = await asyncpg.connect(_asyncpg_dsn(f"{base_dsn}postgres"))
    try:
        # Recreate from scratch so a crashed previous run cannot leak state forward.
        await maintenance.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        await maintenance.execute(f'CREATE DATABASE "{test_db}"')
    finally:
        await maintenance.close()

    engine = create_async_engine(f"{base_dsn}{test_db}", poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


async def _drop_test_database(base_dsn: str, test_db: str) -> None:
    maintenance = await asyncpg.connect(_asyncpg_dsn(f"{base_dsn}postgres"))
    try:
        await maintenance.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
    finally:
        await maintenance.close()


@pytest.fixture(scope="session")
def test_database_url() -> str:
    """Create the test database once per session and return its DSN.

    Deliberately a *synchronous* fixture that runs its async work in a throwaway loop
    via `asyncio.run`. pytest-asyncio gives each test its own event loop, and an
    asyncpg connection or SQLAlchemy engine created on one loop cannot be reused on
    another ("attached to a different loop"). Keeping setup self-contained means no
    async resource ever crosses a loop boundary.
    """
    base_dsn, dev_db = _split_dsn(settings.database_url)
    test_db = f"{dev_db}{TEST_DB_SUFFIX}"

    asyncio.run(_create_test_database(base_dsn, test_db))
    yield f"{base_dsn}{test_db}"
    asyncio.run(_drop_test_database(base_dsn, test_db))


@pytest_asyncio.fixture
async def engine(test_database_url: str):
    """A per-test engine, so it always belongs to the running test's event loop."""
    test_engine = create_async_engine(test_database_url, poolclass=NullPool)
    yield test_engine
    await test_engine.dispose()


@pytest_asyncio.fixture
async def connection(engine):
    """An open AsyncConnection wrapped in a transaction that is always rolled back.

    Exposed separately from `db` because the audit middleware needs to build its own
    session on the *same* connection, and `Session.get_bind()` hands back the sync
    Connection, which `async_sessionmaker` rejects.
    """
    conn = await engine.connect()
    transaction = await conn.begin()
    try:
        yield conn
    finally:
        await transaction.rollback()
        await conn.close()


@pytest_asyncio.fixture
async def db(connection) -> AsyncGenerator[AsyncSession, None]:
    """A session whose work is rolled back when the test finishes.

    `join_transaction_mode="create_savepoint"` means application code can call
    `commit()` normally — it releases a SAVEPOINT rather than ending the outer
    transaction, so isolation holds without the code under test knowing.
    """
    session = AsyncSession(
        bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
    )
    try:
        yield session
    finally:
        await session.close()


@pytest_asyncio.fixture
async def roles(db: AsyncSession) -> dict[str, Role]:
    """The three roles, as the application's bootstrap would create them."""
    created = {}
    for name in (r.value for r in RoleName):
        role = Role(name=name)
        db.add(role)
        created[name] = role
    await db.flush()
    return created


@pytest_asyncio.fixture
async def make_user(db: AsyncSession, roles: dict[str, Role]):
    """Factory creating a local user with the given roles."""

    async def _make(
        username: str, *role_names: str, password: str = "testpassword123", is_active: bool = True
    ) -> User:
        user = User(
            username=username,
            hashed_password=hash_password(password),
            is_active=is_active,
            roles=[roles[r] for r in role_names],
        )
        db.add(user)
        await db.flush()
        return user

    return _make


@pytest_asyncio.fixture
async def client(db: AsyncSession, connection, monkeypatch) -> AsyncGenerator[AsyncClient, None]:
    """An HTTP client bound to the app, with the test session injected.

    The audit middleware opens its own session via `AsyncSessionLocal` rather than the
    request dependency, so that factory is redirected at the test connection too —
    otherwise audit rows would land in the development database.
    """
    session_factory = async_sessionmaker(
        bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
    )
    monkeypatch.setattr("app.core.audit.AsyncSessionLocal", session_factory)

    async def _override_get_db():
        yield db

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def token_for(client: AsyncClient):
    """Log a user in and return their bearer token."""

    async def _token(username: str, password: str = "testpassword123") -> str:
        response = await client.post(
            "/api/v1/auth/token", data={"username": username, "password": password}
        )
        assert response.status_code == 200, response.text
        return response.json()["access_token"]

    return _token


@pytest_asyncio.fixture
async def auth_headers(token_for):
    """Authorization headers for a user."""

    async def _headers(username: str, password: str = "testpassword123") -> dict[str, str]:
        return {"Authorization": f"Bearer {await _token(username, password)}"}

    _token = token_for
    return _headers


@pytest.fixture(autouse=True)
def no_real_celery_dispatch(monkeypatch):
    """Stop tests from enqueuing real background work.

    `POST /sync` dispatches to Celery. Without this, running the suite would kick off
    genuine NetBox and Oxidized syncs against whatever lab the developer has running
    and write to the development database. The tests care that the route is reachable
    and authorised, not that Celery actually accepted the job.
    """

    class _Result:
        id = "test-task-id"

    for name in ("sync_netbox_task", "sync_oxidized_task", "parse_task", "drift_task"):
        monkeypatch.setattr(f"app.tasks.{name}.delay", lambda *a, **k: _Result())
    monkeypatch.setattr(
        "app.api.routes.sync.build_pipeline_chain",
        lambda: type("_Chain", (), {"apply_async": staticmethod(lambda *a, **k: _Result())})(),
    )
