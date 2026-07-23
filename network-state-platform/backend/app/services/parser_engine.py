"""parser-engine service (Phase 4).

Reads the raw configurations mirrored by oxidized-reader and turns each one into
**canonical actual state**, stored one row per section in `parsed_state`.

Design choices, consistent with the other sync services:
    * Idempotent. A config version is parsed once; re-running replaces a device's
      sections in place rather than accumulating duplicates.
    * Resilient. One device's unparseable config does not abort the run — it is
      counted and reported in the SyncRun stats.
    * Read-only with respect to Oxidized/NetBox; it only consumes `configs`.
    * Devices whose platform has no registered parser are skipped and reported, so
      an unsupported vendor is visible rather than silently absent.
"""

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import selectinload
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.models.enums import RunStatus, SyncType
from app.models.inventory import Device
from app.models.ops import SyncRun
from app.models.state import Config, ParsedState
from app.services.parsers import ParserError, get_parser

logger = logging.getLogger("nsmp.parser_engine")


async def _latest_config(session: AsyncSession, device_id: int) -> Config | None:
    """The most recently collected configuration for a device."""
    return (
        await session.execute(
            select(Config)
            .where(Config.device_id == device_id)
            .order_by(Config.collected_at.desc(), Config.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def parse_device(session: AsyncSession, device: Device, stats: dict) -> None:
    """Parse one device's latest config into canonical sections."""
    parser_key = device.platform.parser_key if device.platform else None
    parser = get_parser(parser_key)
    if parser is None:
        stats["unsupported"].append(f"{device.name} ({parser_key or 'no platform'})")
        return

    config = await _latest_config(session, device.id)
    if config is None or not config.config_text:
        stats["no_config"].append(device.name)
        return

    try:
        canonical = parser.parse(config.config_text)
    except ParserError as exc:
        logger.warning("parse failed for %s: %s", device.name, exc)
        stats["failed"].append(f"{device.name}: {exc}")
        return

    # Replace this device's sections wholesale so a section that disappears from the
    # config does not linger as stale canonical state.
    await session.execute(delete(ParsedState).where(ParsedState.device_id == device.id))
    now = datetime.now(UTC)
    for section, data in canonical.items():
        session.add(
            ParsedState(
                device_id=device.id,
                config_id=config.id,
                section=section,
                data=data,
                parsed_at=now,
            )
        )
    stats["devices_parsed"] += 1
    stats["sections"] += len(canonical)


async def run_parse(session: AsyncSession) -> dict:
    """Parse the latest stored config for every device in the inventory cache."""
    devices = (
        (await session.execute(select(Device).options(selectinload(Device.platform))))
        .scalars()
        .all()
    )

    stats: dict = {
        "devices": len(devices),
        "devices_parsed": 0,
        "sections": 0,
        "unsupported": [],
        "no_config": [],
        "failed": [],
    }
    if not devices:
        logger.warning("parser-engine: inventory cache is empty — run netbox-sync first")

    for device in devices:
        await parse_device(session, device, stats)

    await session.commit()
    logger.info("parse stats: %s", stats)
    return stats


async def _run_tracked() -> dict:
    """Run the parse inside a fresh engine/session, recording a SyncRun row."""
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            run = SyncRun(type=SyncType.parse, status=RunStatus.running)
            session.add(run)
            await session.commit()
            await session.refresh(run)
            try:
                stats = await run_parse(session)
                run.status = RunStatus.success
                run.stats = stats
            except Exception as exc:
                logger.exception("parse run failed")
                run.status = RunStatus.failed
                run.error = str(exc)
                stats = {"error": str(exc)}
            run.finished_at = datetime.now(UTC)
            await session.commit()
            return {"run_id": run.id, **stats}
    finally:
        await engine.dispose()


def run_parse_blocking() -> dict:
    """Synchronous entrypoint for Celery workers (creates its own event loop)."""
    return asyncio.run(_run_tracked())
