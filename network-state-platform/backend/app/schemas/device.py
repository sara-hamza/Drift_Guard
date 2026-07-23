"""Pydantic schemas for device + configuration endpoints."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class DeviceOut(BaseModel):
    """Summary view of a device from the inventory cache."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    netbox_id: int
    name: str
    status: str | None = None
    primary_ip: str | None = None
    model: str | None = None
    site: str | None = None
    role: str | None = None
    platform: str | None = None
    last_synced_at: datetime | None = None


class ConfigOut(BaseModel):
    """A stored raw configuration version (from Oxidized), including the text."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    device_id: int
    git_commit: str | None = None
    source: str
    sha256: str | None = None
    backup_status: str | None = None
    collected_at: datetime | None = None
    config_text: str | None = None


class ConfigHistoryOut(BaseModel):
    """One commit from the device's Oxidized backup history."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    device_id: int
    git_commit: str
    committed_at: datetime | None = None
    author: str | None = None
    message: str | None = None
    diff_summary: str | None = None


class ConfigDiffOut(BaseModel):
    """Unified diff of a device's config between two Oxidized commits."""

    device_id: int
    device_name: str
    from_commit: str
    to_commit: str
    diff: str
