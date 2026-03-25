"""Configuration management for harvest."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Config:
    """Application configuration with environment variable overrides."""

    project_name: str = "harvest"
    debug: bool = False
    log_level: str = "INFO"
    data_dir: Path = field(default_factory=lambda: Path.cwd())

    def __post_init__(self) -> None:
        if isinstance(self.data_dir, str):
            self.data_dir = Path(self.data_dir)


def load_config(**overrides: object) -> Config:
    """Load configuration from environment variables with optional overrides.

    Environment variables (prefix ``HARVEST_``):
        HARVEST_DEBUG: Set to ``1`` or ``true`` to enable debug mode.
        HARVEST_LOG_LEVEL: Logging level (DEBUG, INFO, WARNING, ERROR).
        HARVEST_DATA_DIR: Data directory path.

    Args:
        **overrides: Keyword arguments override both defaults and env vars.

    Returns:
        Populated Config instance.
    """
    prefix = "HARVEST_"
    env_values: dict[str, object] = {}

    debug_raw = os.environ.get(f"{prefix}DEBUG", "")
    if debug_raw.lower() in ("1", "true", "yes"):
        env_values["debug"] = True

    log_level = os.environ.get(f"{prefix}LOG_LEVEL")
    if log_level:
        env_values["log_level"] = log_level.upper()

    data_dir = os.environ.get(f"{prefix}DATA_DIR")
    if data_dir:
        env_values["data_dir"] = Path(data_dir)

    merged = {**env_values, **overrides}
    return Config(**merged)  # type: ignore[arg-type]
