"""Nokia SR Linux parser plugin.

Handles both shapes an Oxidized backup of SR Linux can take:

* **JSON** (`info from running | as json`) — what the lab's Oxidized model captures
  today, and the preferred form. Unambiguous, and immune to the banner-stripping bug
  that silently truncated the native-format captures (see `oxidized/config/model/srlinux.rb`).
* **Native curly-brace tree** (`info from running`) — still present in older commits in
  the Git history, so `/devices/{id}/config/history` and any re-parse of an archived
  version must keep working.

The format is auto-detected, so callers never choose.
"""

from __future__ import annotations

import json
import logging

from app.services.parsers.base import (
    SECTION_INTERFACES,
    SECTION_SYSTEM,
    BaseParser,
    CanonicalState,
    ParserError,
    register,
)
from app.services.parsers.tree import Node, parse_config

logger = logging.getLogger("nsmp.parser.srlinux")

#: SR Linux writes the enable/disable notion as `admin-state`.
_ENABLE = "enable"


def _subinterface_key(interface_name: str, index) -> str:
    """SR Linux binds subinterfaces to a network-instance as `ethernet-1/1.0`."""
    return f"{interface_name}.{index}"


def _vrf_map(bindings: list[tuple[str, str]]) -> dict[str, str]:
    """Index network-instance bindings for VRF lookup.

    `bindings` is a list of (network_instance_name, member_name) pairs, where a member
    is a subinterface such as `ethernet-1/1.0`. The result is keyed by both the full
    subinterface name *and* the parent interface name, because an interface can be
    bound to a network-instance without declaring the subinterface under `interface`
    (SR Linux allows the binding to stand alone). Keying on the base name too means
    such an interface still resolves its VRF instead of silently reporting None.

    The first binding wins, matching configuration order.
    """
    mapping: dict[str, str] = {}
    for ni_name, member in bindings:
        mapping.setdefault(member, ni_name)
        base = member.rsplit(".", 1)[0]
        mapping.setdefault(base, ni_name)
    return mapping


