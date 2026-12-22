"""Backups and restore (spec §10).

A backup is a zip archive holding a consistent copy of the SQLite database (made with the
SQLite backup API, safe while the app writes) and the secret key. Restoring stages the archive
in /config/restore; it is applied at the next start, before the database is opened.
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from upw import __version__, settings
from upw.paths import backups_dir, db_path, restore_dir, secret_path

log = logging.getLogger(__name__)

DB_NAME = "upw.db"
PENDING_NAME = "pending.zip"
BACKUP_PREFIX = "upw_backup_"


def create_backup(kind: str = "scheduled", prune: bool = True) -> Path:
    backups_dir().mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = backups_dir() / f"{BACKUP_PREFIX}{kind}_{stamp}.zip"
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / DB_NAME
        src = sqlite3.connect(db_path())
        dst = sqlite3.connect(copy)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(copy, DB_NAME)
            if secret_path().exists():
                zf.write(secret_path(), secret_path().name)
            zf.writestr("manifest.json", json.dumps({"version": __version__, "created": stamp, "kind": kind}))
    log.info("Backup created: %s", target.name)
    if prune:
        prune_backups()
    return target


def list_backups() -> list[Path]:
    if not backups_dir().exists():
        return []
    return sorted(backups_dir().glob(f"{BACKUP_PREFIX}*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)


def last_scheduled_backup() -> datetime | None:
    for path in list_backups():  # newest first
        if path.name.startswith(f"{BACKUP_PREFIX}scheduled_"):
            return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    return None


def prune_backups() -> None:
    keep = max(1, int(settings.get("system.backup_retention")))
    for old in list_backups()[keep:]:
        old.unlink(missing_ok=True)


def safe_backup_path(name: str) -> Path | None:
    """Resolve a backup file name without allowing path traversal."""
    candidate = (backups_dir() / name).resolve()
    if candidate.parent != backups_dir().resolve() or not candidate.name.startswith(BACKUP_PREFIX):
        return None
    return candidate if candidate.exists() else None


def validate_archive(path: Path) -> None:
    """Raise ValueError if the archive is not a usable backup."""
    try:
        with zipfile.ZipFile(path) as zf:
            if DB_NAME not in zf.namelist():
                raise ValueError("The archive does not contain a database")
            with tempfile.TemporaryDirectory() as tmp:
                zf.extract(DB_NAME, tmp)
                conn = sqlite3.connect(Path(tmp) / DB_NAME)
                try:
                    ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
                    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                finally:
                    conn.close()
                if ok != "ok" or "announcement" not in tables:
                    raise ValueError("The database in the archive is not valid")
    except zipfile.BadZipFile as exc:
        raise ValueError("Not a zip archive") from exc
    except sqlite3.DatabaseError as exc:
        raise ValueError("The database in the archive is not valid") from exc


def stage_restore(data: bytes) -> None:
    restore_dir().mkdir(parents=True, exist_ok=True)
    staged = restore_dir() / PENDING_NAME
    staged.write_bytes(data)
    try:
        validate_archive(staged)
    except ValueError:
        staged.unlink(missing_ok=True)
        raise


def apply_pending_restore() -> bool:
    """Called at startup before the database is opened. Returns True if a restore was applied."""
    staged = restore_dir() / PENDING_NAME
    if not staged.exists():
        return False
    log.warning("Applying pending restore from %s", staged)
    if db_path().exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backups_dir().mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(backups_dir() / f"{BACKUP_PREFIX}pre_restore_{stamp}.zip", "w",
                             compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(db_path(), DB_NAME)
    for suffix in ("-wal", "-shm"):
        Path(str(db_path()) + suffix).unlink(missing_ok=True)
    with zipfile.ZipFile(staged) as zf:
        with zf.open(DB_NAME) as src, db_path().open("wb") as dst:
            shutil.copyfileobj(src, dst)
        if secret_path().name in zf.namelist():
            with zf.open(secret_path().name) as src, secret_path().open("wb") as dst:
                shutil.copyfileobj(src, dst)
    staged.unlink()
    return True
