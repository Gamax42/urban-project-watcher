"""Run Alembic migrations programmatically (at startup, before the web server starts)."""

from __future__ import annotations

import logging

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from upw import backup
from upw.db import engine
from upw.paths import PACKAGE_DIR

log = logging.getLogger(__name__)


def alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(PACKAGE_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", engine().url.render_as_string(hide_password=False).replace("%", "%%"))
    return cfg


def upgrade_to_head() -> None:
    cfg = alembic_config()
    with engine().begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")


def pending_upgrade() -> tuple[str, str] | None:
    """``(current revision, head)`` if the database must be migrated, None if it is up to date.

    A new database (no revision yet) also gives None: there is nothing in it to protect.
    """
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    with engine().connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    if current is None or current == head:
        return None
    return current, head


def migrate_database() -> None:
    """Back up the database if it has to be migrated, then migrate it (startup, spec §10).

    If the backup fails, the database is left untouched and the error stops the startup.
    """
    pending = pending_upgrade()
    if pending is not None:
        log.info("The database will be migrated from revision %s to %s; backing it up first", *pending)
        try:
            # No pruning: it would read the settings from a database that is not migrated yet.
            backup.create_backup("pre_migration", prune=False)
        except Exception:
            log.error("The database could not be backed up, so it was not migrated")
            raise
    upgrade_to_head()


def _main() -> None:
    """Developer helper: ``python -m upw.migrate "describe the change"`` autogenerates a revision
    against the database in the config directory (migrated to head first)."""
    import sys

    from upw.db import init_engine
    from upw.paths import db_path, ensure_dirs

    if len(sys.argv) != 2:
        sys.exit('usage: python -m upw.migrate "describe the change"')
    ensure_dirs()
    init_engine(db_path())
    upgrade_to_head()
    cfg = alembic_config()
    with engine().begin() as connection:
        cfg.attributes["connection"] = connection
        command.revision(cfg, message=sys.argv[1], autogenerate=True)


if __name__ == "__main__":
    _main()
