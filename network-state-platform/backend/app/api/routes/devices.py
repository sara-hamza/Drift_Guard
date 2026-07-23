"""Device inventory + configuration (actual-state) endpoints.

Read-only views over the inventory cache (from netbox-sync) and the mirrored
configs/history (from oxidized-reader). The `/config/diff` endpoint reads the
Oxidized working copy directly via Git for arbitrary commit pairs.
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.db.session import get_db
from app.integrations.oxidized import OxidizedRepo
from app.models.inventory import Device
from app.models.state import Config, ConfigHistory, IntendedState, ParsedState
from app.schemas.device import ConfigDiffOut, ConfigHistoryOut, ConfigOut, DeviceOut
from app.schemas.drift import CanonicalStateOut

logger = logging.getLogger("nsmp.api.devices")
router = APIRouter(prefix="/devices", tags=["devices"])


def _to_device_out(dev: Device) -> DeviceOut:
    """Flatten related names into the summary schema."""
    return DeviceOut(
        id=dev.id,
        netbox_id=dev.netbox_id,
        name=dev.name,
        status=dev.status,
        primary_ip=dev.primary_ip,
        model=dev.model,
        site=dev.site.name if dev.site else None,
        role=dev.role.name if dev.role else None,
        platform=dev.platform.name if dev.platform else None,
        last_synced_at=dev.last_synced_at,
    )


async def _get_device_or_404(db: AsyncSession, device_id: int) -> Device:
    dev = (
        await db.execute(
            select(Device)
            .where(Device.id == device_id)
            .options(
                selectinload(Device.site),
                selectinload(Device.role),
                selectinload(Device.platform),
            )
        )
    ).scalar_one_or_none()
    if dev is None:
        raise HTTPException(status_code=404, detail=f"Device {device_id} not found")
    return dev


@router.get("", response_model=list[DeviceOut])
async def list_devices(
    limit: int = Query(100, le=1000),
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
) -> list[DeviceOut]:
    """List devices from the inventory cache."""
    rows = (
        (
            await db.execute(
                select(Device)
                .options(
                    selectinload(Device.site),
                    selectinload(Device.role),
                    selectinload(Device.platform),
                )
                .order_by(Device.name)
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return [_to_device_out(d) for d in rows]


@router.get("/{device_id}", response_model=DeviceOut)
async def get_device(device_id: int, db: AsyncSession = Depends(get_db)) -> DeviceOut:
    return _to_device_out(await _get_device_or_404(db, device_id))


@router.get("/{device_id}/intended", response_model=CanonicalStateOut)
async def get_intended_state(
    device_id: int, db: AsyncSession = Depends(get_db)
) -> CanonicalStateOut:
    """Canonical intended state for the device, as built from NetBox by the drift run."""
    dev = await _get_device_or_404(db, device_id)
    rows = (
        (await db.execute(select(IntendedState).where(IntendedState.device_id == device_id)))
        .scalars()
        .all()
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail=f"No intended state for device {device_id}; run a drift sync first",
        )
    return CanonicalStateOut(
        device_id=dev.id,
        device_name=dev.name,
        generated_at=max(r.generated_at for r in rows),
        sections={r.section: r.data for r in rows},
    )


@router.get("/{device_id}/actual", response_model=CanonicalStateOut)
async def get_actual_state(device_id: int, db: AsyncSession = Depends(get_db)) -> CanonicalStateOut:
    """Canonical actual state for the device, as parsed from its latest Oxidized backup."""
    dev = await _get_device_or_404(db, device_id)
    rows = (
        (await db.execute(select(ParsedState).where(ParsedState.device_id == device_id)))
        .scalars()
        .all()
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail=f"No parsed state for device {device_id}; run a parse sync first",
        )
    return CanonicalStateOut(
        device_id=dev.id,
        device_name=dev.name,
        generated_at=max(r.parsed_at for r in rows),
        sections={r.section: r.data for r in rows},
    )


@router.get("/{device_id}/config", response_model=ConfigOut)
async def get_latest_config(device_id: int, db: AsyncSession = Depends(get_db)) -> ConfigOut:
    """Return the device's most recently collected configuration (actual state)."""
    await _get_device_or_404(db, device_id)
    cfg = (
        await db.execute(
            select(Config)
            .where(Config.device_id == device_id)
            .order_by(Config.collected_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if cfg is None:
        raise HTTPException(
            status_code=404,
            detail=f"No configuration stored for device {device_id}; run an oxidized sync first",
        )
    return ConfigOut.model_validate(cfg)


@router.get("/{device_id}/config/history", response_model=list[ConfigHistoryOut])
async def get_config_history(
    device_id: int,
    limit: int = Query(50, le=500),
    db: AsyncSession = Depends(get_db),
) -> list[ConfigHistoryOut]:
    """Return the device's backup/commit history (newest first)."""
    await _get_device_or_404(db, device_id)
    rows = (
        (
            await db.execute(
                select(ConfigHistory)
                .where(ConfigHistory.device_id == device_id)
                .order_by(ConfigHistory.committed_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [ConfigHistoryOut.model_validate(r) for r in rows]


@router.get("/{device_id}/config/diff", response_model=ConfigDiffOut)
async def get_config_diff(
    device_id: int,
    from_commit: str = Query(..., alias="from", description="Base commit SHA"),
    to_commit: str = Query(..., alias="to", description="Target commit SHA"),
    db: AsyncSession = Depends(get_db),
) -> ConfigDiffOut:
    """Unified diff of the device's config between two Oxidized commits."""
    dev = await _get_device_or_404(db, device_id)

    def _compute() -> str | None:
        repo = OxidizedRepo(
            settings.oxidized_git_url, settings.oxidized_git_branch, settings.oxidized_work_dir
        ).open_local()
        relpath = repo.resolve_file(dev.name)
        if relpath is None:
            return None
        return repo.diff(relpath, from_commit, to_commit)

    try:
        diff = await asyncio.to_thread(_compute)
    except RuntimeError as exc:  # repo not initialized
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not compute diff: {exc}") from exc

    if diff is None:
        raise HTTPException(
            status_code=404, detail=f"No Oxidized config file found for device '{dev.name}'"
        )
    return ConfigDiffOut(
        device_id=dev.id,
        device_name=dev.name,
        from_commit=from_commit,
        to_commit=to_commit,
        diff=diff,
    )
