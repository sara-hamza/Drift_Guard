"""drift-engine service (Phase 5) — the product's output.

Diffs canonical **intended** state (built from NetBox) against canonical **actual**
state (parsed from Oxidized backups) and maintains `drift_events`.

The diff itself is pure and vendor-agnostic: `diff_canonical()` takes two canonical
trees and returns findings, with no database or NetBox knowledge. That keeps the
interesting logic directly unit-testable.

Drift lifecycle
---------------
Events are upserted on `(device, category, object_key, field)` so a persistent drift is
one row that ages, not a new row per run:

* **new** — inserted `open`, `first_detected` = now.
* **still drifting** — `last_seen`, `expected` and `actual` refresh; `first_detected`
  and any `ack` are preserved, so operator acknowledgement survives re-runs.
* **corrected** — flips to `resolved` with `resolved_at` set.
* **regressed** — a previously `resolved` row that drifts again reopens as `open` and
  its `resolved_at` clears, rather than staying resolved or duplicating.

Intent rule
-----------
A field whose intended value is `None` means NetBox expresses no intent, and is skipped
(see `intended_state`). This keeps unmodelled attributes from generating noise.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import selectinload
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.models.drift import DriftEvent
from app.models.enums import DriftStatus, RunStatus, Severity, SyncType
from app.models.inventory import Device
from app.models.ops import SyncRun
from app.models.state import IntendedState, ParsedState
from app.services.intended_state import build_intended_state, excluded_interface_names
from app.services.parsers import SECTION_INTERFACES, SECTION_SYSTEM, CanonicalState

logger = logging.getLogger("nsmp.drift_engine")

CATEGORY_INTERFACE = "interface"
CATEGORY_SYSTEM = "system"

#: Marker used for `presence` findings, where the drift is the object itself.
PRESENT = "present"
ABSENT = "absent"

#: How much each mismatched field matters operationally.
FIELD_SEVERITY: dict[str, Severity] = {
    "ipv4": Severity.high,
    "admin": Severity.high,
    "presence": Severity.high,
    "hostname": Severity.medium,
    "vrf": Severity.medium,
    "vlan": Severity.medium,
    "description": Severity.low,
}

#: Human-readable explanation per field, surfaced in the dashboard.
FIELD_REASON: dict[str, str] = {
    "ipv4": "Address mismatch from intended design",
    "admin": "Administrative state differs from intended",
    "description": "Interface description differs from intended",
    "hostname": "Configured hostname differs from NetBox device name",
    "vrf": "Interface is bound to an unintended network-instance",
    "vlan": "VLAN encapsulation differs from intended",
}

#: Interface fields compared, in report order.
INTERFACE_FIELDS = ("admin", "ipv4", "description", "vlan", "vrf")


@dataclass(frozen=True)
class DriftFinding:
    """One intended-vs-actual difference, before it is persisted."""

    category: str
    object_key: str
    field: str
    expected: str | None
    actual: str | None
    severity: Severity
    reason: str

    @property
    def identity(self) -> tuple[str, str, str]:
        """The tuple `drift_events` is unique on (within a device)."""
        return (self.category, self.object_key, self.field)


def _render(value) -> str | None:
    """Render a canonical value as the human-readable string stored on the event."""
    if value is None:
        return None
    if isinstance(value, list | tuple):
        return ", ".join(str(v) for v in value) if value else ""
    return str(value)


def _values_match(expected, actual) -> bool:
    """Compare two canonical values, order-insensitively for lists."""
    if isinstance(expected, list | tuple) or isinstance(actual, list | tuple):
        return sorted(expected or []) == sorted(actual or [])
    return expected == actual


def _finding(category: str, object_key: str, field: str, expected, actual) -> DriftFinding:
    return DriftFinding(
        category=category,
        object_key=object_key,
        field=field,
        expected=_render(expected),
        actual=_render(actual),
        severity=FIELD_SEVERITY.get(field, Severity.medium),
        reason=FIELD_REASON.get(field, "Intended and actual state differ"),
    )


def diff_canonical(
    intended: CanonicalState,
    actual: CanonicalState,
    ignore_interfaces: set[str] | None = None,
) -> list[DriftFinding]:
    """Diff two canonical state trees. Pure — no database, no vendor knowledge.

    `ignore_interfaces` names interfaces excluded from comparison on *both* sides, so an
    interface intentionally left out of intended state is not then reported as
    undocumented (see `intended_state.excluded_interface_names`).
    """
    findings: list[DriftFinding] = []
    ignored = ignore_interfaces or set()

    # --- system ---
    want_host = (intended.get(SECTION_SYSTEM) or {}).get("hostname")
    have_host = (actual.get(SECTION_SYSTEM) or {}).get("hostname")
    if want_host is not None and not _values_match(want_host, have_host):
        findings.append(_finding(CATEGORY_SYSTEM, "hostname", "hostname", want_host, have_host))

    # --- interfaces ---
    want_ifaces = {
        k: v for k, v in (intended.get(SECTION_INTERFACES) or {}).items() if k not in ignored
    }
    have_ifaces = {
        k: v for k, v in (actual.get(SECTION_INTERFACES) or {}).items() if k not in ignored
    }

    for name in sorted(want_ifaces):
        want = want_ifaces[name] or {}
        have = have_ifaces.get(name)
        if have is None:
            # Intended by NetBox but absent from the device's configuration.
            findings.append(_finding(CATEGORY_INTERFACE, name, "presence", PRESENT, ABSENT))
            continue
        for field in INTERFACE_FIELDS:
            expected = want.get(field)
            if expected is None:
                continue  # NetBox expresses no intent for this field
            if not _values_match(expected, have.get(field)):
                findings.append(
                    _finding(CATEGORY_INTERFACE, name, field, expected, have.get(field))
                )

    # Configured on the device but absent from NetBox — undocumented, not a design breach.
    for name in sorted(set(have_ifaces) - set(want_ifaces)):
        findings.append(
            DriftFinding(
                category=CATEGORY_INTERFACE,
                object_key=name,
                field="presence",
                expected=ABSENT,
                actual=PRESENT,
                severity=Severity.low,
                reason="Interface is configured on the device but not documented in NetBox",
            )
        )

    return findings


async def _persist(
    session: AsyncSession, device: Device, findings: list[DriftFinding], run_id: int | None
) -> dict:
    """Upsert findings for one device and resolve anything that no longer drifts."""
    existing = {
        (e.category, e.object_key, e.field): e
        for e in (
            await session.execute(select(DriftEvent).where(DriftEvent.device_id == device.id))
        )
        .scalars()
        .all()
    }
    now = datetime.now(UTC)
    counts = {"new": 0, "updated": 0, "reopened": 0, "resolved": 0}

    for finding in findings:
        event = existing.pop(finding.identity, None)
        if event is None:
            session.add(
                DriftEvent(
                    device_id=device.id,
                    run_id=run_id,
                    category=finding.category,
                    object_key=finding.object_key,
                    field=finding.field,
                    expected=finding.expected,
                    actual=finding.actual,
                    severity=finding.severity,
                    status=DriftStatus.open,
                    reason=finding.reason,
                    first_detected=now,
                    last_seen=now,
                )
            )
            counts["new"] += 1
            continue

        # Refresh the observation but keep first_detected and any operator acknowledgement.
        event.run_id = run_id
        event.expected = finding.expected
        event.actual = finding.actual
        event.severity = finding.severity
        event.reason = finding.reason
        event.last_seen = now
        if event.status == DriftStatus.resolved:
            event.status = DriftStatus.open
            event.resolved_at = None
            counts["reopened"] += 1
        else:
            counts["updated"] += 1

    # Anything left in `existing` was not reported this run — the device now matches.
    for event in existing.values():
        if event.status != DriftStatus.resolved:
            event.status = DriftStatus.resolved
            event.resolved_at = now
            event.last_seen = now
            counts["resolved"] += 1

    return counts


async def _store_intended(session: AsyncSession, device: Device, intended: CanonicalState) -> None:
    """Persist the generated intended state so the API can serve it verbatim."""
    rows = {
        r.section: r
        for r in (
            await session.execute(select(IntendedState).where(IntendedState.device_id == device.id))
        )
        .scalars()
        .all()
    }
    now = datetime.now(UTC)
    for section, data in intended.items():
        row = rows.pop(section, None)
        if row is None:
            session.add(
                IntendedState(device_id=device.id, section=section, data=data, generated_at=now)
            )
        else:
            row.data = data
            row.generated_at = now
    for stale in rows.values():
        await session.delete(stale)


async def _actual_state(session: AsyncSession, device_id: int) -> CanonicalState:
    """Load a device's canonical actual state from `parsed_state`."""
    rows = (
        (await session.execute(select(ParsedState).where(ParsedState.device_id == device_id)))
        .scalars()
        .all()
    )
    return {row.section: row.data for row in rows}


