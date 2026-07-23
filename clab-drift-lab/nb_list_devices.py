#!/usr/bin/env python3
"""
List all NetBox devices (the 'intended state' source of truth).

Shows: hostname, platform, management IP, device role, site.
This is the inventory your Oxidized config and drift-detection tool will consume.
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

nb = pynetbox.api(NB_URL, token=NB_TOKEN)

print(f"{'HOSTNAME':8} {'PLATFORM':16} {'MGMT IP':18} {'ROLE':8} {'SITE'}")
print("-" * 62)

for dev in nb.dcim.devices.all():
    mgmt = str(dev.primary_ip4.address) if dev.primary_ip4 else "-"
    platform = dev.platform.name if dev.platform else "-"
    role = dev.role.name if dev.role else "-"
    site = dev.site.name if dev.site else "-"
    print(f"{dev.name:8} {platform:16} {mgmt:18} {role:8} {site}")
