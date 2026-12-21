"""Live progress of scrape runs, shown on the Data collection page.

A run registers a :class:`RunProgress` for its thread. The connector, the polite fetcher and the
geocoder report steps through :func:`current`, and log records emitted by that thread are
captured into the run's log. Progress lives in memory; the log is also saved on the run.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from upw.db import utcnow

MAX_LINES = 300

_local = threading.local()
_lock = threading.Lock()
_by_code: dict[str, RunProgress] = {}


@dataclass
class LogLine:
    at: datetime
    level: str
    message: str


@dataclass
class RunProgress:
    run_id: int
    code: str
    mode: str
    phase: str = "starting"  # starting | fetching | processing | geocoding | notifying | done
    done: int = 0
    total: int | None = None
    detail: str = ""
    wait_until: float | None = None  # time.monotonic() deadline of the current crawl-delay wait
    finished: bool = False
    lines: deque[LogLine] = field(default_factory=lambda: deque(maxlen=MAX_LINES))

    # -- reporting ---------------------------------------------------------------------------
    def step(self, phase: str, done: int = 0, total: int | None = None, detail: str = "") -> None:
        self.phase, self.done, self.total, self.detail = phase, done, total, detail
        self.wait_until = None

    def waiting(self, seconds: float) -> None:
        self.wait_until = time.monotonic() + seconds

    def log(self, level: str, message: str) -> None:
        self.lines.append(LogLine(utcnow(), level, message))

    # -- reading -----------------------------------------------------------------------------
    @property
    def wait_seconds(self) -> int:
        if self.wait_until is None:
            return 0
        return max(0, round(self.wait_until - time.monotonic()))

    @property
    def percent(self) -> int | None:
        if not self.total:
            return None
        return min(100, round(100 * self.done / self.total))

    def text_log(self) -> str:
        return "\n".join(f"{ln.at:%H:%M:%S} {ln.level:<7} {ln.message}" for ln in self.lines)


class _NullProgress(RunProgress):
    def step(self, *args, **kwargs) -> None:
        pass

    def waiting(self, seconds: float) -> None:
        pass

    def log(self, level: str, message: str) -> None:
        pass


_NULL = _NullProgress(run_id=0, code="", mode="")


def start(run_id: int, code: str, mode: str) -> RunProgress:
    progress = RunProgress(run_id=run_id, code=code, mode=mode)
    with _lock:
        _by_code[code] = progress
    _local.progress = progress
    return progress


def finish(progress: RunProgress) -> None:
    progress.step("done")
    progress.finished = True
    _local.progress = None


def current() -> RunProgress:
    """Progress of the run executing in this thread, or a no-op object."""
    return getattr(_local, "progress", None) or _NULL


def latest(code: str) -> RunProgress | None:
    """The running or last finished run of a municipality since startup."""
    with _lock:
        return _by_code.get(code)


class CaptureHandler(logging.Handler):
    """Copy log records emitted by a run's thread into its progress log."""

    def emit(self, record: logging.LogRecord) -> None:
        progress = getattr(_local, "progress", None)
        if progress is None:
            return
        try:
            message = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                message += f" ({record.exc_info[1]})"
            progress.log(record.levelname, message.splitlines()[0][:500])
        except Exception:  # never break logging
            pass


def install_handler() -> None:
    logger = logging.getLogger("upw")
    if not any(isinstance(h, CaptureHandler) for h in logger.handlers):
        handler = CaptureHandler(level=logging.INFO)
        logger.addHandler(handler)
