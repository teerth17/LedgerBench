"""Settings loaded only when the OpenRouter adapter is selected."""

from pathlib import Path
from re import fullmatch

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class OpenRouterSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OPENROUTER_",
        env_file=Path(__file__).resolve().parents[4] / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    api_key: SecretStr = Field(exclude=True, repr=False)
    model: str = Field(min_length=3, max_length=200)
    timeout_seconds: float = Field(default=30.0, gt=0, le=600)
    max_output_tokens: int = Field(default=512, ge=1, le=131_072)

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, key: SecretStr) -> SecretStr:
        if not fullmatch(r"[!-~]+", key.get_secret_value()):
            raise ValueError("Expected a nonblank OpenRouter API key")
        return key

    @field_validator("model")
    @classmethod
    def validate_model(cls, model: str) -> str:
        if model.lower().startswith("openrouter/") or not fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9_.-]*/[a-zA-Z0-9][a-zA-Z0-9_.-]*(?::free)?", model
        ):
            raise ValueError("Select a concrete OpenRouter model ID with an optional :free suffix")
        return model
