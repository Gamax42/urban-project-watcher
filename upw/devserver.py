"""Development server (``python -m upw --dev``): restart the app when the code changes.

Templates and static files are read from disk on each request, so they need no restart. A Python
or translation change kills the worker process and starts a new one; killing it outright means a
running scrape cannot block the restart (it is marked as interrupted at the next start).
"""

from __future__ import annotations

import logging
from pathlib import Path

import uvicorn
import watchfiles

log = logging.getLogger(__name__)


def serve(options: dict, with_scheduler: bool) -> None:
    """Worker process: bootstrap and serve the app."""
    from upw import scheduler
    from upw.__main__ import bootstrap
    from upw.web.app import build_asgi_app

    app = build_asgi_app(bootstrap())
    if with_scheduler:
        scheduler.start()
    uvicorn.run(app, workers=1, **options)


def _code_changed(_change, path: str) -> bool:
    return path.endswith((".py", ".po"))


def run(package_dir: Path, options: dict, with_scheduler: bool) -> None:
    log.info("Development mode: restarting when a file changes in %s", package_dir)
    watchfiles.run_process(package_dir, target=serve, args=(options, with_scheduler), watch_filter=_code_changed)
