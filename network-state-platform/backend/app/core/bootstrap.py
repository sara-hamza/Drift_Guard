"""First-run bootstrap: seed the three roles and the initial admin account.

Runs at API startup so a fresh `docker compose up` yields a stack you can actually log
into. Idempotent — existing roles and users are left untouched, and the admin password
is never reset on a database that already has one.
"""

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rbac import Role as RoleName
from app.core.security import hash_password
from app.db.session import AsyncSessionLocal
from app.models.security import Role, User

logger = logging.getLogger("nsmp.bootstrap")


async def _ensure_roles(session: AsyncSession) -> dict[str, Role]:
    existing = {r.name: r for r in (await session.execute(select(Role))).scalars().all()}
    for name in (r.value for r in RoleName):
        if name not in existing:
            role = Role(name=name)
            session.add(role)
            existing[name] = role
            logger.info("created role %r", name)
    await session.flush()
    return existing


async def bootstrap() -> None:
    """Seed roles, and create the initial admin if no users exist at all."""
    async with AsyncSessionLocal() as session:
        roles = await _ensure_roles(session)

        user_count = (await session.execute(select(func.count(User.id)))).scalar_one()
        if user_count == 0:
            if not settings.initial_admin_password:
                logger.warning(
                    "No users exist and INITIAL_ADMIN_PASSWORD is unset — the API has "
                    "no accounts and every request will return 401. Set it and restart."
                )
            else:
                session.add(
                    User(
                        username=settings.initial_admin_username,
                        email=None,
                        hashed_password=hash_password(settings.initial_admin_password),
                        is_active=True,
                        roles=[roles[RoleName.admin.value]],
                    )
                )
                logger.warning(
                    "Created initial admin %r from INITIAL_ADMIN_PASSWORD. "
                    "Change this password now.",
                    settings.initial_admin_username,
                )

        await session.commit()
