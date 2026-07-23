#!/usr/bin/env sh
# Container entrypoint shared by the api, worker and beat services.
#
# Two optional startup steps, both controlled by environment variables so the single
# image can serve all three roles:
#
#   WAIT_FOR_DB=1     block until Postgres accepts connections (api, worker)
#   RUN_MIGRATIONS=1  apply Alembic migrations before starting (api only)
#
# Migrations are gated rather than unconditional because the entrypoint runs for every
# service: letting api, worker and beat all migrate would race three concurrent
# `alembic upgrade head` runs against one database. Exactly one service owns schema.
set -e

if [ "${WAIT_FOR_DB:-0}" = "1" ]; then
  echo "[entrypoint] waiting for database..."
  until python -c "
import asyncio, sys
import asyncpg
from app.core.config import settings

async def check():
    dsn = settings.database_url.replace('postgresql+asyncpg://', 'postgresql://')
    conn = await asyncpg.connect(dsn)
    await conn.close()

try:
    asyncio.run(check())
except Exception as exc:
    print(exc, file=sys.stderr)
    sys.exit(1)
" 2>/dev/null; do
    echo "[entrypoint] database not ready, retrying in 2s..."
    sleep 2
  done
  echo "[entrypoint] database is up"
fi

if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
  echo "[entrypoint] applying migrations..."
  alembic upgrade head
fi

echo "[entrypoint] starting: $*"
exec "$@"
