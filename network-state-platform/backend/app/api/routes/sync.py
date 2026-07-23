"""Sync trigger + run-history endpoints."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_operator
from app.db.session import get_db
from app.models.ops import SyncRun
from app.schemas.sync import SyncRequest, SyncRunOut, SyncTriggerResponse
from app.tasks import (
    build_pipeline_chain,
    drift_task,
    parse_task,
    sync_netbox_task,
    sync_oxidized_task,
)

router = APIRouter(prefix="/sync", tags=["sync"])

#: Single-stage syncs, by request type.
_TASKS = {
    "netbox": sync_netbox_task,
    "oxidized": sync_oxidized_task,
    "parse": parse_task,
    "drift": drift_task,
}


@router.post(
    "",
    response_model=SyncTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_operator)],
)
async def trigger_sync(req: SyncRequest) -> SyncTriggerResponse:
    """Dispatch a background sync. Requires the `operator` role.

    - `netbox`   → refresh the inventory cache from NetBox.
    - `oxidized` → mirror the latest configs + history from the Oxidized Git repo.
    - `parse`    → parse stored configs into canonical actual state.
    - `drift`    → diff intended vs actual and update drift events.
    - `all`      → run the full pipeline as an ordered chain, so each stage consumes
      the previous stage's output instead of racing it.
    """
    if req.type == "all":
        # Same ordered chain celery-beat runs on a schedule — defined once, in tasks.
        res = build_pipeline_chain().apply_async()
        return SyncTriggerResponse(dispatched="all", task_id=res.id)

    task = _TASKS.get(req.type)
    if task is None:
        raise HTTPException(status_code=400, detail=f"Unsupported sync type '{req.type}'")
    res = task.delay()
    return SyncTriggerResponse(dispatched=req.type, task_id=res.id)


@router.get("/runs", response_model=list[SyncRunOut])
async def list_sync_runs(limit: int = 20, db: AsyncSession = Depends(get_db)) -> list[SyncRunOut]:
    rows = (
        (await db.execute(select(SyncRun).order_by(SyncRun.id.desc()).limit(limit))).scalars().all()
    )
    return [SyncRunOut.model_validate(r) for r in rows]
