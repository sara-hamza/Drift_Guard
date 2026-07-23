"""Import all models so Base.metadata is fully populated for Alembic autogenerate."""

from app.models.drift import CompliancePolicy, ComplianceResult, DriftEvent
from app.models.inventory import (
    VLAN,
    VRF,
    Device,
    DeviceRole,
    Interface,
    IPAddress,
    Platform,
    Site,
)
from app.models.ops import SyncRun
from app.models.security import AuditLog, Role, User, user_roles
from app.models.state import Config, ConfigHistory, IntendedState, ParsedState

__all__ = [
    "VLAN",
    "VRF",
    "AuditLog",
    "CompliancePolicy",
    "ComplianceResult",
    "Config",
    "ConfigHistory",
    "Device",
    "DeviceRole",
    "DriftEvent",
    "IPAddress",
    "IntendedState",
    "Interface",
    "ParsedState",
    "Platform",
    "Role",
    "Site",
    "SyncRun",
    "User",
    "user_roles",
]
