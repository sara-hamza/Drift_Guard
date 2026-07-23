"""Inventory cache — a local mirror of NetBox intended-state objects."""

from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, TZDateTime


class Site(Base, TimestampMixin):
    __tablename__ = "sites"
    id: Mapped[int] = mapped_column(primary_key=True)
    netbox_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(200), index=True)
    status: Mapped[str | None] = mapped_column(String(50))

    devices: Mapped[list["Device"]] = relationship(back_populates="site")


class DeviceRole(Base, TimestampMixin):
    __tablename__ = "device_roles"
    id: Mapped[int] = mapped_column(primary_key=True)
    netbox_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(200), index=True)

    devices: Mapped[list["Device"]] = relationship(back_populates="role")


class Platform(Base, TimestampMixin):
    __tablename__ = "platforms"
    id: Mapped[int] = mapped_column(primary_key=True)
    netbox_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(200), index=True)
    napalm_driver: Mapped[str | None] = mapped_column(String(100))
    # Routes a device's config to the correct parser plugin (e.g. "srlinux", "junos").
    parser_key: Mapped[str | None] = mapped_column(String(100))

    devices: Mapped[list["Device"]] = relationship(back_populates="platform")


class Device(Base, TimestampMixin):
    __tablename__ = "devices"
    id: Mapped[int] = mapped_column(primary_key=True)
    netbox_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"))
    role_id: Mapped[int | None] = mapped_column(ForeignKey("device_roles.id"))
    platform_id: Mapped[int | None] = mapped_column(ForeignKey("platforms.id"))
    primary_ip: Mapped[str | None] = mapped_column(String(50))  # "172.20.20.3/24"
    status: Mapped[str | None] = mapped_column(String(50))
    serial: Mapped[str | None] = mapped_column(String(100))
    model: Mapped[str | None] = mapped_column(String(200))
    last_synced_at: Mapped[datetime | None] = mapped_column(TZDateTime)

    site: Mapped["Site"] = relationship(back_populates="devices")
    role: Mapped["DeviceRole"] = relationship(back_populates="devices")
    platform: Mapped["Platform"] = relationship(back_populates="devices")
    interfaces: Mapped[list["Interface"]] = relationship(
        back_populates="device", cascade="all, delete-orphan"
    )


class Interface(Base, TimestampMixin):
    __tablename__ = "interfaces"
    __table_args__ = (UniqueConstraint("device_id", "name", name="uq_interface_device_name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    netbox_id: Mapped[int | None] = mapped_column(Integer, index=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str | None] = mapped_column(String(100))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    description: Mapped[str | None] = mapped_column(String(500))
    mgmt_only: Mapped[bool] = mapped_column(Boolean, default=False)

    device: Mapped["Device"] = relationship(back_populates="interfaces")


class IPAddress(Base, TimestampMixin):
    __tablename__ = "ip_addresses"
    id: Mapped[int] = mapped_column(primary_key=True)
    netbox_id: Mapped[int | None] = mapped_column(Integer, index=True)
    address: Mapped[str] = mapped_column(String(50), index=True)  # CIDR string
    interface_id: Mapped[int | None] = mapped_column(ForeignKey("interfaces.id"))
    vrf_id: Mapped[int | None] = mapped_column(ForeignKey("vrfs.id"))
    status: Mapped[str | None] = mapped_column(String(50))


class VLAN(Base, TimestampMixin):
    __tablename__ = "vlans"
    id: Mapped[int] = mapped_column(primary_key=True)
    netbox_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    vid: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"))
    status: Mapped[str | None] = mapped_column(String(50))


class VRF(Base, TimestampMixin):
    __tablename__ = "vrfs"
    id: Mapped[int] = mapped_column(primary_key=True)
    netbox_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    rd: Mapped[str | None] = mapped_column(String(100))
