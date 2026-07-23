"""Unit tests for the auth primitives — password hashing, JWTs, and the role hierarchy.

Pure functions only: no database, no HTTP. The end-to-end RBAC matrix is exercised
against the running API; these cover the logic those routes depend on.
"""

import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from jose import jwt

BACKEND = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.core.config import settings  # noqa: E402
from app.core.rbac import Role, role_rank  # noqa: E402
from app.core.security import (  # noqa: E402
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


# --------------------------------------------------------------------------- #
# Password hashing
# --------------------------------------------------------------------------- #
def test_password_round_trip():
    hashed = hash_password("correct horse battery staple")
    assert verify_password("correct horse battery staple", hashed)


def test_wrong_password_is_rejected():
    assert not verify_password("wrong", hash_password("right"))


def test_hash_is_salted():
    """Two hashes of the same password must differ, or the store leaks equality."""
    assert hash_password("same") != hash_password("same")


def test_hash_is_not_reversible():
    assert "secret" not in hash_password("secret")


def test_user_without_local_password_cannot_log_in():
    """OIDC-managed accounts have a NULL hash and must never authenticate locally."""
    assert not verify_password("anything", None)
    assert not verify_password("anything", "")


def test_malformed_hash_is_a_failed_login_not_a_crash():
    assert not verify_password("anything", "not-a-bcrypt-hash")


def test_password_longer_than_bcrypt_limit_is_handled():
    """bcrypt errors above 72 bytes; long passwords must still work, not 500."""
    long_password = "a" * 200
    hashed = hash_password(long_password)
    assert verify_password(long_password, hashed)
    assert not verify_password("b" * 200, hashed)


# --------------------------------------------------------------------------- #
# JWTs
# --------------------------------------------------------------------------- #
def test_token_round_trip_carries_subject_and_roles():
    claims = decode_access_token(create_access_token("alice", ["operator"]))
    assert claims is not None
    assert claims["sub"] == "alice"
    assert claims["roles"] == ["operator"]


def test_token_signed_with_another_key_is_rejected():
    forged = jwt.encode({"sub": "mallory", "roles": ["admin"]}, "not-our-key", algorithm="HS256")
    assert decode_access_token(forged) is None


def test_garbage_token_is_rejected():
    assert decode_access_token("not.a.token") is None
    assert decode_access_token("") is None


def test_expired_token_is_rejected():
    expired = jwt.encode(
        {
            "sub": "alice",
            "roles": [],
            "exp": datetime.now(UTC) - timedelta(minutes=1),
        },
        settings.secret_key,
        algorithm=settings.jwt_algorithm,
    )
    assert decode_access_token(expired) is None


def test_token_carries_an_expiry():
    claims = decode_access_token(create_access_token("alice", []))
    assert claims["exp"] > time.time()


# --------------------------------------------------------------------------- #
# Role hierarchy
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "roles,expected",
    [
        ([], 0),
        (["viewer"], 1),
        (["operator"], 2),
        (["admin"], 3),
        (["viewer", "admin"], 3),  # highest wins
        (["operator", "viewer"], 2),
    ],
)
def test_role_rank(roles, expected):
    assert role_rank(roles) == expected


def test_unknown_role_grants_nothing():
    assert role_rank(["superuser"]) == 0
    assert role_rank(["superuser", "viewer"]) == 1


def test_admin_satisfies_every_lower_requirement():
    """The hierarchy is what lets a route declare only its minimum role."""
    admin = role_rank(["admin"])
    assert all(admin >= role_rank([r.value]) for r in Role)


def test_viewer_does_not_satisfy_operator():
    assert role_rank(["viewer"]) < role_rank(["operator"])
