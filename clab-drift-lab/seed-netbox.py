#!/usr/bin/env python3
"""Seed NetBox with the drift-lab's *intended* state.

NetBox is the intended-state source of truth. `configure-lab.sh` puts the same design
onto the devices, so a freshly-seeded lab starts at zero drift — which is what makes a
later deliberate change show up as a real, isolated drift event.

Intended design (mirrors the links in ../topology.clab.yml):

    r1:e1-1 <-> r2:e1-1   10.0.12.0/30
    r2:e1-2 <-> r3:e1-1   10.0.23.0/30
    r3:e1-2 <-> r1:e1-2   10.0.13.0/30

Management addresses are re-asserted too: Containerlab hands out mgmt IPs in start
order, so they rotate between deploys and NetBox goes stale.

Idempotent — safe to re-run; existing objects are updated in place.
"""
import os
import sys

import pynetbox

# Credentials come from the environment so this file carries no secrets. Both
# default to the lab's local NetBox; NETBOX_TOKEN has no default on purpose.
NB_URL = os.environ.get("NETBOX_URL", "http://localhost:8000")
NB_TOKEN = os.environ.get("NETBOX_TOKEN", "")

if not NB_TOKEN:
    sys.exit(
        "NETBOX_TOKEN is not set. Export it first, e.g.:\n"
        "  export NETBOX_TOKEN=$(grep '^NETBOX_TOKEN=' ../network-state-platform/.env | cut -d= -f2)"
    )

# device -> (mgmt ip, [(interface, address, description), ...])
INTENDED = {
    "r1": (
        "172.20.20.2/24",
        [
            ("ethernet-1/1", "10.0.12.1/30", "to-r2"),
            ("ethernet-1/2", "10.0.13.2/30", "to-r3"),
        ],
    ),
    "r2": (
        "172.20.20.3/24",
        [
            ("ethernet-1/1", "10.0.12.2/30", "to-r1"),
            ("ethernet-1/2", "10.0.23.1/30", "to-r3"),
        ],
    ),
    "r3": (
        "172.20.20.4/24",
        [
            ("ethernet-1/1", "10.0.23.2/30", "to-r2"),
            ("ethernet-1/2", "10.0.13.1/30", "to-r1"),
        ],
    ),
}

IFACE_TYPE = "100gbase-x-qsfp28"   # SR Linux ethernet-1/N front-panel ports


def upsert_interface(nb, device, name: str, description: str):
    """Create or update a device interface."""
    iface = nb.dcim.interfaces.get(device_id=device.id, name=name)
    if iface is None:
        iface = nb.dcim.interfaces.create(
            device=device.id, name=name, type=IFACE_TYPE,
            enabled=True, description=description,
        )
        print(f"  + interface {name} ({description})")
    else:
        iface.update({"type": IFACE_TYPE, "enabled": True, "description": description})
        print(f"  = interface {name} ({description})")
    return iface


def upsert_address(nb, iface, address: str):
    """Create or update an IP address bound to an interface."""
    ip = nb.ipam.ip_addresses.get(address=address)
    payload = {
        "address": address,
        "status": "active",
        "assigned_object_type": "dcim.interface",
        "assigned_object_id": iface.id,
    }
    if ip is None:
        ip = nb.ipam.ip_addresses.create(**payload)
        print(f"    + {address}")
    else:
        ip.update(payload)
        print(f"    = {address}")
    return ip


def main() -> int:
    nb = pynetbox.api(NB_URL, token=NB_TOKEN)

    # Containerlab rotates mgmt IPs between deploys, so an address we are about to hand
    # to one device may still be another's primary. NetBox refuses to move an address
    # while it holds that role, so detach every primary first and re-assert below.
    for name in INTENDED:
        device = nb.dcim.devices.get(name=name)
        if device is not None and device.primary_ip4:
            device.update({"primary_ip4": None})

    for name, (mgmt_ip, links) in INTENDED.items():
        device = nb.dcim.devices.get(name=name)
        if device is None:
            print(f"!! device {name} not found in NetBox — skipping", file=sys.stderr)
            continue
        print(f"--- {name} ---")

        # Management interface + address, then make it the device's primary IP.
        mgmt_iface = upsert_interface(nb, device, "mgmt0", "out-of-band management")
        mgmt_addr = upsert_address(nb, mgmt_iface, mgmt_ip)
        if not device.primary_ip4 or device.primary_ip4.id != mgmt_addr.id:
            device.update({"primary_ip4": mgmt_addr.id})
            print(f"    * primary_ip4 -> {mgmt_ip}")

        # Data-plane point-to-point links.
        for iface_name, address, description in links:
            iface = upsert_interface(nb, device, iface_name, description)
            upsert_address(nb, iface, address)

    print("--- done ---")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