async def run_drift(session: AsyncSession, run_id: int | None = None) -> dict:
    """Build intended state, diff it against parsed actual state, update drift_events."""
    devices = (
        (await session.execute(select(Device).options(selectinload(Device.platform))))
        .scalars()
        .all()
    )

    stats: dict = {
        "devices": len(devices),
        "devices_compared": 0,
        "findings": 0,
        "new": 0,
        "updated": 0,
        "reopened": 0,
        "resolved": 0,
        "not_parsed": [],
    }
    if not devices:
        logger.warning("drift-engine: inventory cache is empty — run netbox-sync first")

    for device in devices:
        actual = await _actual_state(session, device.id)
        intended = await build_intended_state(session, device)
        await _store_intended(session, device, intended)

        if not actual:
            # Without parsed actual state every field would look like drift; skip loudly.
            stats["not_parsed"].append(device.name)
            continue

        ignored = await excluded_interface_names(session, device)
        findings = diff_canonical(intended, actual, ignore_interfaces=ignored)
        counts = await _persist(session, device, findings, run_id)
        stats["devices_compared"] += 1
        stats["findings"] += len(findings)
        for key, value in counts.items():
            stats[key] += value

    await session.commit()
    logger.info("drift stats: %s", stats)
    return stats


async def _run_tracked() -> dict:
    """Run the drift comparison inside a fresh engine/session, recording a SyncRun row."""
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            run = SyncRun(type=SyncType.drift, status=RunStatus.running)
            session.add(run)
            await session.commit()
            await session.refresh(run)
            try:
                stats = await run_drift(session, run_id=run.id)
                run.status = RunStatus.success
                run.stats = stats
            except Exception as exc:
                logger.exception("drift run failed")
                run.status = RunStatus.failed
                run.error = str(exc)
                stats = {"error": str(exc)}
            run.finished_at = datetime.now(UTC)
            await session.commit()
            return {"run_id": run.id, **stats}
    finally:
        await engine.dispose()


def run_drift_blocking() -> dict:
    """Synchronous entrypoint for Celery workers (creates its own event loop)."""
    return asyncio.run(_run_tracked())
