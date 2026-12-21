"""Logging to stdout and to rotating files in /config/logs (spec §10)."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from upw.paths import logs_dir

TRACE = 5
logging.addLevelName(TRACE, "TRACE")
LEVELS = {"info": logging.INFO, "debug": logging.DEBUG, "trace": TRACE}
LOG_FILE_NAME = "upw.txt"
FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(level: str = "info") -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    formatter = logging.Formatter(FORMAT)
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    root.addHandler(stream)
    logs_dir().mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(logs_dir() / LOG_FILE_NAME, maxBytes=1_000_000, backupCount=5,
                                       encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)
    set_level(level)
    # Third-party loggers are noisy at debug level.
    for name in ("httpx", "httpcore", "apscheduler", "multipart"):
        logging.getLogger(name).setLevel(logging.WARNING)


def set_level(level: str) -> None:
    logging.getLogger().setLevel(LEVELS.get(level, logging.INFO))


def tail(lines: int = 500) -> str:
    path = logs_dir() / LOG_FILE_NAME
    if not path.exists():
        return ""
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - 400_000))
        data = fh.read().decode("utf-8", errors="replace")
    return "\n".join(data.splitlines()[-lines:])


def log_files() -> list[str]:
    return sorted(p.name for p in logs_dir().glob(f"{LOG_FILE_NAME}*"))
