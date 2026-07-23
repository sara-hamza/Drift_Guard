"""Aggregate API router (v1).

RBAC is applied at the router level so every route in a module inherits it and no
endpoint can be added without a guard:

* `auth`    — unauthenticated (login); `/auth/me` guards itself.
* `devices` — `viewer` (read-only inventory, config and canonical state).
* `drift`   — `viewer` to read; the PATCH route additionally requires `operator`.
* `sync`    — `viewer` to read run history; triggering requires `operator`.
* `users`   — `admin` only (declared on its own router).
"""

from fastapi import APIRouter, Depends

from app.api.deps import require_viewer
from app.api.routes import auth, devices, drift, sync, users

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(devices.router, dependencies=[Depends(require_viewer)])
api_router.include_router(drift.router, dependencies=[Depends(require_viewer)])
api_router.include_router(sync.router, dependencies=[Depends(require_viewer)])
api_router.include_router(users.router)
