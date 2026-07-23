"""oxidized-reader service.

Consumes the Oxidized Git backup repository (the network's *actual* state) and
mirrors it into the local database:

    configs        — the latest raw configuration per device (deduped by sha256)
    config_history — the per-device commit log (author, timestamp, message, shortstat)

Design choices:
    * Read-only. We never write to Oxidized, Git, or a device.
    * Idempotent. A device whose config is unchanged since the last run inserts no new
      `configs` row (matched on sha256); history inserts only commits we haven't seen.
    * Devices come from the inventory cache (populated by netbox-sync), so run that first.
    * Each run is wrapped in a SyncRun row for audit/observability.

Blocking Git I/O runs inside the worker's asyncio loop (one task per worker thread),
mirroring how netbox-sync calls blocking pynetbox — consistent and safe here.
"""

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.integrations.oxidized import OxidizedRepo, sha256_text
from app.models.enums import RunStatus, SyncType
from app.models.inventory import Device
from app.models.ops import SyncRun
from app.models.state import Config, ConfigHistory

logger = logging.getLogger("nsmp.oxidized_reader")


async def _sync_device_config(
    session: AsyncSession, repo: OxidizedRepo, dev: Device, stats: dict
) -> None:
    """Mirror one device's latest config + new history commits into the DB."""
    relpath = repo.resolve_file(dev.name)
    if relpath is None:
        stats["missing"].append(dev.name)
        logger.warning("no Oxidized config file found for device '%s'", dev.name)
        return

    text = repo.read_latest(relpath)
    digest = sha256_text(text)
    latest = repo.latest_commit(relpath)

    # --- Latest config: insert only if content changed since the last stored version. ---
    existing = (
        await session.execute(
            select(Config)
            .where(Config.device_id == dev.id)
            .order_by(Config.collected_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    if existing is not None and existing.sha256 == digest:
        stats["configs_unchanged"] += 1
    else:
        cfg_kwargs: dict[str, object] = {
            "device_id": dev.id,
            "git_commit": latest.sha if latest else None,
            "source": "oxidized",
            "config_text": text,
            "sha256": digest,
            "backup_status": "success",
        }
        if latest is not None:
            cfg_kwargs["collected_at"] = latest.committed_at
        session.add(Config(**cfg_kwargs))
        stats["configs_new"] += 1

    # --- History: insert commits we don't already have (dedup on git_commit). ---
    seen = set(
        (
            await session.execute(
                select(ConfigHistory.git_commit).where(ConfigHistory.device_id == dev.id)
            )
        )
        .scalars()
        .all()
    )
    for ci in repo.history(relpath, limit=settings.oxidized_history_limit):
        if ci.sha in seen:
            continue
        session.add(
            ConfigHistory(
                device_id=dev.id,
                git_commit=ci.sha,
                committed_at=ci.committed_at,
                author=ci.author,
                message=ci.message,
                diff_summary=ci.diff_summary,
            )
        )
        stats["history_new"] += 1


async def run_oxidized_sync(session: AsyncSession) -> dict:
    """Pull the Oxidized repo and mirror configs/history for every known device."""
    repo = OxidizedRepo(
        settings.oxidized_git_url, settings.oxidized_git_branch, settings.oxidized_work_dir
    )
    repo.sync()  # clone/pull (blocking Git I/O)

    devices = (await session.execute(select(Device))).scalars().all()
    stats: dict = {
        "devices": len(devices),
        "configs_new": 0,
        "configs_unchanged": 0,
        "history_new": 0,
        "missing": [],
    }
    if not devices:
        logger.warning("oxidized-reader: inventory cache is empty — run netbox-sync first")

    for dev in devices:
        await _sync_device_config(session, repo, dev, stats)

    await session.commit()
    stats["missing_count"] = len(stats["missing"])
    logger.info("oxidized sync stats: %s", stats)
    return stats


async def _run_tracked() -> dict:
    """Run the sync inside a fresh engine/session, recording a SyncRun row."""
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            run = SyncRun(type=SyncType.oxidized, status=RunStatus.running)
            session.add(run)
            await session.commit()
            await session.refresh(run)
            try:
                stats = await run_oxidized_sync(session)
                run.status = RunStatus.success
                run.stats = stats
            except Exception as exc:
                logger.exception("oxidized sync failed")
                run.status = RunStatus.failed
                run.error = str(exc)
                stats = {"error": str(exc)}
            run.finished_at = datetime.now(UTC)
            await session.commit()
            return {"run_id": run.id, **stats}
    finally:
        await engine.dispose()


def run_oxidized_sync_blocking() -> dict:
    """Synchronous entrypoint for Celery workers (creates its own event loop)."""
    return asyncio.run(_run_tracked())
