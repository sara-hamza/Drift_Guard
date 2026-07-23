"""Parser plugin interface and registry.

A parser turns one vendor's raw configuration text into the platform's **canonical
state** — a vendor-neutral, section-keyed dict that the drift-engine can diff against
the equally-canonical intended state built from NetBox.

Adding a vendor means adding a `BaseParser` subclass and registering it; the drift
engine never learns a vendor-specific fact.

Canonical contract
------------------
`parse()` returns `{section_name: section_data}`. Sections currently defined:

``system``
    ``{"hostname": str | None}``

``interfaces``
    ``{interface_name: {"admin": "up"|"down",
                        "description": str | None,
                        "ipv4": [cidr, ...],       # sorted
                        "vlan": int | None,
                        "vrf": str | None}}``

Absent values are `None` rather than omitted, so intended and actual always compare
field-for-field and a missing value is never mistaken for a matching one.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

# One canonical section (e.g. all interfaces) and a full parse result.
Section = dict
CanonicalState = dict[str, Section]

SECTION_SYSTEM = "system"
SECTION_INTERFACES = "interfaces"


class ParserError(Exception):
    """Raised when a configuration cannot be parsed into canonical state."""


class BaseParser(ABC):
    """Base class for every vendor parser plugin."""

    #: Matches `platforms.parser_key` in the inventory cache (set by netbox-sync).
    key: ClassVar[str] = ""

    @abstractmethod
    def parse(self, config_text: str) -> CanonicalState:
        """Convert raw configuration text into canonical sections."""

    @staticmethod
    def admin_state(enabled: bool | None) -> str | None:
        """Normalize a vendor's enable/disable notion to the canonical `up`/`down`."""
        if enabled is None:
            return None
        return "up" if enabled else "down"


_REGISTRY: dict[str, BaseParser] = {}


def register(parser: BaseParser) -> BaseParser:
    """Register a parser instance under its `key`."""
    if not parser.key:
        raise ValueError(f"{type(parser).__name__} must define a non-empty `key`")
    _REGISTRY[parser.key] = parser
    return parser


def get_parser(parser_key: str | None) -> BaseParser | None:
    """Look up a parser by platform key, or None when the platform is unsupported."""
    if not parser_key:
        return None
    return _REGISTRY.get(parser_key.lower())


def supported_keys() -> list[str]:
    """Sorted list of platform keys the parser-engine can handle."""
    return sorted(_REGISTRY)
