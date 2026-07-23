"""Actual state (configs from Oxidized + parsed canonical) and intended canonical."""

from datetime import datetime

from sqlalchemy import ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, TZDateTime


class Config(Base, TimestampMixin):
    """One collected raw configuration version (from Oxidized / Git)."""

    __tablename__ = "configs"
    __table_args__ = (Index("ix_configs_device_collected", "device_id", "collected_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    collected_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())
    git_commit: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(50), default="oxidized")
    config_text: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    backup_status: Mapped[str | None] = mapped_column(String(50))


class ConfigHistory(Base, TimestampMixin):
    """Mirror of Oxidized Git commit log for a device."""

    __tablename__ = "config_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    git_commit: Mapped[str] = mapped_column(String(64))
    committed_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    author: Mapped[str | None] = mapped_column(String(200))
    message: Mapped[str | None] = mapped_column(Text)
    diff_summary: Mapped[str | None] = mapped_column(Text)


class ParsedState(Base, TimestampMixin):
    """ACTUAL canonical state — parser-engine output, one row per section."""

    __tablename__ = "parsed_state"
    __table_args__ = (Index("ix_parsed_state_data", "data", postgresql_using="gin"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    config_id: Mapped[int | None] = mapped_column(ForeignKey("configs.id"))
    section: Mapped[str] = mapped_column(String(50), index=True)  # interfaces, bgp, ntp, ...
    data: Mapped[dict] = mapped_column(JSONB)
    parsed_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())


class IntendedState(Base, TimestampMixin):
    """INTENDED canonical state — built from the NetBox cache, same schema as ParsedState."""

    __tablename__ = "intended_state"
    __table_args__ = (Index("ix_intended_state_data", "data", postgresql_using="gin"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    section: Mapped[str] = mapped_column(String(50), index=True)
    data: Mapped[dict] = mapped_column(JSONB)
    generated_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())
