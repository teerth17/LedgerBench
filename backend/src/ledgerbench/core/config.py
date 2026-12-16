"""Application settings loaded from the environment."""

from functools import cache
from importlib.metadata import version
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "testing", "production"]


class Settings(BaseSettings):
    """Configuration shared by the application and its HTTP routes."""

    model_config = SettingsConfigDict(env_prefix="LEDGERBENCH_")

    app_name: str = "LedgerBench"
    service_name: str = "ledgerbench"
    app_version: str = Field(default_factory=lambda: version("ledgerbench"))
    environment: Environment = "development"
    api_v1_prefix: str = "/api/v1"


@cache
def get_settings() -> Settings:
    """Load and cache the process configuration."""
    return Settings()
