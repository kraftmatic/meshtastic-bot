"""Configuration loading for sendToMesh.

Settings are resolved in this order (first wins):
  1. CLI flag
  2. Environment variable (MESHTASTIC_HOST, MESHTASTIC_PORT, MESHTASTIC_CHANNEL)
  3. Config file at ~/.config/sendtomesh/config.toml

Example config.toml:

    host = "192.168.1.50"
    port = 4403
    channel = 0
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

CONFIG_PATH = Path.home() / ".config" / "sendtomesh" / "config.toml"


def load_file(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def resolve(
    key: str,
    cli_value: Any = None,
    env_var: str | None = None,
    default: Any = None,
    config: dict[str, Any] | None = None,
) -> Any:
    """Resolve a setting from CLI flag, env var, config file, or default."""
    if cli_value is not None:
        return cli_value
    if env_var:
        value = os.environ.get(env_var)
        if value is not None:
            return value
    if config and key in config:
        return config[key]
    return default
