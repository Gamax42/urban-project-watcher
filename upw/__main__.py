"""Entry point: ``python -m upw``.

Startup sequence (spec §12.1): apply a staged restore, open the database, back it up if a migration
is pending, run migrations, make sure the secret key exists, start the scheduler and serve the web
app with uvicorn.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import uvicorn

from upw import __version__, backup, scheduler, settings
from upw.db import init_engine
from upw.logging_setup import setup_logging
from upw.migrate import migrate_database
from upw.paths import config_dir, db_path, ensure_dirs
from upw.scraping.pipeline import ensure_municipalities, mark_interrupted_runs
from upw.security import load_or_create_secret

log = logging.getLogger("upw")


def bootstrap() -> str:
    """Prepare /config, the database and the secret key. Returns the secret key."""
    ensure_dirs()
    setup_logging("info")
    if backup.apply_pending_restore():
        log.warning("A backup has been restored")
    init_engine(db_path())
    migrate_database()
    settings.invalidate_cache()
    setup_logging(settings.get("system.log_level"))
    ensure_municipalities()
    mark_interrupted_runs()
    return load_or_create_secret()


def main() -> None:
    parser = argparse.ArgumentParser(prog="upw", description="Urban Project Watcher")
    parser.add_argument("--no-scheduler", action="store_true", help="do not run scheduled tasks")
    parser.add_argument("--dev", action="store_true",
                        help="development mode: reload the code automatically when a file changes")
    args = parser.parse_args()

    secret = bootstrap()
    log.info("Urban Project Watcher %s, config directory %s", __version__, config_dir())
    port = int(settings.get("server.port"))
    proxies = settings.get("server.trusted_proxies") or ["127.0.0.1"]
    options = dict(host="0.0.0.0", port=port, proxy_headers=True, forwarded_allow_ips=",".join(proxies),
                   log_config=None, access_log=False)

    if args.dev:
        # Templates and static files are read from disk on each request. A Python or translation
        # change restarts the worker process (killed outright, so a running scrape cannot block it).
        from upw import devserver

        devserver.run(Path(__file__).parent, options, with_scheduler=not args.no_scheduler)
        return

    from upw.web.app import build_asgi_app

    app = build_asgi_app(secret)
    if not args.no_scheduler:
        scheduler.start()
    try:
        uvicorn.run(app, workers=1, **options)
    finally:
        scheduler.shutdown()


if __name__ == "__main__":
    main()
