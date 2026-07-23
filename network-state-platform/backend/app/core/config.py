"""Central configuration.

All settings load from environment variables (12-factor). Never hardcode
secrets — they come from the environment / .env (dev) or a secrets manager (prod).
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- App ---
    app_name: str = "Network State Management Platform"
    environment: str = Field(default="development")
    log_level: str = Field(default="INFO")
    api_v1_prefix: str = "/api/v1"

    # --- Database ---
    database_url: str = Field(
        default="postgresql+asyncpg://nsmp:nsmp@postgres:5432/nsmp",
        description="Async SQLAlchemy DSN",
    )

    # --- Redis / Celery ---
    redis_url: str = Field(default="redis://redis:6379/0")
    celery_broker_url: str = Field(default="redis://redis:6379/1")
    celery_result_backend: str = Field(default="redis://redis:6379/2")

    # --- Auth (local JWT for M1; OIDC swap-in later) ---
    secret_key: str = Field(default="CHANGE_ME", description="JWT signing key")
    access_token_expire_minutes: int = 60
    jwt_algorithm: str = "HS256"
    initial_admin_username: str = Field(
        default="admin", description="Username of the account seeded on first run"
    )
    initial_admin_password: str = Field(
        default="",
        description=(
            "Password for the first-run admin account. Used only when the database has "
            "no users at all; it never resets an existing account. Leave unset after "
            "the first boot."
        ),
    )

    # --- NetBox (intended state) — token must be READ-ONLY in production ---
    netbox_url: str = Field(default="http://host.docker.internal:8000")
    netbox_token: str = Field(default="")
    netbox_verify_ssl: bool = False

    # --- Oxidized / Git (actual state) ---
    oxidized_git_url: str = Field(
        default="", description="Git URL or local path of Oxidized config repo"
    )
    oxidized_git_branch: str = Field(default="master")
    oxidized_work_dir: str = Field(
        default="/data/oxidized-cache",
        description="Local working copy the reader clones/pulls into (read-only consumer)",
    )
    oxidized_history_limit: int = Field(
        default=100, description="Max commits per device pulled into config_history"
    )

    # --- Drift engine ---
    drift_include_mgmt_only: bool = Field(
        default=False,
        description=(
            "Compare NetBox interfaces flagged mgmt_only. Off by default: out-of-band "
            "management ports are typically DHCP-assigned, so NetBox holds the observed "
            "lease while the device config has no static address — a guaranteed false "
            "positive. Enable where management addressing is statically configured."
        ),
    )

    # --- Batfish (multi-vendor parser, added at Step 5) ---
    batfish_host: str = Field(default="batfish")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
