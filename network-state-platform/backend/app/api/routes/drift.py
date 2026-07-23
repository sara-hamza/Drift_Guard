"""Drift event endpoints — the product's primary read surface.

Answers the two questions the platform exists for: *which devices have drift* (the
summary) and *where exactly do they differ* (the event list and detail).
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_operator
from app.db.session import get_db
from app.models.drift import DriftEvent
from app.models.enums import DriftStatus, Severity
from app.models.inventory import Device
from app.schemas.drift import (
    DriftDeviceOut,
    DriftEventOut,
    DriftListOut,
    DriftPatch,
    DriftSummaryOut,
)

logger = logging.getLogger("nsmp.api.drift")
router = APIRouter(prefix="/drift", tags=["drift"])

#: Ordered worst-first so the dashboard can lead with what matters.
SEVERITY_RANK = {
    Severity.critical: 5,
    Severity.high: 4,
    Severity.medium: 3,
    Severity.low: 2,
    Severity.info: 1,
}


def _to_out(event: DriftEvent) -> DriftEventOut:
    return DriftEventOut(
        id=event.id,
        device=DriftDeviceOut(
            id=event.device_id,
            name=event.device.name if event.device else "",
            site=event.device.site.name if event.device and event.device.site else None,
        ),
        category=event.category,
        object_key=event.object_key,
        field=event.field,
        expected=event.expected,
        actual=event.actual,
        severity=event.severity,
        status=event.status,
        reason=event.reason,
        first_detected=event.first_detected,
        last_seen=event.last_seen,
        resolved_at=event.resolved_at,
    )


def _severity_order():
    """SQL ordering expression ranking severity worst-first."""
    return case(SEVERITY_RANK, value=DriftEvent.severity, else_=0).desc()


@router.get("/summary", response_model=list[DriftSummaryOut])
async def drift_summary(db: AsyncSession = Depends(get_db)) -> list[DriftSummaryOut]:
    """Per-device drift counts — the dashboard's device list.

    Declared before `/{drift_id}` so the literal path is not captured by the
    integer-typed detail route.
    """
    rows = (
        await db.execute(
            select(
                Device.id,
                Device.name,
                func.count(DriftEvent.id).filter(DriftEvent.status == DriftStatus.open),
                func.count(DriftEvent.id).filter(DriftEvent.status == DriftStatus.ack),
                func.count(DriftEvent.id).filter(DriftEvent.status == DriftStatus.resolved),
                # Worst severity among events still needing attention. The FILTER
                # clause belongs to the aggregate, not the CASE it wraps.
                func.max(case(SEVERITY_RANK, value=DriftEvent.severity, else_=0)).filter(
                    DriftEvent.status != DriftStatus.resolved
                ),
            )
            .select_from(Device)
            .outerjoin(DriftEvent, DriftEvent.device_id == Device.id)
            .group_by(Device.id, Device.name)
            .order_by(Device.name)
        )
    ).all()

    rank_to_severity = {rank: sev for sev, rank in SEVERITY_RANK.items()}
    return [
        DriftSummaryOut(
            device_id=device_id,
            device_name=name,
            open_count=open_count,
            ack_count=ack_count,
            resolved_count=resolved_count,
            highest_severity=rank_to_severity.get(worst or 0),
        )
        for device_id, name, open_count, ack_count, resolved_count, worst in rows
    ]


@router.get("", response_model=DriftListOut)
async def list_drift(
    device_id: int | None = None,
    severity: Severity | None = None,
    status: DriftStatus | None = None,
    category: str | None = None,
    limit: int = Query(100, le=1000),
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
) -> DriftListOut:
    """List drift events, worst-first, with optional filters."""
    filters = []
    if device_id is not None:
        filters.append(DriftEvent.device_id == device_id)
    if severity is not None:
        filters.append(DriftEvent.severity == severity)
    if status is not None:
        filters.append(DriftEvent.status == status)
    if category is not None:
        filters.append(DriftEvent.category == category)

    total = (await db.execute(select(func.count(DriftEvent.id)).where(*filters))).scalar_one()

    rows = (
        (
            await db.execute(
                select(DriftEvent)
                .where(*filters)
                .options(selectinload(DriftEvent.device).selectinload(Device.site))
                .order_by(_severity_order(), DriftEvent.last_seen.desc(), DriftEvent.id)
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )

    return DriftListOut(count=total, results=[_to_out(e) for e in rows])


@router.get("/{drift_id}", response_model=DriftEventOut)
async def get_drift(drift_id: int, db: AsyncSession = Depends(get_db)) -> DriftEventOut:
    event = await _get_drift_or_404(db, drift_id)
    return _to_out(event)


@router.patch("/{drift_id}", response_model=DriftEventOut, dependencies=[Depends(require_operator)])
async def update_drift(
    drift_id: int, patch: DriftPatch, db: AsyncSession = Depends(get_db)
) -> DriftEventOut:
    """Acknowledge or resolve a drift event. Requires the `operator` role.

    A manual resolve records `resolved_at`; the next drift run will reopen the event if
    the device still differs, so this cannot mask real drift.
    """
    event = await _get_drift_or_404(db, drift_id)
    event.status = patch.status
    if patch.status == DriftStatus.resolved:
        event.resolved_at = func.now()
    else:
        event.resolved_at = None
    await db.commit()
    await db.refresh(event)
    return _to_out(event)


async def _get_drift_or_404(db: AsyncSession, drift_id: int) -> DriftEvent:
    event = (
        await db.execute(
            select(DriftEvent)
            .where(DriftEvent.id == drift_id)
            .options(selectinload(DriftEvent.device).selectinload(Device.site))
        )
    ).scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=404, detail=f"Drift event {drift_id} not found")
    return event
