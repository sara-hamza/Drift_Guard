"""User administration. Admin role only."""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_admin
from app.core.rbac import Role as RoleName
from app.core.security import hash_password
from app.db.session import get_db
from app.models.security import AuditLog, Role, User
from app.schemas.auth import UserCreate, UserOut, UserUpdate

logger = logging.getLogger("nsmp.api.users")
router = APIRouter(prefix="/users", tags=["users"], dependencies=[Depends(require_admin)])


def _to_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        username=user.username,
        email=user.email,
        is_active=user.is_active,
        roles=sorted(r.name for r in user.roles),
    )


async def _resolve_roles(db: AsyncSession, names: list[str]) -> list[Role]:
    """Map role names to rows, rejecting anything outside the three known roles."""
    valid = {r.value for r in RoleName}
    unknown = sorted(set(names) - valid)
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown role(s): {', '.join(unknown)}. Valid roles: {', '.join(sorted(valid))}",
        )
    rows = list((await db.execute(select(Role).where(Role.name.in_(names)))).scalars().all())
    found = {r.name for r in rows}
    # Roles are seeded at startup, but create any that a fresh database is missing.
    for missing in set(names) - found:
        row = Role(name=missing)
        db.add(row)
        rows.append(row)
    await db.flush()
    return rows


async def _get_user_or_404(db: AsyncSession, user_id: int) -> User:
    user = (
        await db.execute(select(User).where(User.id == user_id).options(selectinload(User.roles)))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail=f"User {user_id} not found")
    return user


@router.get("", response_model=list[UserOut])
async def list_users(db: AsyncSession = Depends(get_db)) -> list[UserOut]:
    rows = (
        (await db.execute(select(User).options(selectinload(User.roles)).order_by(User.username)))
        .scalars()
        .all()
    )
    return [_to_out(u) for u in rows]


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(payload: UserCreate, db: AsyncSession = Depends(get_db)) -> UserOut:
    existing = (
        await db.execute(select(User).where(User.username == payload.username))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"User '{payload.username}' already exists",
        )
    user = User(
        username=payload.username,
        email=payload.email,
        hashed_password=hash_password(payload.password),
        is_active=True,
        roles=await _resolve_roles(db, payload.roles),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user, attribute_names=["roles"])
    return _to_out(user)


@router.patch("/{user_id}", response_model=UserOut)
async def update_user(
    user_id: int,
    payload: UserUpdate,
    db: AsyncSession = Depends(get_db),
    caller: User = Depends(require_admin),
) -> UserOut:
    user = await _get_user_or_404(db, user_id)

    if payload.password is not None:
        user.hashed_password = hash_password(payload.password)
    if payload.email is not None:
        user.email = payload.email
    if payload.roles is not None:
        # Guard against an admin removing their own admin role and locking everyone out.
        if user.id == caller.id and RoleName.admin.value not in payload.roles:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="You cannot remove your own admin role",
            )
        user.roles = await _resolve_roles(db, payload.roles)
    if payload.is_active is not None:
        if user.id == caller.id and not payload.is_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="You cannot deactivate your own account",
            )
        user.is_active = payload.is_active

    await db.commit()
    await db.refresh(user, attribute_names=["roles"])
    return _to_out(user)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    caller: User = Depends(require_admin),
) -> None:
    if user_id == caller.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="You cannot delete your own account"
        )
    user = await _get_user_or_404(db, user_id)

    # An account that has acted on the system is referenced by `audit_logs`. Deleting it
    # would either break that trail or, if cascaded, destroy the evidence it exists to
    # preserve. Such accounts are retired with `is_active=false` instead; only accounts
    # that never did anything can be removed outright.
    audited = (
        await db.execute(select(func.count(AuditLog.id)).where(AuditLog.user_id == user_id))
    ).scalar_one()
    if audited:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"User '{user.username}' has {audited} audit log entries and cannot be "
                "deleted without breaking the audit trail. Deactivate the account "
                'instead: PATCH /users/{id} with {"is_active": false}.'
            ),
        )

    await db.delete(user)
    await db.commit()
