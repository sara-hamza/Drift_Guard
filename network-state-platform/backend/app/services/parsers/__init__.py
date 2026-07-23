"""Parser plugins — raw vendor configuration to canonical state.

Importing this package registers every bundled plugin, so `get_parser()` resolves
without the caller knowing which vendors exist.
"""

from app.services.parsers.base import (
    SECTION_INTERFACES,
    SECTION_SYSTEM,
    BaseParser,
    CanonicalState,
    ParserError,
    get_parser,
    register,
    supported_keys,
)
from app.services.parsers.srlinux import SrLinuxParser

__all__ = [
    "SECTION_INTERFACES",
    "SECTION_SYSTEM",
    "BaseParser",
    "CanonicalState",
    "ParserError",
    "SrLinuxParser",
    "get_parser",
    "register",
    "supported_keys",
]
