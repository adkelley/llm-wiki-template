from __future__ import annotations

from pathlib import Path

import tomllib
from errors import ConfigError
from models import MailConfig


def require_int(data: dict, key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{key} must be an integer")
    if value <= 0:
        raise ConfigError(f"{key} must be a positive integer")
    return value


def require_str(data: dict, key: str) -> str:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    return value


def require_list_str(data: dict, key: str) -> list[str]:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, list):
        raise ConfigError(f"{key} must be a list")
    if not value:
        raise ConfigError(f"{key} list must not be empty")
    if not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{key} must be a list of strings")
    return value


DEFAULT_PREVIEW_CHARS = 4000


def scan_preview_chars(data: dict) -> int:
    """Read the optional `[scan] preview_chars` setting."""

    scan = data.get("scan", {})
    if not isinstance(scan, dict):
        raise ConfigError("[scan] must be a table")
    if "preview_chars" not in scan:
        return DEFAULT_PREVIEW_CHARS
    return require_int(scan, "preview_chars")


def load_config(skill_dir: Path) -> MailConfig:
    config_path = skill_dir / "config.toml"
    if not config_path.exists():
        raise ConfigError(f"Missing config file: {config_path}")

    with config_path.open("rb") as f:
        data = tomllib.load(f)

    return MailConfig(
        lookback_days=require_int(data, "lookback_days"),
        raw_output_dir=require_str(data, "raw_output_dir"),
        accounts=require_list_str(data, "accounts"),
        folders=require_list_str(data, "folders"),
        max_messages_per_folder=require_int(data, "max_messages_per_folder"),
        max_thread_context_messages=require_int(data, "max_thread_context_messages"),
        wiki=require_str(data, "wiki") if "wiki" in data else None,
        project_folder=(
            require_str(data, "project_folder") if "project_folder" in data else None
        ),
        preview_chars=scan_preview_chars(data),
    )
