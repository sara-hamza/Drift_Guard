"""Authentication and RBAC dependencies.

The role model and hierarchy live in `app.core.rbac` (pure logic); this module binds
them to FastAPI requests.

Roles are read from the database on each request rather than trusted from the JWT
claims, so revoking a role takes effect immediately instead of when the token expires.
"""

from __future__ import annotations

import logging

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.rbac import Role, satisfies
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.security import User

logger = logging.getLogger("nsmp.api.deps")

# auto_error=False so an anonymous request reaches our handler and gets a consistent
# 401 with a WWW-Authenticate header, rather than FastAPI's bare 403.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token", auto_error=False)

UNAUTHENTICATED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


async def get_current_user(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Resolve the authenticated, active user from the bearer token."""
    if not token:
        raise UNAUTHENTICATED

    claims = decode_access_token(token)
    if not claims or not claims.get("sub"):
        raise UNAUTHENTICATED

    user = (
        await db.execute(
            select(User).where(User.username == claims["sub"]).options(selectinload(User.roles))
        )
    ).scalar_one_or_none()

    if user is None or not user.is_active:
        # A token stays cryptographically valid after the account is disabled or
        # deleted, so account state is re-checked on every request.
        raise UNAUTHENTICATED

    # Stashed for the audit middleware, which runs outside the dependency graph.
    request.state.user_id = user.id
    request.state.username = user.username
    return user


def require_role(minimum: Role):
    """Dependency factory enforcing a minimum role."""

    async def _guard(user: User = Depends(get_current_user)) -> User:
        if not satisfies([r.name for r in user.roles], minimum):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires the '{minimum.value}' role or higher",
            )
        return user

    return _guard


#: Route-level shorthands.
require_viewer = require_role(Role.viewer)
require_operator = require_role(Role.operator)
require_admin = require_role(Role.admin)
