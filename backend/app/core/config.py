from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "colorreality"
    postgres_user: str = "colorreality"
    postgres_password: SecretStr = Field(min_length=1)


class Settings(DatabaseSettings):
    app_env: Literal["development", "production"] = "production"
    auth_jwt_secret: SecretStr = Field(min_length=32)
    blob_root: Path


class TelegramSettings(DatabaseSettings):
    blob_root: Path
    smart_mask_dir: Path | None = None
    smart_mask_backend: Literal["slimsam", "sam-vit-b"] = "slimsam"
    lighting_previews_enabled: bool = True
    light_model_dir: Path | None = None
    light_model_device: Literal["cuda", "cpu"] = "cuda"
    brush_public_url: str | None = None
    brush_secret: SecretStr | None = Field(default=None, min_length=32)
    brush_port: int = Field(default=8765, ge=1024, le=65535)
    mini_app_public_url: str | None = None
    mini_app_port: int = Field(default=8766, ge=1024, le=65535)
