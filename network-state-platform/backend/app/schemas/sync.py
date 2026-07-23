"""Pydantic schemas for the sync API."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.enums import RunStatus, SyncType


class SyncRequest(BaseModel):
    type: str = "netbox"  # netbox | all (more types added in later steps)


class SyncTriggerResponse(BaseModel):
    dispatched: str
    task_id: str


class SyncRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    type: SyncType
    status: RunStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    stats: dict | None = None
    error: str | None = None
