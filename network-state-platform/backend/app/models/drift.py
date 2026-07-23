"""Drift events + compliance policies/results — the product output."""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, TZDateTime
from app.models.enums import ComplianceStatus, DriftStatus, PolicyCategory, Severity

if TYPE_CHECKING:
    from app.models.inventory import Device


class DriftEvent(Base, TimestampMixin):
    """A single intended-vs-actual difference. Upserted on (device, category, object, field)."""

    __tablename__ = "drift_events"
    __table_args__ = (
        UniqueConstraint("device_id", "category", "object_key", "field", name="uq_drift_identity"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("sync_runs.id"))
    category: Mapped[str] = mapped_column(String(50), index=True)  # interface, bgp, ntp, ...
    object_key: Mapped[str] = mapped_column(String(200))  # e.g. "ethernet-1/1"
    field: Mapped[str] = mapped_column(String(100))  # e.g. "ipv4"
    expected: Mapped[str | None] = mapped_column(Text)
    actual: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[Severity] = mapped_column(default=Severity.medium, index=True)
    status: Mapped[DriftStatus] = mapped_column(default=DriftStatus.open, index=True)
    reason: Mapped[str | None] = mapped_column(Text)
    first_detected: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())
    last_seen: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(TZDateTime)

    # Lets the API serve device name/site alongside an event without a second query.
    device: Mapped["Device"] = relationship()


class CompliancePolicy(Base, TimestampMixin):
    __tablename__ = "compliance_policies"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    category: Mapped[PolicyCategory] = mapped_column(default=PolicyCategory.security)
    severity: Mapped[Severity] = mapped_column(default=Severity.medium)
    rule_type: Mapped[str] = mapped_column(String(50))  # e.g. "required_present"
    definition: Mapped[dict] = mapped_column(JSONB)
    enabled: Mapped[bool] = mapped_column(default=True)


class ComplianceResult(Base, TimestampMixin):
    __tablename__ = "compliance_results"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    policy_id: Mapped[int] = mapped_column(ForeignKey("compliance_policies.id"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("sync_runs.id"))
    status: Mapped[ComplianceStatus] = mapped_column(index=True)
    detail: Mapped[dict | None] = mapped_column(JSONB)
    evaluated_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())
