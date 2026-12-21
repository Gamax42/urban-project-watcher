"""Run Alembic migrations programmatically (at startup, before the web server starts)."""

from __future__ import annotations

from alembic import command
from alembic.config import Config

from upw.db import engine
from upw.paths import PACKAGE_DIR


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
