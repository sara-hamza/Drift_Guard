"""Declarative base + shared mixins."""

from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

#: Every timestamp in the schema is timezone-aware.
#:
#: The services record UTC-aware datetimes (`datetime.now(timezone.utc)`) and Git commit
#: timestamps carry their own offset, so a naive column both loses that information and
#: makes asyncpg reject the value outright ("can't subtract offset-naive and
#: offset-aware datetimes"). Declaring it once here keeps every model consistent.
TZDateTime = DateTime(timezone=True)


class Base(DeclarativeBase):
    """Base class all ORM models inherit from."""


class TimestampMixin:
    """created_at / updated_at maintained by the database."""

    created_at: Mapped[datetime] = mapped_column(
        TZDateTime, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TZDateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
