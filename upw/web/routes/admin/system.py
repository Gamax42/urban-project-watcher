"""System page: scheduled tasks, backups and restore, logs."""

from __future__ import annotations

import os
import signal
import threading
import time
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse

from upw import __version__, backup, scheduler
from upw.logging_setup import log_files, tail
from upw.models import User
from upw.paths import config_dir, db_path, logs_dir
from upw.scheduler import TASK_LABELS
from upw.web.common import check_csrf, flash, get_translator, redirect, render, require_admin

router = APIRouter()
STARTED_AT = time.time()


@router.get("/system")
def system(request: Request, admin: User = Depends(require_admin)):
    size = db_path().stat().st_size if db_path().exists() else 0
    uptime = int(time.time() - STARTED_AT)
    return render(request, "admin/system.html", {
        "app_version": __version__,
        "uptime": f"{uptime // 86400}d {uptime % 86400 // 3600}h {uptime % 3600 // 60}m",
        "db_size": f"{size / 1_048_576:.1f} MB",
        "config_dir": str(config_dir()),
        "jobs": scheduler.jobs(),
        "task_labels": TASK_LABELS,
        "backups": [{"name": p.name, "size": f"{p.stat().st_size / 1_048_576:.1f} MB",
                     "date": datetime.fromtimestamp(p.stat().st_mtime)} for p in backup.list_backups()],
        "log_tail": tail(300),
        "log_files": log_files(),
    }, admin)


@router.post("/system/run")
async def system_run(request: Request, admin: User = Depends(require_admin)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request, admin)
    if scheduler.run_now(str(form.get("job", ""))):
        flash(request, tr("The task has been started."), "success")
    return redirect(request, "/admin/system")


@router.post("/system/backup")
async def system_backup(request: Request, admin: User = Depends(require_admin)):
    await check_csrf(request)
    await run_in_threadpool(backup.create_backup, "manual")
    flash(request, get_translator(request, admin).gettext("Backup created."), "success")
    return redirect(request, "/admin/system")


@router.get("/system/backups/{name}")
def system_backup_download(name: str, admin: User = Depends(require_admin)):
    path = backup.safe_backup_path(name)
    if path is None:
        raise HTTPException(status_code=404)
    return FileResponse(path, filename=path.name, media_type="application/zip")


@router.post("/system/backups/{name}/delete")
async def system_backup_delete(name: str, request: Request, admin: User = Depends(require_admin)):
    await check_csrf(request)
    path = backup.safe_backup_path(name)
    if path is not None:
        path.unlink()
    return redirect(request, "/admin/system")


def _restart_soon() -> None:
    """Exit so that Docker restarts the container; the staged restore is applied at startup."""
    def stop() -> None:
        time.sleep(1.5)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=stop, daemon=True).start()


@router.post("/system/restore")
async def system_restore(request: Request, admin: User = Depends(require_admin)):
    await check_csrf(request)
    tr = get_translator(request, admin)
    form = await request.form()
    upload = form.get("archive")
    name = form.get("name")
    try:
        if name:
            path = backup.safe_backup_path(str(name))
            if path is None:
                raise ValueError("Unknown backup")
            data = path.read_bytes()
        elif upload is not None and hasattr(upload, "read"):
            data = await upload.read()
        else:
            raise ValueError("No archive")
        await run_in_threadpool(backup.stage_restore, data)
    except ValueError as exc:
        flash(request, tr("The archive cannot be restored: %(error)s", error=str(exc)), "error")
        return redirect(request, "/admin/system")
    _restart_soon()
    return render(request, "admin/restarting.html", {}, admin)


@router.get("/system/logs/{name}")
def system_log_download(name: str, admin: User = Depends(require_admin)):
    if name not in log_files():
        raise HTTPException(status_code=404)
    return FileResponse(logs_dir() / name, filename=name, media_type="text/plain")


@router.get("/system/logs-tail", response_class=PlainTextResponse)
def system_log_tail(admin: User = Depends(require_admin)):
    return tail(500)
