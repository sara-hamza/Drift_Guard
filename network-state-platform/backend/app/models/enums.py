"""Enumerated types shared across models (stored as native PostgreSQL enums)."""

import enum


class Severity(str, enum.Enum):
    info = "info"
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class DriftStatus(str, enum.Enum):
    open = "open"
    ack = "ack"
    resolved = "resolved"


class ComplianceStatus(str, enum.Enum):
    passed = "pass"  # 'pass' is a Python keyword; value stays "pass"
    fail = "fail"
    error = "error"


class PolicyCategory(str, enum.Enum):
    security = "security"
    operational = "operational"


class SyncType(str, enum.Enum):
    netbox = "netbox"
    oxidized = "oxidized"
    parse = "parse"
    drift = "drift"
    compliance = "compliance"
    all = "all"


class RunStatus(str, enum.Enum):
    running = "running"
    success = "success"
    failed = "failed"
