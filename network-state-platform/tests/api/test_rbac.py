"""RBAC enforcement across the API surface (design §6.1).

This is the regression net for the role matrix. Every route is asserted for every
role, plus anonymous, so a new endpoint added without a guard — or a router-level
dependency accidentally dropped — fails here rather than in production.
"""

import pytest

pytestmark = [pytest.mark.api, pytest.mark.asyncio]

# (method, path, minimum role required). None means "no role is sufficient" is not
# applicable — anonymous is always rejected; these are the authenticated expectations.
VIEWER_ROUTES = [
    ("GET", "/api/v1/devices"),
    ("GET", "/api/v1/drift"),
    ("GET", "/api/v1/drift/summary"),
    ("GET", "/api/v1/sync/runs"),
]
OPERATOR_ROUTES = [
    ("POST", "/api/v1/sync"),
]
ADMIN_ROUTES = [
    ("GET", "/api/v1/users"),
]

ALL_PROTECTED = VIEWER_ROUTES + OPERATOR_ROUTES + ADMIN_ROUTES


async def _call(client, method: str, path: str, headers=None):
    """Issue a request with a body appropriate to the route."""
    body = {"type": "drift"} if path.endswith("/sync") else None
    return await client.request(method, path, headers=headers or {}, json=body)


# --------------------------------------------------------------------------- #
# Anonymous
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("method", "path"), ALL_PROTECTED)
async def test_anonymous_is_rejected(client, method, path):
    """No endpoint under /api/v1 may be reachable without a token."""
    response = await _call(client, method, path)
    assert response.status_code == 401, f"{method} {path} allowed anonymous access"


@pytest.mark.parametrize(("method", "path"), ALL_PROTECTED)
async def test_garbage_token_is_rejected(client, method, path):
    response = await _call(client, method, path, {"Authorization": "Bearer not.a.token"})
    assert response.status_code == 401


async def test_health_stays_public(client):
    """Liveness probes must not require credentials."""
    assert (await client.get("/health")).status_code == 200


# --------------------------------------------------------------------------- #
# The role matrix
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("method", "path"), VIEWER_ROUTES)
@pytest.mark.parametrize("role", ["viewer", "operator", "admin"])
async def test_read_routes_allow_every_role(client, make_user, auth_headers, method, path, role):
    await make_user(f"u_{role}", role)
    response = await _call(client, method, path, await auth_headers(f"u_{role}"))
    assert response.status_code == 200


@pytest.mark.parametrize(("method", "path"), OPERATOR_ROUTES)
async def test_operator_routes_reject_viewer(client, make_user, auth_headers, method, path):
    await make_user("only_viewer", "viewer")
    response = await _call(client, method, path, await auth_headers("only_viewer"))
    assert response.status_code == 403


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
@pytest.mark.parametrize("role", ["viewer", "operator"])
async def test_admin_routes_reject_lesser_roles(
    client, make_user, auth_headers, method, path, role
):
    await make_user(f"lesser_{role}", role)
    response = await _call(client, method, path, await auth_headers(f"lesser_{role}"))
    assert response.status_code == 403


async def test_admin_may_reach_admin_routes(client, make_user, auth_headers):
    await make_user("the_admin", "admin")
    response = await client.get("/api/v1/users", headers=await auth_headers("the_admin"))
    assert response.status_code == 200


# --------------------------------------------------------------------------- #
# Hierarchy
# --------------------------------------------------------------------------- #
async def test_admin_inherits_operator_permissions(client, make_user, auth_headers):
    """`admin` holds only the admin role, yet must satisfy operator-guarded routes."""
    user = await make_user("solo_admin", "admin")
    assert [r.name for r in user.roles] == ["admin"]

    response = await client.post(
        "/api/v1/sync", headers=await auth_headers("solo_admin"), json={"type": "drift"}
    )
    assert response.status_code == 202


async def test_user_with_no_roles_is_forbidden_everywhere(client, make_user, auth_headers):
    """Authenticating is not authorisation — a role-less account can read nothing."""
    await make_user("no_roles")
    headers = await auth_headers("no_roles")
    for method, path in ALL_PROTECTED:
        response = await _call(client, method, path, headers)
        assert response.status_code == 403, f"{method} {path} allowed a role-less user"


async def test_multiple_roles_take_the_highest(client, make_user, auth_headers):
    await make_user("multi", "viewer", "admin")
    response = await client.get("/api/v1/users", headers=await auth_headers("multi"))
    assert response.status_code == 200


# --------------------------------------------------------------------------- #
# Live account state is re-checked, not trusted from the token
# --------------------------------------------------------------------------- #
async def test_deactivating_a_user_invalidates_their_live_token(client, db, make_user, token_for):
    """A still-valid JWT must stop working the moment the account is disabled."""
    user = await make_user("soon_disabled", "viewer")
    headers = {"Authorization": f"Bearer {await token_for('soon_disabled')}"}
    assert (await client.get("/api/v1/devices", headers=headers)).status_code == 200

    user.is_active = False
    await db.flush()

    assert (await client.get("/api/v1/devices", headers=headers)).status_code == 401


async def test_revoking_a_role_takes_effect_immediately(client, db, make_user, token_for):
    """Roles come from the database each request, so a downgrade applies at once."""
    user = await make_user("demoted", "operator")
    headers = {"Authorization": f"Bearer {await token_for('demoted')}"}
    response = await client.post("/api/v1/sync", headers=headers, json={"type": "drift"})
    assert response.status_code == 202

    user.roles = []
    await db.flush()

    response = await client.post("/api/v1/sync", headers=headers, json={"type": "drift"})
    assert response.status_code == 403
