"""Audit logging of mutating requests (design §6).

The middleware deliberately swallows its own failures so auditing can never take the
API down — which means a broken audit path is invisible in production. These tests are
what makes that trade-off safe.
"""

import pytest
from sqlalchemy import select

from app.models.security import AuditLog

pytestmark = [pytest.mark.api, pytest.mark.asyncio]


async def _audit(db) -> list[AuditLog]:
    return list((await db.execute(select(AuditLog).order_by(AuditLog.id))).scalars().all())


async def test_mutating_request_is_recorded(client, db, make_user, auth_headers):
    await make_user("root", "admin")
    await client.post(
        "/api/v1/users",
        headers=await auth_headers("root"),
        json={"username": "new", "password": "anotherpassword", "roles": ["viewer"]},
    )
    entry = next(a for a in await _audit(db) if a.action == "POST /api/v1/users")
    assert entry.resource_type == "users"
    assert entry.detail["status_code"] == 201
    assert entry.detail["username"] == "root"
    assert entry.user_id is not None


async def test_read_requests_are_not_recorded(client, db, make_user, auth_headers):
    """Auditing every GET would bury the events that matter."""
    await make_user("root", "admin")
    before = len(await _audit(db))
    await client.get("/api/v1/devices", headers=await auth_headers("root"))
    after = [a for a in await _audit(db) if a.action.startswith("GET")]
    assert after == []
    assert len(await _audit(db)) >= before


async def test_denied_attempt_is_recorded(client, db, make_user, auth_headers):
    """A 403 on a mutating call is exactly what an audit trail exists to capture."""
    await make_user("nosy", "viewer")
    await client.post("/api/v1/sync", headers=await auth_headers("nosy"), json={"type": "drift"})
    entry = next(a for a in await _audit(db) if a.action == "POST /api/v1/sync")
    assert entry.detail["status_code"] == 403
    assert entry.detail["username"] == "nosy"


async def test_failed_login_records_the_attempted_username(client, db, make_user):
    """Without this, brute-force attempts are unattributable."""
    await make_user("victim", "admin")
    await client.post(
        "/api/v1/auth/token", data={"username": "victim", "password": "wrong-password"}
    )
    entry = next(a for a in await _audit(db) if a.action == "POST /api/v1/auth/token")
    assert entry.detail["status_code"] == 401
    assert entry.detail["username"] == "victim"
    assert entry.user_id is None  # never authenticated


async def test_resource_id_is_extracted_from_the_path(client, db, make_user, auth_headers):
    admin = await make_user("root", "admin")
    await client.patch(
        f"/api/v1/users/{admin.id}", headers=await auth_headers("root"), json={"email": "a@b.c"}
    )
    entry = next(a for a in await _audit(db) if a.action.startswith("PATCH /api/v1/users"))
    assert entry.resource_type == "users"
    assert entry.resource_id == str(admin.id)
