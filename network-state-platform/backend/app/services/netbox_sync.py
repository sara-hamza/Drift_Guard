"""netbox-sync service.

Pulls intended-state objects from NetBox and UPSERTs them into the local
inventory cache. Order matters (FK dependencies):
    sites -> device_roles -> platforms -> vrfs/vlans -> devices -> interfaces -> ip_addresses

Each run is wrapped in a SyncRun row (audit + observability). Idempotent:
re-running updates existing rows (matched by netbox_id) rather than duplicating.
"""

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.integrations.netbox import get_netbox
from app.models.enums import RunStatus, SyncType
from app.models.inventory import (
    VLAN,
    VRF,
    Device,
    DeviceRole,
    Interface,
    IPAddress,
    Platform,
    Site,
)
from app.models.ops import SyncRun

logger = logging.getLogger("nsmp.netbox_sync")


def _val(obj):
    """pynetbox status/type fields are Records with .value; normalize to str|None."""
    if obj is None:
        return None
    return getattr(obj, "value", None) or str(obj)


def _parser_key(slug: str | None) -> str | None:
    """Map a NetBox platform slug to a parser plugin key."""
    s = (slug or "").lower()
    if "srlinux" in s or "sr_linux" in s or "sr-linux" in s:
        return "srlinux"
    if "junos" in s:
        return "junos"
    if "ios" in s:
        return "ios"
    if "eos" in s or "arista" in s:
        return "eos"
    return s or None


async def _upsert(session: AsyncSession, model, netbox_id: int, defaults: dict):
    """Insert or update a row keyed by netbox_id. Returns the (flushed) instance."""
    res = await session.execute(select(model).where(model.netbox_id == netbox_id))
    obj = res.scalar_one_or_none()
    if obj is None:
        obj = model(netbox_id=netbox_id, **defaults)
        session.add(obj)
    else:
        for k, v in defaults.items():
            setattr(obj, k, v)
    await session.flush()
    return obj


async def run_netbox_sync(session: AsyncSession) -> dict:
    """Perform the full inventory sync. Returns per-object counts."""
    nb = get_netbox()
    stats: dict[str, int] = {}

    site_map, role_map, platform_map, device_map, iface_map = {}, {}, {}, {}, {}

    for s in nb.dcim.sites.all():
        site_map[s.id] = await _upsert(
            session, Site, s.id, {"name": s.name, "slug": s.slug, "status": _val(s.status)}
        )
    stats["sites"] = len(site_map)

    for r in nb.dcim.device_roles.all():
        role_map[r.id] = await _upsert(session, DeviceRole, r.id, {"name": r.name, "slug": r.slug})
    stats["device_roles"] = len(role_map)

    for p in nb.dcim.platforms.all():
        platform_map[p.id] = await _upsert(
            session,
            Platform,
            p.id,
            {"name": p.name, "slug": p.slug, "parser_key": _parser_key(p.slug)},
        )
    stats["platforms"] = len(platform_map)

    for v in nb.ipam.vrfs.all():
        await _upsert(session, VRF, v.id, {"name": v.name, "rd": v.rd})
    stats["vrfs"] = nb.ipam.vrfs.count()

    for vl in nb.ipam.vlans.all():
        await _upsert(
            session,
            VLAN,
            vl.id,
            {
                "vid": vl.vid,
                "name": vl.name,
                "site_id": site_map[vl.site.id].id if vl.site else None,
                "status": _val(vl.status),
            },
        )
    stats["vlans"] = nb.ipam.vlans.count()

    for d in nb.dcim.devices.all():
        device_map[d.id] = await _upsert(
            session,
            Device,
            d.id,
            {
                "name": d.name,
                "site_id": site_map[d.site.id].id if d.site else None,
                "role_id": role_map[d.role.id].id if d.role else None,
                "platform_id": platform_map[d.platform.id].id if d.platform else None,
                "primary_ip": str(d.primary_ip.address) if d.primary_ip else None,
                "status": _val(d.status),
                "serial": d.serial or None,
                "model": d.device_type.model if d.device_type else None,
                "last_synced_at": datetime.now(UTC),
            },
        )
    stats["devices"] = len(device_map)

    for i in nb.dcim.interfaces.all():
        dev = device_map.get(i.device.id)
        if dev is None:
            continue
        iface_map[i.id] = await _upsert(
            session,
            Interface,
            i.id,
            {
                "device_id": dev.id,
                "name": i.name,
                "type": _val(i.type),
                "enabled": bool(i.enabled),
                "description": i.description or None,
                "mgmt_only": bool(i.mgmt_only),
            },
        )
    stats["interfaces"] = len(iface_map)

    ip_count = 0
    for ip in nb.ipam.ip_addresses.all():
        iface_local = None
        if getattr(ip, "assigned_object_type", None) == "dcim.interface" and ip.assigned_object_id:
            io = iface_map.get(ip.assigned_object_id)
            iface_local = io.id if io else None
        await _upsert(
            session,
            IPAddress,
            ip.id,
            {"address": str(ip.address), "interface_id": iface_local, "status": _val(ip.status)},
        )
        ip_count += 1
    stats["ip_addresses"] = ip_count

    await session.commit()
    logger.info("netbox sync stats: %s", stats)
    return stats


async def _run_tracked() -> dict:
    """Run the sync inside a fresh engine/session, recording a SyncRun row."""
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            run = SyncRun(type=SyncType.netbox, status=RunStatus.running)
            session.add(run)
            await session.commit()
            await session.refresh(run)
            try:
                stats = await run_netbox_sync(session)
                run.status = RunStatus.success
                run.stats = stats
            except Exception as exc:
                logger.exception("netbox sync failed")
                run.status = RunStatus.failed
                run.error = str(exc)
                stats = {"error": str(exc)}
            run.finished_at = datetime.now(UTC)
            await session.commit()
            return {"run_id": run.id, **stats}
    finally:
        await engine.dispose()


def run_netbox_sync_blocking() -> dict:
    """Synchronous entrypoint for Celery workers (creates its own event loop)."""
    return asyncio.run(_run_tracked())
