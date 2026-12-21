"""Filesystem layout of the persistent ``/config`` directory."""

from __future__ import annotations

import os
from pathlib import Path


def _default_config_dir() -> Path:
    env = os.environ.get("UPW_CONFIG_DIR")
    if env:
        return Path(env)
    # Inside the container the volume is mounted on /config; elsewhere use ./config.
    if Path("/config").is_dir():
        return Path("/config")
    return Path("config")


CONFIG_DIR: Path = _default_config_dir().resolve()
PACKAGE_DIR: Path = Path(__file__).resolve().parent


def config_dir() -> Path:
    return CONFIG_DIR


def db_path() -> Path:
    return CONFIG_DIR / "upw.db"


def secret_path() -> Path:
    return CONFIG_DIR / "secret.key"


def logs_dir() -> Path:
    return CONFIG_DIR / "logs"


def backups_dir() -> Path:
    return CONFIG_DIR / "backups"


def restore_dir() -> Path:
    return CONFIG_DIR / "restore"


def set_config_dir(path: Path) -> None:
    """Override the config directory (used by tests)."""
    global CONFIG_DIR
    CONFIG_DIR = Path(path).resolve()


def ensure_dirs() -> None:
    for d in (CONFIG_DIR, logs_dir(), backups_dir(), restore_dir()):
        d.mkdir(parents=True, exist_ok=True)
