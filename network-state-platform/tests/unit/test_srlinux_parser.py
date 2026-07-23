"""Unit tests for the SR Linux parser plugin (Phase 4 DoD).

Sample configuration in, expected canonical JSON out — for both shapes an Oxidized
backup of SR Linux can take (JSON and the native curly-brace tree), with no database,
network, or running device involved.

The samples mirror the drift-lab's intended design: `ethernet-1/1` is the 10.0.12.0/30
link to r2 and `ethernet-1/2` the 10.0.13.0/30 link to r3.
"""

import sys
from pathlib import Path

import pytest

# Make `app...` importable when running pytest from the repo root.
BACKEND = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services.parsers import (  # noqa: E402
    SECTION_INTERFACES,
    SECTION_SYSTEM,
    ParserError,
    get_parser,
    supported_keys,
)

R1_JSON = """
{
  "interface": [
    {
      "name": "ethernet-1/1",
      "description": "to-r2",
      "admin-state": "enable",
      "subinterface": [
        {
          "index": 0,
          "admin-state": "enable",
          "ipv4": {"admin-state": "enable", "address": [{"ip-prefix": "10.0.12.1/30"}]}
        }
      ]
    },
    {
      "name": "ethernet-1/2",
      "description": "to-r3",
      "admin-state": "disable",
      "subinterface": [
        {
          "index": 0,
          "vlan": {"encap": {"single-tagged": {"vlan-id": 100}}},
          "ipv4": {"address": [{"ip-prefix": "10.0.13.2/30"}]}
        }
      ]
    },
    {"name": "mgmt0", "admin-state": "enable"}
  ],
  "system": {"name": {"host-name": "r1"}},
  "network-instance": [
    {"name": "default", "interface": [{"name": "ethernet-1/1.0"}, {"name": "ethernet-1/2.0"}]},
    {"name": "mgmt", "interface": [{"name": "mgmt0.0"}]}
  ]
}
"""

R1_NATIVE = """
    interface ethernet-1/1 {
        description "to-r2"
        admin-state enable
        subinterface 0 {
            admin-state enable
            ipv4 {
                admin-state enable
                address 10.0.12.1/30 {
                }
            }
        }
    }
    interface ethernet-1/2 {
        description "to-r3"
        admin-state disable
        subinterface 0 {
            vlan {
                encap {
                    single-tagged {
                        vlan-id 100
                    }
                }
            }
            ipv4 {
                address 10.0.13.2/30 {
                }
            }
        }
    }
    interface mgmt0 {
        admin-state enable
    }
    system {
        name {
            host-name r1
        }
    }
    network-instance default {
        interface ethernet-1/1.0 {
        }
        interface ethernet-1/2.0 {
        }
    }
    network-instance mgmt {
        interface mgmt0.0 {
        }
    }
"""

EXPECTED = {
    SECTION_SYSTEM: {"hostname": "r1"},
    SECTION_INTERFACES: {
        "ethernet-1/1": {
            "admin": "up",
            "description": "to-r2",
            "ipv4": ["10.0.12.1/30"],
            "vlan": None,
            "vrf": "default",
        },
        "ethernet-1/2": {
            "admin": "down",
            "description": "to-r3",
            "ipv4": ["10.0.13.2/30"],
            "vlan": 100,
            "vrf": "default",
        },
        "mgmt0": {
            "admin": "up",
            "description": None,
            "ipv4": [],
            "vlan": None,
            "vrf": "mgmt",
        },
    },
}


@pytest.fixture()
def parser():
    return get_parser("srlinux")


def test_srlinux_is_registered(parser):
    assert parser is not None
    assert "srlinux" in supported_keys()


def test_parser_key_lookup_is_case_insensitive():
    assert get_parser("SRLinux") is not None


def test_unknown_platform_has_no_parser():
    assert get_parser("mikrotik") is None
    assert get_parser(None) is None


def test_json_config_produces_expected_canonical_state(parser):
    assert parser.parse(R1_JSON) == EXPECTED


def test_native_config_produces_expected_canonical_state(parser):
    """The native tree must yield exactly the same canonical state as the JSON form."""
    assert parser.parse(R1_NATIVE) == EXPECTED


def test_both_formats_agree(parser):
    assert parser.parse(R1_JSON) == parser.parse(R1_NATIVE)


def test_multiline_banner_does_not_corrupt_structure(parser):
    """A `login-banner` holding brace-like ASCII art must not be read as structure.

    This is the native-format counterpart of the capture bug that truncated the
    Oxidized backups — here the risk is the *parser* mistaking banner art for blocks.
    """
    config = """
    system {
        banner {
            login-banner "................................
    interface ethernet-9/9 {
    }
    ................................"
        }
        name {
            host-name r1
        }
    }
    interface ethernet-1/1 {
        admin-state enable
    }
    """
    result = parser.parse(config)
    assert result[SECTION_SYSTEM]["hostname"] == "r1"
    # The interface named inside the banner text must not appear as a real interface.
    assert set(result[SECTION_INTERFACES]) == {"ethernet-1/1"}


def test_interface_with_multiple_addresses_is_sorted(parser):
    config = """
    {"interface": [{"name": "ethernet-1/1", "admin-state": "enable",
      "subinterface": [{"index": 0, "ipv4": {"address": [
         {"ip-prefix": "10.0.12.9/30"}, {"ip-prefix": "10.0.12.1/30"}]}}]}]}
    """
    assert parser.parse(config)[SECTION_INTERFACES]["ethernet-1/1"]["ipv4"] == [
        "10.0.12.1/30",
        "10.0.12.9/30",
    ]


def test_absent_admin_state_is_none_not_assumed(parser):
    """An unset value stays None so it is never mistaken for a match during diffing."""
    config = '{"interface": [{"name": "ethernet-1/1"}]}'
    assert parser.parse(config)[SECTION_INTERFACES]["ethernet-1/1"]["admin"] is None


def test_empty_config_is_rejected(parser):
    with pytest.raises(ParserError):
        parser.parse("   ")


def test_malformed_json_is_rejected(parser):
    with pytest.raises(ParserError):
        parser.parse('{"interface": [')


def test_truncated_native_config_does_not_raise(parser):
    """Historical captures lost their head; parsing must degrade, not explode."""
    truncated = """
            }
        }
        name {
            host-name r1
        }
    }
    """
    assert parser.parse(truncated)[SECTION_SYSTEM]["hostname"] == "r1"
