"""Pydantic schemas for authentication and user administration."""

from pydantic import BaseModel, ConfigDict, Field


class Token(BaseModel):
    """OAuth2 bearer token response."""

    access_token: str
    token_type: str = "bearer"  # noqa: S105 — OAuth2 field name, not a secret
    expires_in: int = Field(description="Token lifetime in seconds")


class UserOut(BaseModel):
    """A user account and its roles."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    email: str | None = None
    is_active: bool
    roles: list[str]


class UserCreate(BaseModel):
    """Create a local user. Admin only."""

    username: str = Field(min_length=1, max_length=150)
    password: str = Field(min_length=8, max_length=128)
    email: str | None = None
    roles: list[str] = Field(default_factory=lambda: ["viewer"])


class UserUpdate(BaseModel):
    """Update a user's password, roles, or active state. Admin only."""

    password: str | None = Field(default=None, min_length=8, max_length=128)
    email: str | None = None
    roles: list[str] | None = None
    is_active: bool | None = None
