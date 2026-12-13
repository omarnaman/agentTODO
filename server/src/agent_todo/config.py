"""Configuration: environment variables, then an optional TOML file, then defaults.

``DATABASE_URL`` (or ``DATABASE_URL_FILE``) has no prefix; every other setting uses
``AGENT_TODO_``. The TOML file is read from ``$AGENT_TODO_CONFIG`` or
``/etc/agent-todo/config.toml`` when it exists; its keys are the field names below
(``database_url``, ``port``, ...).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

DEFAULT_CONFIG_FILE = "/etc/agent-todo/config.toml"


def _config_file() -> Path | None:
    path = Path(os.environ.get("AGENT_TODO_CONFIG", DEFAULT_CONFIG_FILE))
    return path if path.is_file() else None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENT_TODO_", extra="ignore")

    database_url: str = Field(
        default="",
        validation_alias=AliasChoices("DATABASE_URL", "AGENT_TODO_DATABASE_URL", "database_url"),
    )
    database_url_file: str = Field(
        default="",
        validation_alias=AliasChoices("DATABASE_URL_FILE", "AGENT_TODO_DATABASE_URL_FILE", "database_url_file"),
    )
    host: str = "0.0.0.0"
    port: int = 8080
    public_base_url: str = ""
    auto_migrate: bool = True
    db_pool_min: int = 1
    db_pool_max: int = 10
    enable_list_index: bool = True
    allowed_hosts: str = "*"
    # Obsidian's desktop and mobile apps, so the Obsidian plugin can stream events.
    cors_origins: str = "app://obsidian.md,capacitor://localhost"
    read_only: bool = False
    max_tasks_per_list: int = 1000
    max_body_bytes: int = 1_048_576
    log_level: str = "info"

    @model_validator(mode="after")
    def _resolve_db_url(self) -> Settings:
        if not self.database_url and self.database_url_file:
            self.database_url = Path(self.database_url_file).read_text().strip()
        return self

    @property
    def allowed_hosts_list(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()] or ["*"]

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def require_db(self) -> str:
        if not self.database_url:
            raise SystemExit("DATABASE_URL is not set (or set DATABASE_URL_FILE / database_url in the config file)")
        return self.database_url

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
        cfg = _config_file()
        if cfg is not None:
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=cfg))
        return tuple(sources)


@lru_cache
def get_settings() -> Settings:
    return Settings()
