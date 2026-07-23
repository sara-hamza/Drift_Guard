"""Login, identity and user administration over HTTP."""

import pytest

pytestmark = [pytest.mark.api, pytest.mark.asyncio]

ADMIN = {"Content-Type": "application/json"}


async def test_login_returns_a_usable_bearer_token(client, make_user):
    await make_user("alice", "viewer")
    response = await client.post(
        "/api/v1/auth/token", data={"username": "alice", "password": "testpassword123"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] > 0

    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}
    )
    assert me.status_code == 200
    assert me.json()["username"] == "alice"
    assert me.json()["roles"] == ["viewer"]


@pytest.mark.parametrize(
    ("username", "password"),
    [
        ("alice", "wrong-password"),  # bad password
        ("nobody", "testpassword123"),  # unknown user
    ],
)
async def test_login_failures_are_indistinguishable(client, make_user, username, password):
    """Identical status and message, so the endpoint cannot enumerate accounts."""
    await make_user("alice", "viewer")
    response = await client.post(
        "/api/v1/auth/token", data={"username": username, "password": password}
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect username or password"


async def test_disabled_account_cannot_log_in(client, make_user):
    await make_user("dormant", "viewer", is_active=False)
    response = await client.post(
        "/api/v1/auth/token", data={"username": "dormant", "password": "testpassword123"}
    )
    assert response.status_code == 401


async def test_me_requires_authentication(client):
    assert (await client.get("/api/v1/auth/me")).status_code == 401


# --------------------------------------------------------------------------- #
# User administration
# --------------------------------------------------------------------------- #
async def test_admin_can_create_and_list_users(client, make_user, auth_headers):
    await make_user("root", "admin")
    headers = await auth_headers("root")

    created = await client.post(
        "/api/v1/users",
        headers=headers,
        json={"username": "bob", "password": "anotherpassword", "roles": ["operator"]},
    )
    assert created.status_code == 201
    assert created.json()["roles"] == ["operator"]

    listed = await client.get("/api/v1/users", headers=headers)
    assert {u["username"] for u in listed.json()} == {"root", "bob"}


async def test_duplicate_username_is_rejected(client, make_user, auth_headers):
    await make_user("root", "admin")
    headers = await auth_headers("root")
    payload = {"username": "dup", "password": "anotherpassword", "roles": ["viewer"]}

    assert (await client.post("/api/v1/users", headers=headers, json=payload)).status_code == 201
    assert (await client.post("/api/v1/users", headers=headers, json=payload)).status_code == 409


async def test_unknown_role_is_rejected(client, make_user, auth_headers):
    await make_user("root", "admin")
    response = await client.post(
        "/api/v1/users",
        headers=await auth_headers("root"),
        json={"username": "x", "password": "anotherpassword", "roles": ["superuser"]},
    )
    assert response.status_code == 422
    assert "superuser" in response.json()["detail"]


async def test_short_password_is_rejected(client, make_user, auth_headers):
    await make_user("root", "admin")
    response = await client.post(
        "/api/v1/users",
        headers=await auth_headers("root"),
        json={"username": "x", "password": "short", "roles": ["viewer"]},
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "payload",
    [
        {"roles": ["viewer"]},  # demoting yourself
        {"is_active": False},  # disabling yourself
    ],
)
async def test_admin_cannot_lock_themselves_out(client, make_user, auth_headers, payload):
    admin = await make_user("root", "admin")
    response = await client.patch(
        f"/api/v1/users/{admin.id}", headers=await auth_headers("root"), json=payload
    )
    assert response.status_code == 409


async def test_admin_cannot_delete_themselves(client, make_user, auth_headers):
    admin = await make_user("root", "admin")
    response = await client.delete(f"/api/v1/users/{admin.id}", headers=await auth_headers("root"))
    assert response.status_code == 409


async def test_user_with_audit_history_cannot_be_deleted(client, make_user, auth_headers):
    """Deleting them would break the audit trail; they must be deactivated instead."""
    await make_user("root", "admin")
    headers = await auth_headers("root")
    created = await client.post(
        "/api/v1/users",
        headers=headers,
        json={"username": "acted", "password": "anotherpassword", "roles": ["operator"]},
    )
    user_id = created.json()["id"]

    # Any mutating call by that user writes an audit row.
    await client.post(
        "/api/v1/sync",
        headers={"Authorization": f"Bearer {await _login(client, 'acted')}"},
        json={"type": "drift"},
    )

    response = await client.delete(f"/api/v1/users/{user_id}", headers=headers)
    assert response.status_code == 409
    assert "audit" in response.json()["detail"].lower()

    # Deactivation is the supported path.
    patched = await client.patch(
        f"/api/v1/users/{user_id}", headers=headers, json={"is_active": False}
    )
    assert patched.status_code == 200
    assert patched.json()["is_active"] is False


async def test_never_used_account_can_be_deleted(client, make_user, auth_headers):
    await make_user("root", "admin")
    headers = await auth_headers("root")
    created = await client.post(
        "/api/v1/users",
        headers=headers,
        json={"username": "unused", "password": "anotherpassword", "roles": ["viewer"]},
    )
    response = await client.delete(f"/api/v1/users/{created.json()['id']}", headers=headers)
    assert response.status_code == 204


async def _login(client, username: str, password: str = "anotherpassword") -> str:
    response = await client.post(
        "/api/v1/auth/token", data={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]
