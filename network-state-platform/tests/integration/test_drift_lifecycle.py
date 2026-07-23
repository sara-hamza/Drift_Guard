"""Drift lifecycle against a real database (design §3.3).

`diff_canonical` is covered by unit tests; what this file protects is the *persistence*
half — the upsert on (device, category, object_key, field), and the open → ack →
resolved → reopened transitions. Those depend on real constraints, real JSONB storage
and real timezone-aware timestamps, so they are exercised against PostgreSQL.
"""

from datetime import datetime

import pytest
from sqlalchemy import select

from app.models.drift import DriftEvent
from app.models.enums import DriftStatus, Severity
from app.models.inventory import Device, Interface, IPAddress, Platform, Site
from app.models.state import IntendedState, ParsedState
from app.services.drift_engine import run_drift
from app.services.parsers import SECTION_INTERFACES, SECTION_SYSTEM

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

INTENDED_IP = "10.0.12.1/30"
DRIFTED_IP = "10.0.12.5/30"


@pytest.fixture
async def device(db):
    """A device whose NetBox intent is ethernet-1/1 = 10.0.12.1/30, description to-r2."""
    site = Site(netbox_id=1, name="Lab-DC1", slug="lab-dc1", status="active")
    platform = Platform(netbox_id=1, name="Nokia SR Linux", slug="srlinux", parser_key="srlinux")
    db.add_all([site, platform])
    await db.flush()

    dev = Device(netbox_id=1, name="r1", site_id=site.id, platform_id=platform.id, status="active")
    db.add(dev)
    await db.flush()

    iface = Interface(
        netbox_id=1,
        device_id=dev.id,
        name="ethernet-1/1",
        enabled=True,
        description="to-r2",
        mgmt_only=False,
    )
    db.add(iface)
    await db.flush()
    db.add(IPAddress(netbox_id=1, address=INTENDED_IP, interface_id=iface.id, status="active"))
    await db.flush()
    return dev


async def set_actual(db, dev, ipv4: str, *, admin: str = "up", description: str = "to-r2"):
    """Replace the device's parsed (actual) canonical state."""
    for row in (
        (await db.execute(select(ParsedState).where(ParsedState.device_id == dev.id)))
        .scalars()
        .all()
    ):
        await db.delete(row)
    db.add_all(
        [
            ParsedState(device_id=dev.id, section=SECTION_SYSTEM, data={"hostname": "r1"}),
            ParsedState(
                device_id=dev.id,
                section=SECTION_INTERFACES,
                data={
                    "ethernet-1/1": {
                        "admin": admin,
                        "description": description,
                        "ipv4": [ipv4] if ipv4 else [],
                        "vlan": None,
                        "vrf": "default",
                    }
                },
            ),
        ]
    )
    await db.flush()


async def open_events(db, dev) -> list[DriftEvent]:
    return list(
        (
            await db.execute(
                select(DriftEvent).where(DriftEvent.device_id == dev.id).order_by(DriftEvent.id)
            )
        )
        .scalars()
        .all()
    )


# --------------------------------------------------------------------------- #
async def test_matching_state_produces_no_drift(db, device):
    await set_actual(db, device, INTENDED_IP)
    stats = await run_drift(db)

    assert stats["devices_compared"] == 1
    assert stats["findings"] == 0
    assert await open_events(db, device) == []


async def test_ip_mismatch_creates_one_high_event(db, device):
    """The Phase 5 definition of done, asserted against the database."""
    await set_actual(db, device, DRIFTED_IP)
    stats = await run_drift(db)

    assert stats["new"] == 1
    events = await open_events(db, device)
    assert len(events) == 1
    event = events[0]
    assert (event.category, event.object_key, event.field) == ("interface", "ethernet-1/1", "ipv4")
    assert event.expected == INTENDED_IP
    assert event.actual == DRIFTED_IP
    assert event.severity == Severity.high
    assert event.status == DriftStatus.open


