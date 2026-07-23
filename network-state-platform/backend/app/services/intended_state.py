"""Intended-state builder (part of Phase 5).

Projects the NetBox inventory cache into the **same canonical schema** the parser-engine
produces from device configuration. Once both sides speak that schema, drift detection
is a plain tree diff that knows nothing about NetBox or any vendor.

Expressing intent
-----------------
A canonical field is set to `None` when NetBox holds no opinion about it. The drift
engine treats `None` as "no intent expressed" and skips the field, so the platform only
reports drift where NetBox is genuinely authoritative. Concretely, today NetBox seeds
`admin`, `description` and `ipv4`; `vlan` and `vrf` stay `None` until VLAN/VRF
assignment is modelled, rather than generating false drift against every interface.
"""

import logging

from sqlalchemy import false, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.inventory import Device, Interface, IPAddress
from app.services.parsers import SECTION_INTERFACES, SECTION_SYSTEM, CanonicalState

logger = logging.getLogger("nsmp.intended_state")


async def excluded_interface_names(session: AsyncSession, device: Device) -> set[str]:
    """Interfaces deliberately left out of the comparison entirely.

    These must also be suppressed on the *actual* side: an interface dropped from
    intended state would otherwise be reported as "configured but undocumented", simply
    trading one false positive for another.
    """
    if settings.drift_include_mgmt_only:
        return set()
    rows = (
        (
            await session.execute(
                select(Interface.name).where(
                    Interface.device_id == device.id, Interface.mgmt_only.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    return set(rows)


def _clean(value: str | None) -> str | None:
    """Normalize NetBox's empty-string-for-unset convention to None."""
    if value is None:
        return None
    value = value.strip()
    return value or None


async def build_intended_state(session: AsyncSession, device: Device) -> CanonicalState:
    """Build one device's canonical intended state from the inventory cache."""
    query = select(Interface).where(Interface.device_id == device.id)
    if not settings.drift_include_mgmt_only:
        # Out-of-band management ports are DHCP-assigned in most estates: NetBox records
        # the observed lease while the device configuration carries no static address,
        # so comparing them reports drift that no one can ever remediate. Excluded by
        # default and re-enabled with DRIFT_INCLUDE_MGMT_ONLY where mgmt is static.
        query = query.where(Interface.mgmt_only.is_(False))
    interfaces = (await session.execute(query.order_by(Interface.name))).scalars().all()

    # Addresses are joined through the interface, matching how NetBox assigns them.
    rows = (
        await session.execute(
            select(IPAddress.interface_id, IPAddress.address).where(
                IPAddress.interface_id.in_([i.id for i in interfaces]) if interfaces else false()
            )
        )
    ).all()
    addresses: dict[int, list[str]] = {}
    for interface_id, address in rows:
        addresses.setdefault(interface_id, []).append(address)

    canonical_interfaces = {
        iface.name: {
            "admin": "up" if iface.enabled else "down",
            "description": _clean(iface.description),
            "ipv4": sorted(addresses.get(iface.id, [])),
            # Not modelled in NetBox yet — left unset so no drift is claimed.
            "vlan": None,
            "vrf": None,
        }
        for iface in interfaces
    }

    return {
        SECTION_SYSTEM: {"hostname": device.name},
        SECTION_INTERFACES: canonical_interfaces,
    }
