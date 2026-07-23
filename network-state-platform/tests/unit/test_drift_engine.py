"""Unit tests for the drift diff (Phase 5).

`diff_canonical` is pure — two canonical trees in, findings out — so the product's
core logic is testable without a database, NetBox, or a running device.
"""

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.models.enums import Severity  # noqa: E402
from app.services.drift_engine import (  # noqa: E402
    CATEGORY_INTERFACE,
    CATEGORY_SYSTEM,
    diff_canonical,
)
from app.services.parsers import SECTION_INTERFACES, SECTION_SYSTEM  # noqa: E402


def state(hostname="r1", interfaces=None):
    """Build a canonical state tree for a test."""
    return {
        SECTION_SYSTEM: {"hostname": hostname},
        SECTION_INTERFACES: interfaces if interfaces is not None else {},
    }


def iface(admin="up", description="to-r2", ipv4=("10.0.12.1/30",), vlan=None, vrf=None):
    return {
        "admin": admin,
        "description": description,
        "ipv4": list(ipv4),
        "vlan": vlan,
        "vrf": vrf,
    }


def by_field(findings):
    return {(f.object_key, f.field): f for f in findings}


def test_identical_state_produces_no_drift():
    intended = state(interfaces={"ethernet-1/1": iface()})
    actual = state(interfaces={"ethernet-1/1": iface(vrf="default")})
    # `vrf` is unset on the intended side, so it must not be reported.
    assert diff_canonical(intended, actual) == []


def test_interface_ip_mismatch_is_high_severity():
    """Phase 5 DoD: changing an interface IP produces a HIGH drift event."""
    intended = state(interfaces={"ethernet-1/1": iface(ipv4=["10.0.12.1/30"])})
    actual = state(interfaces={"ethernet-1/1": iface(ipv4=["10.0.12.9/30"])})

    findings = diff_canonical(intended, actual)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.category == CATEGORY_INTERFACE
    assert finding.object_key == "ethernet-1/1"
    assert finding.field == "ipv4"
    assert finding.expected == "10.0.12.1/30"
    assert finding.actual == "10.0.12.9/30"
    assert finding.severity == Severity.high
    assert finding.reason == "Address mismatch from intended design"


def test_admin_state_mismatch_is_high_severity():
    intended = state(interfaces={"ethernet-1/1": iface(admin="up")})
    actual = state(interfaces={"ethernet-1/1": iface(admin="down")})
    finding = by_field(diff_canonical(intended, actual))[("ethernet-1/1", "admin")]
    assert finding.severity == Severity.high


def test_description_mismatch_is_low_severity():
    intended = state(interfaces={"ethernet-1/1": iface(description="to-r2")})
    actual = state(interfaces={"ethernet-1/1": iface(description="to-nowhere")})
    finding = by_field(diff_canonical(intended, actual))[("ethernet-1/1", "description")]
    assert finding.severity == Severity.low


def test_hostname_mismatch_is_reported():
    findings = diff_canonical(state(hostname="r1"), state(hostname="wrong"))
    assert len(findings) == 1
    assert findings[0].category == CATEGORY_SYSTEM
    assert findings[0].field == "hostname"
    assert findings[0].severity == Severity.medium


def test_interface_missing_from_device_is_high_severity():
    intended = state(interfaces={"ethernet-1/1": iface()})
    findings = diff_canonical(intended, state(interfaces={}))
    assert len(findings) == 1
    assert findings[0].field == "presence"
    assert findings[0].expected == "present"
    assert findings[0].actual == "absent"
    assert findings[0].severity == Severity.high


def test_undocumented_interface_is_low_severity():
    """Configured on the device but absent from NetBox — worth surfacing, not critical."""
    actual = state(interfaces={"ethernet-1/9": iface()})
    findings = diff_canonical(state(interfaces={}), actual)
    assert len(findings) == 1
    assert findings[0].object_key == "ethernet-1/9"
    assert findings[0].field == "presence"
    assert findings[0].expected == "absent"
    assert findings[0].actual == "present"
    assert findings[0].severity == Severity.low


def test_missing_interface_reports_presence_only_not_every_field():
    """An absent interface is one finding, not one per field."""
    intended = state(interfaces={"ethernet-1/1": iface()})
    findings = diff_canonical(intended, state(interfaces={}))
    assert [f.field for f in findings] == ["presence"]


