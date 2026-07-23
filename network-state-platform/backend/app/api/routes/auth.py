"""Local login and the caller's own identity."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.security import create_access_token, verify_password
from app.db.session import get_db
from app.models.security import User
from app.schemas.auth import Token, UserOut

logger = logging.getLogger("nsmp.api.auth")
router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/token", response_model=Token)
async def login(
    request: Request,
    form: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
) -> Token:
    """Exchange a username and password for a JWT bearer token."""
    # Record the attempted username on the request so the audit middleware captures it
    # even when the login fails — "who was targeted" is the point of a brute-force trail.
    request.state.username = form.username

    user = (
        await db.execute(
            select(User).where(User.username == form.username).options(selectinload(User.roles))
        )
    ).scalar_one_or_none()

    # One message and one code for every failure mode (unknown user, wrong password,
    # disabled account) so the endpoint cannot be used to enumerate valid usernames.
    if (
        user is None
        or not user.is_active
        or not verify_password(form.password, user.hashed_password)
    ):
        logger.info("failed login for username=%r", form.username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    request.state.user_id = user.id
    roles = [r.name for r in user.roles]
    return Token(
        access_token=create_access_token(user.username, roles),
        expires_in=settings.access_token_expire_minutes * 60,
    )


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)) -> UserOut:
    """The authenticated caller — lets the dashboard show identity and gate its UI."""
    return UserOut(
        id=user.id,
        username=user.username,
        email=user.email,
        is_active=user.is_active,
        roles=[r.name for r in user.roles],
    )