async def test_repeated_runs_update_rather_than_duplicate(db, device):
    """An unchanged drift must age one row, not accumulate new ones."""
    await set_actual(db, device, DRIFTED_IP)
    await run_drift(db)
    first = (await open_events(db, device))[0]
    first_detected, first_id = first.first_detected, first.id

    stats = await run_drift(db)

    assert stats["new"] == 0
    assert stats["updated"] == 1
    events = await open_events(db, device)
    assert len(events) == 1
    assert events[0].id == first_id
    assert events[0].first_detected == first_detected  # preserved
    assert events[0].last_seen >= first_detected


async def test_correcting_the_device_resolves_the_event(db, device):
    await set_actual(db, device, DRIFTED_IP)
    await run_drift(db)

    await set_actual(db, device, INTENDED_IP)
    stats = await run_drift(db)

    assert stats["resolved"] == 1
    events = await open_events(db, device)
    assert len(events) == 1
    assert events[0].status == DriftStatus.resolved
    assert isinstance(events[0].resolved_at, datetime)


async def test_regression_reopens_the_same_row(db, device):
    """A corrected-then-broken-again field reopens, rather than duplicating."""
    await set_actual(db, device, DRIFTED_IP)
    await run_drift(db)
    original_id = (await open_events(db, device))[0].id

    await set_actual(db, device, INTENDED_IP)
    await run_drift(db)

    await set_actual(db, device, DRIFTED_IP)
    stats = await run_drift(db)

    assert stats["reopened"] == 1
    events = await open_events(db, device)
    assert len(events) == 1
    assert events[0].id == original_id
    assert events[0].status == DriftStatus.open
    assert events[0].resolved_at is None


async def test_operator_acknowledgement_survives_a_rerun(db, device):
    """Acking must not be undone by the next sync while the drift persists."""
    await set_actual(db, device, DRIFTED_IP)
    await run_drift(db)

    event = (await open_events(db, device))[0]
    event.status = DriftStatus.ack
    await db.flush()

    await run_drift(db)

    assert (await open_events(db, device))[0].status == DriftStatus.ack


async def test_distinct_fields_are_distinct_events(db, device):
    """The uniqueness key includes the field, so two fields drift independently."""
    await set_actual(db, device, DRIFTED_IP, admin="down")
    await run_drift(db)

    fields = {e.field for e in await open_events(db, device)}
    assert fields == {"ipv4", "admin"}


async def test_intended_state_is_persisted_for_the_api(db, device):
    """`/devices/{id}/intended` reads what the drift run generated."""
    await set_actual(db, device, INTENDED_IP)
    await run_drift(db)

    rows = (
        (await db.execute(select(IntendedState).where(IntendedState.device_id == device.id)))
        .scalars()
        .all()
    )
    sections = {r.section: r.data for r in rows}

    assert sections[SECTION_SYSTEM] == {"hostname": "r1"}
    assert sections[SECTION_INTERFACES]["ethernet-1/1"]["ipv4"] == [INTENDED_IP]


async def test_device_without_parsed_state_is_skipped_not_flagged(db, device):
    """No actual state means unknown, not "everything drifted"."""
    stats = await run_drift(db)

    assert stats["not_parsed"] == ["r1"]
    assert stats["devices_compared"] == 0
    assert await open_events(db, device) == []


async def test_mgmt_only_interfaces_are_excluded_by_default(db, device):
    """DHCP-assigned management ports would otherwise drift on every run."""
    mgmt = Interface(netbox_id=2, device_id=device.id, name="mgmt0", enabled=True, mgmt_only=True)
    db.add(mgmt)
    await db.flush()
    db.add(IPAddress(netbox_id=2, address="172.20.20.2/24", interface_id=mgmt.id))
    await db.flush()

    await set_actual(db, device, INTENDED_IP)
    await run_drift(db)

    assert [e.object_key for e in await open_events(db, device)] == []