def test_unexpressed_intent_is_never_drift():
    """A None on the intended side means NetBox has no opinion — skip the field."""
    intended = state(interfaces={"ethernet-1/1": iface(description=None, vlan=None, vrf=None)})
    actual = state(interfaces={"ethernet-1/1": iface(description="anything", vlan=7, vrf="red")})
    assert diff_canonical(intended, actual) == []


def test_ip_comparison_is_order_insensitive():
    intended = state(interfaces={"ethernet-1/1": iface(ipv4=["10.0.0.1/30", "10.0.0.5/30"])})
    actual = state(interfaces={"ethernet-1/1": iface(ipv4=["10.0.0.5/30", "10.0.0.1/30"])})
    assert diff_canonical(intended, actual) == []


def test_missing_ip_on_device_is_reported_as_empty_not_none():
    """An interface configured with no address must read as empty, not 'unknown'."""
    intended = state(interfaces={"ethernet-1/1": iface(ipv4=["10.0.12.1/30"])})
    actual = state(interfaces={"ethernet-1/1": iface(ipv4=[])})
    finding = by_field(diff_canonical(intended, actual))[("ethernet-1/1", "ipv4")]
    assert finding.expected == "10.0.12.1/30"
    assert finding.actual == ""


def test_multiple_devices_worth_of_fields_are_all_reported():
    intended = state(
        interfaces={
            "ethernet-1/1": iface(admin="up", description="to-r2", ipv4=["10.0.12.1/30"]),
            "ethernet-1/2": iface(admin="up", description="to-r3", ipv4=["10.0.13.2/30"]),
        }
    )
    actual = state(
        interfaces={
            "ethernet-1/1": iface(admin="down", description="to-r2", ipv4=["10.0.12.9/30"]),
            "ethernet-1/2": iface(admin="up", description="to-r3", ipv4=["10.0.13.2/30"]),
        }
    )
    found = by_field(diff_canonical(intended, actual))
    assert set(found) == {("ethernet-1/1", "admin"), ("ethernet-1/1", "ipv4")}


def test_findings_are_hashable_and_have_stable_identity():
    """Identity drives the drift_events upsert key, so it must be stable."""
    intended = state(interfaces={"ethernet-1/1": iface(ipv4=["10.0.12.1/30"])})
    actual = state(interfaces={"ethernet-1/1": iface(ipv4=["10.0.12.9/30"])})
    first = diff_canonical(intended, actual)[0]
    second = diff_canonical(intended, actual)[0]
    assert first == second
    assert first.identity == (CATEGORY_INTERFACE, "ethernet-1/1", "ipv4")
    assert len({first, second}) == 1


@pytest.mark.parametrize("empty", [{}, {SECTION_SYSTEM: {}, SECTION_INTERFACES: {}}])
def test_empty_states_do_not_raise(empty):
    assert diff_canonical(empty, empty) == []


def test_ignored_interface_is_not_compared():
    intended = state(interfaces={"mgmt0": iface(ipv4=["172.20.20.2/24"])})
    actual = state(interfaces={"mgmt0": iface(ipv4=[])})
    assert diff_canonical(intended, actual, ignore_interfaces={"mgmt0"}) == []


def test_ignored_interface_is_not_reported_as_undocumented():
    """Excluding an interface from intent must not resurface it as an extra interface."""
    actual = state(interfaces={"mgmt0": iface()})
    assert diff_canonical(state(interfaces={}), actual, ignore_interfaces={"mgmt0"}) == []


def test_ignoring_one_interface_does_not_hide_others():
    intended = state(
        interfaces={
            "mgmt0": iface(ipv4=["172.20.20.2/24"]),
            "ethernet-1/1": iface(ipv4=["10.0.12.1/30"]),
        }
    )
    actual = state(
        interfaces={"mgmt0": iface(ipv4=[]), "ethernet-1/1": iface(ipv4=["10.0.12.9/30"])}
    )
    findings = diff_canonical(intended, actual, ignore_interfaces={"mgmt0"})
    assert [(f.object_key, f.field) for f in findings] == [("ethernet-1/1", "ipv4")]
