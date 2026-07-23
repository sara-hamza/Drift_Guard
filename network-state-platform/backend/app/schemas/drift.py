"""Pydantic schemas for the drift API."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import DriftStatus, Severity


class DriftDeviceOut(BaseModel):
    """The device a drift event belongs to, inlined for the dashboard."""

    id: int
    name: str
    site: str | None = None


class DriftEventOut(BaseModel):
    """A single intended-vs-actual difference."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    device: DriftDeviceOut
    category: str
    object_key: str
    field: str
    expected: str | None = None
    actual: str | None = None
    severity: Severity
    status: DriftStatus
    reason: str | None = None
    first_detected: datetime | None = None
    last_seen: datetime | None = None
    resolved_at: datetime | None = None


class DriftListOut(BaseModel):
    """A page of drift events plus the total matching the filters."""

    count: int
    results: list[DriftEventOut]


class DriftPatch(BaseModel):
    """Operator action on a drift event: acknowledge or resolve it."""

    status: DriftStatus = Field(description="New status: ack or resolved")


class DriftSummaryOut(BaseModel):
    """Per-device drift counts backing the dashboard's device list."""

    device_id: int
    device_name: str
    open_count: int
    ack_count: int
    resolved_count: int
    highest_severity: Severity | None = None


class CanonicalStateOut(BaseModel):
    """A device's canonical state (intended or actual), keyed by section."""

    device_id: int
    device_name: str
    generated_at: datetime | None = None
    sections: dict[str, dict]