class SrLinuxParser(BaseParser):
    """Parses SR Linux running configuration into canonical state."""

    key = "srlinux"

    def parse(self, config_text: str) -> CanonicalState:
        text = (config_text or "").strip()
        if not text:
            raise ParserError("empty configuration")
        if text.startswith("{") or text.startswith("["):
            try:
                return self._parse_json(json.loads(text))
            except json.JSONDecodeError as exc:
                raise ParserError(f"invalid SR Linux JSON config: {exc}") from exc
        return self._parse_native(parse_config(text))

    # ------------------------------------------------------------------ #
    # JSON form
    # ------------------------------------------------------------------ #
    def _parse_json(self, doc: dict) -> CanonicalState:
        if not isinstance(doc, dict):
            raise ParserError("SR Linux JSON config must be an object")

        vrf_by_subinterface = self._json_vrf_map(doc)

        interfaces: dict[str, dict] = {}
        for iface in doc.get("interface") or []:
            name = iface.get("name")
            if not name:
                continue
            ipv4: list[str] = []
            vlan: int | None = None
            vrf: str | None = None

            for sub in iface.get("subinterface") or []:
                index = sub.get("index", 0)
                for addr in (sub.get("ipv4") or {}).get("address") or []:
                    prefix = addr.get("ip-prefix")
                    if prefix:
                        ipv4.append(prefix)
                vlan = vlan if vlan is not None else self._json_vlan(sub)
                vrf = vrf or vrf_by_subinterface.get(_subinterface_key(name, index))

            # Fall back to the interface-level binding for interfaces that declare no
            # subinterface of their own.
            vrf = vrf or vrf_by_subinterface.get(name)

            interfaces[name] = {
                "admin": self.admin_state(
                    iface.get("admin-state") == _ENABLE if "admin-state" in iface else None
                ),
                "description": iface.get("description"),
                "ipv4": sorted(ipv4),
                "vlan": vlan,
                "vrf": vrf,
            }

        return {
            SECTION_SYSTEM: {"hostname": self._json_hostname(doc)},
            SECTION_INTERFACES: interfaces,
        }

    @staticmethod
    def _json_hostname(doc: dict) -> str | None:
        return ((doc.get("system") or {}).get("name") or {}).get("host-name")

    @staticmethod
    def _json_vlan(sub: dict) -> int | None:
        """Read `subinterface.vlan.encap.single-tagged.vlan-id`, when tagged."""
        tagged = ((sub.get("vlan") or {}).get("encap") or {}).get("single-tagged") or {}
        vlan_id = tagged.get("vlan-id")
        return int(vlan_id) if vlan_id is not None else None

    @staticmethod
    def _json_vrf_map(doc: dict) -> dict[str, str]:
        """Map each bound subinterface (`ethernet-1/1.0`) to its network-instance name."""
        bindings: list[tuple[str, str]] = []
        for ni in doc.get("network-instance") or []:
            ni_name = ni.get("name")
            if not ni_name:
                continue
            for member in ni.get("interface") or []:
                member_name = member.get("name")
                if member_name:
                    bindings.append((ni_name, member_name))
        return _vrf_map(bindings)

    # ------------------------------------------------------------------ #
    # Native curly-brace form
    # ------------------------------------------------------------------ #
    def _parse_native(self, root: Node) -> CanonicalState:
        vrf_by_subinterface = self._native_vrf_map(root)

        interfaces: dict[str, dict] = {}
        for iface in root.blocks("interface"):
            name = iface.name
            if not name:
                continue
            ipv4: list[str] = []
            vlan: int | None = None
            vrf: str | None = None

            for sub in iface.blocks("subinterface"):
                index = sub.name if sub.name is not None else "0"
                ipv4_block = sub.block("ipv4")
                if ipv4_block is not None:
                    # Each address is its own block: `address 10.0.12.1/30 { }`.
                    ipv4.extend(a.name for a in ipv4_block.blocks("address") if a.name)
                vlan = vlan if vlan is not None else self._native_vlan(sub)
                vrf = vrf or vrf_by_subinterface.get(_subinterface_key(name, index))

            vrf = vrf or vrf_by_subinterface.get(name)

            admin_leaf = iface.leaf_str("admin-state")
            interfaces[name] = {
                "admin": self.admin_state(admin_leaf == _ENABLE if admin_leaf else None),
                "description": iface.leaf_str("description"),
                "ipv4": sorted(ipv4),
                "vlan": vlan,
                "vrf": vrf,
            }

        return {
            SECTION_SYSTEM: {"hostname": self._native_hostname(root)},
            SECTION_INTERFACES: interfaces,
        }

    @staticmethod
    def _native_hostname(root: Node) -> str | None:
        name_block = root.path("system", "name")
        if name_block is not None:
            return name_block.leaf_str("host-name")
        # A truncated capture can lose the enclosing `system {`, leaving the `name`
        # block stranded at the root. Recover it rather than reporting no hostname,
        # which would otherwise read as drift against NetBox.
        for node in root.walk():
            if node.keyword == "name" and "host-name" in node.leaves:
                return node.leaf_str("host-name")
        return None

    @staticmethod
    def _native_vlan(sub: Node) -> int | None:
        tagged = sub.path("vlan", "encap", "single-tagged")
        vlan_id = tagged.leaf_str("vlan-id") if tagged else None
        try:
            return int(vlan_id) if vlan_id else None
        except ValueError:
            return None

    @staticmethod
    def _native_vrf_map(root: Node) -> dict[str, str]:
        bindings: list[tuple[str, str]] = []
        for ni in root.blocks("network-instance"):
            if not ni.name:
                continue
            for member in ni.blocks("interface"):
                if member.name:
                    bindings.append((ni.name, member.name))
        return _vrf_map(bindings)


register(SrLinuxParser())
