"""Backups, restore and backup file name checks (spec §10)."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path

import pytest

from alembic import command

from upw import backup, db, migrate, paths, settings
from upw.security import load_or_create_secret


def test_backup_holds_the_database_the_secret_and_a_manifest():
    load_or_create_secret()
    path = backup.create_backup("manual")
    assert backup.list_backups() == [path]
    with zipfile.ZipFile(path) as zf:
        assert set(zf.namelist()) == {"upw.db", "secret.key", "manifest.json"}
        assert json.loads(zf.read("manifest.json"))["kind"] == "manual"
    backup.validate_archive(path)


def test_old_backups_are_pruned():
    settings.set_many({"system.backup_retention": 2})
    for kind in ("one", "two", "three"):
        backup.create_backup(kind)
    assert len(backup.list_backups()) == 2


@pytest.mark.parametrize("name", ["../upw.db", "..\\upw.db", "other.zip", "upw_backup_missing.zip", ""])
def test_backup_names_cannot_escape_the_backup_folder(name):
    assert backup.safe_backup_path(name) is None


def test_backup_names_resolve_to_existing_backups():
    path = backup.create_backup("manual")
    assert backup.safe_backup_path(path.name) == path


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.parametrize("data", [b"not a zip", _zip({"readme.txt": b"x"}), _zip({"upw.db": b"not sqlite"})])
def test_invalid_archives_are_refused_and_not_staged(data):
    with pytest.raises(ValueError):
        backup.stage_restore(data)
    assert not (paths.restore_dir() / backup.PENDING_NAME).exists()
    assert backup.apply_pending_restore() is False


def test_restore_is_applied_at_the_next_start():
    settings.set_many({"general.default_locale": "fr"})
    archive = backup.create_backup("manual")
    settings.set_many({"general.default_locale": "en"})

    backup.stage_restore(archive.read_bytes())
    db.engine().dispose()  # what a restart does: no connection is open when the restore is applied
    assert backup.apply_pending_restore() is True

    db.init_engine(paths.db_path())
    settings.invalidate_cache()
    assert settings.get("general.default_locale") == "fr"
    assert not (paths.restore_dir() / backup.PENDING_NAME).exists()
    assert any("pre_restore" in p.name for p in backup.list_backups())  # the replaced database is kept


def _downgrade_to(revision: str) -> None:
    cfg = migrate.alembic_config()
    with db.engine().begin() as connection:
        cfg.attributes["connection"] = connection
        command.downgrade(cfg, revision)


def _revision() -> str | None:
    with db.engine().connect() as connection:
        return migrate.MigrationContext.configure(connection).get_current_revision()


def test_an_up_to_date_database_is_not_backed_up_at_startup():
    migrate.migrate_database()
    assert backup.list_backups() == []


def test_the_database_is_backed_up_before_a_migration():
    _downgrade_to("0002")
    migrate.migrate_database()
    assert migrate.pending_upgrade() is None  # migrated to the latest revision
    [archive] = backup.list_backups()
    assert "pre_migration" in archive.name
    with zipfile.ZipFile(archive) as zf, tempfile.TemporaryDirectory() as tmp:
        zf.extract("upw.db", tmp)
        conn = sqlite3.connect(Path(tmp) / "upw.db")
        try:  # the backup holds the database as it was before the migration
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0002"
        finally:
            conn.close()


def test_the_database_is_not_migrated_if_the_backup_fails(monkeypatch):
    _downgrade_to("0002")

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(backup, "create_backup", fail)
    with pytest.raises(OSError):
        migrate.migrate_database()
    assert _revision() == "0002"
