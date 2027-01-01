"""Application settings loaded from the environment."""

from functools import cache
from importlib.metadata import version
from ipaddress import ip_address
from pathlib import Path
from re import fullmatch
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "testing", "production"]


def get_package_version() -> str:
    """Read the installed LedgerBench version without loading settings."""
    return version("ledgerbench")


class Settings(BaseSettings):
    """Configuration shared by the application and its HTTP routes."""

    model_config = SettingsConfigDict(env_prefix="LEDGERBENCH_")

    app_name: str = "LedgerBench"
    service_name: str = "ledgerbench"
    app_version: str = Field(default_factory=get_package_version)
    environment: Environment = "development"
    api_v1_prefix: str = "/api/v1"
    scenario_root: Path | None = None

    @field_validator("scenario_root")
    @classmethod
    def validate_scenario_root(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("expected an absolute scenario root")
        return value


@cache
def get_settings() -> Settings:
    """Load and cache the process configuration."""
    return Settings()


class DatabaseSettings(BaseSettings):
    """PostgreSQL connection settings shared by the application and Alembic."""

    model_config = SettingsConfigDict(
        env_prefix="POSTGRES_",
        env_file=Path(__file__).resolve().parents[4] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    host: str = "127.0.0.1"
    port: int = Field(default=5433, ge=1, le=65535)
    db: str = "ledgerbench"
    user: str = "ledgerbench"
    password: SecretStr = Field(min_length=1)

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        try:
            ip_address(value)
        except ValueError:
            domain = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
            if len(value) > 253 or not fullmatch(rf"{domain}(?:\.{domain})*\.?", value):
                raise ValueError("expected an IP address or hostname") from None
        return value

    @field_validator("db", "user")
    @classmethod
    def validate_identifier(cls, value: str) -> str:
        if not value.strip() or "\x00" in value or len(value.encode("utf-8")) > 63:
            raise ValueError("expected a nonblank PostgreSQL identifier of at most 63 bytes")
        return value


def load_database_settings() -> DatabaseSettings:
    """Load database settings and expose only field names on validation failure."""
    try:
        return DatabaseSettings()
    except ValidationError as error:
        fields = ", ".join(
            f"POSTGRES_{item['loc'][0].upper()}"
            for item in error.errors(include_input=False, include_context=False)
        )
        raise RuntimeError(
            f"Missing or invalid database settings: {fields}. "
            "Check the repository root .env file or process environment."
        ) from None
