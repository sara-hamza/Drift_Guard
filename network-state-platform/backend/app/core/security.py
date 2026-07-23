"""Password hashing and JWT issuing/verification.

Deliberately small: bcrypt for passwords, HS256 JWTs for sessions. No refresh tokens
in this phase — the dashboard re-authenticates when a token expires.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import bcrypt
from jose import JWTError, jwt

from app.core.config import settings

logger = logging.getLogger("nsmp.security")

#: bcrypt hashes at most 72 bytes and *errors* on longer input rather than truncating.
#: Passwords are pre-truncated to keep that an input detail, not a runtime failure.
_BCRYPT_MAX_BYTES = 72


def _encode(password: str) -> bytes:
    return password.encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    """Hash a plaintext password for storage."""
    return bcrypt.hashpw(_encode(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str | None) -> bool:
    """Check a plaintext password against a stored hash."""
    if not hashed:
        # OIDC-managed users have no local password; they cannot log in locally.
        return False
    try:
        return bcrypt.checkpw(_encode(password), hashed.encode("utf-8"))
    except ValueError:
        # Malformed/legacy hash — treat as a failed login rather than a 500.
        logger.warning("stored password hash is not valid bcrypt")
        return False


def create_access_token(subject: str, roles: list[str]) -> str:
    """Issue a signed JWT for a username and its roles."""
    now = datetime.now(UTC)
    claims = {
        "sub": subject,
        "roles": roles,
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_expire_minutes),
    }
    return jwt.encode(claims, settings.secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict | None:
    """Return the token's claims, or None if it is invalid or expired."""
    try:
        return jwt.decode(token, settings.secret_key, algorithms=[settings.jwt_algorithm])
    except JWTError:
        return None
