"""Operational bookkeeping — sync/job runs."""

from datetime import datetime

from sqlalchemy import Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, TZDateTime
from app.models.enums import RunStatus, SyncType


class SyncRun(Base, TimestampMixin):
    """One execution of a background job (netbox sync, oxidized read, drift, ...)."""

    __tablename__ = "sync_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[SyncType] = mapped_column(index=True)
    started_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    status: Mapped[RunStatus] = mapped_column(default=RunStatus.running, index=True)
    stats: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
