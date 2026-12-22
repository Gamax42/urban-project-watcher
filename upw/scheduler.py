"""Scheduled tasks (APScheduler, in-process). Spec §4.1 and §10."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import func, select

from upw import backup, settings
from upw.alerts.dispatch import dispatch_pending
from upw.db import session_scope
from upw.i18n import N_, display_timezone
from upw.models import Municipality, RunMode, RunTrigger, ScrapeRun
from upw.scraping import pipeline

log = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None

# Wait before running a task that is already due. The full scrape goes first: when both are due, the
# quick one is skipped if the full one is still running, and the full one reads the first page anyway.
FULL_DELAY = timedelta(seconds=30)
QUICK_DELAY = timedelta(seconds=90)
BACKUP_DELAY = timedelta(minutes=5)
CLEANUP_DELAY = timedelta(minutes=10)

TASK_LABELS: dict[str, str] = {
    "quick": N_("Quick scrape (first page)"),
    "full": N_("Full scrape (all pages)"),
    "geocode": N_("Geocoding retries"),
    "dispatch": N_("Notification delivery"),
    "backup": N_("Backup"),
    "cleanup": N_("Archive cleanup"),
}


def _safe(name: str, func, *args) -> None:
    try:
        func(*args)
    except Exception:
        log.exception("Task %s failed", name)


def _quick(code: str) -> None:
    _safe(f"quick:{code}", pipeline.run_scrape, code, RunMode.QUICK, RunTrigger.SCHEDULED)


def _full(code: str) -> None:
    _safe(f"full:{code}", pipeline.run_scrape, code, RunMode.FULL, RunTrigger.SCHEDULED)


def _backup() -> None:
    _safe("backup", backup.create_backup, "scheduled")


def _geocode() -> None:
    _safe("geocode", pipeline.geocode_retry_job)


def _dispatch() -> None:
    _safe("dispatch", dispatch_pending)


def _cleanup() -> None:
    _safe("cleanup", pipeline.cleanup_archive)


def _municipalities() -> list[str]:
    with session_scope() as s:
        return [m.code for m in s.scalars(select(Municipality).where(Municipality.enabled.is_(True)))]


def _last_scrape(code: str, *modes: RunMode) -> datetime | None:
    """Start of the last scrape in one of these modes. Failed runs count, so that restarts do not
    repeat requests to a site in trouble."""
    with session_scope() as s:
        last = s.scalar(
            select(func.max(ScrapeRun.started_at)).join(Municipality)
            .where(Municipality.code == code, ScrapeRun.mode.in_(modes))
        )
    return last.replace(tzinfo=timezone.utc) if last else None


def _next_run(last: datetime | None, interval: timedelta, delay: timedelta) -> datetime:
    """One interval after the last run, or after a short delay if that is already past.

    The schedule lives in memory: counting from the last run keeps a restart from postponing it.
    """
    now = datetime.now(display_timezone())
    if last is None:
        return now + delay
    return max(min(last, now) + interval, now + delay).astimezone(display_timezone())


def _add_jobs(sched: BackgroundScheduler) -> None:
    for code in _municipalities():
        quick = timedelta(hours=max(0.25, float(settings.get("scraping.quick_interval_hours"))))
        # A full scrape reads the first page too, so it counts as a quick one.
        last_quick = _last_scrape(code, RunMode.QUICK, RunMode.FULL)
        sched.add_job(_quick, "interval", args=[code], id=f"quick:{code}", seconds=quick.total_seconds(),
                      jitter=300, next_run_time=_next_run(last_quick, quick, QUICK_DELAY),
                      replace_existing=True)
        if settings.get("scraping.full_enabled"):
            full = timedelta(hours=max(1.0, float(settings.get("scraping.full_interval_hours"))))
            sched.add_job(_full, "interval", args=[code], id=f"full:{code}", seconds=full.total_seconds(),
                          jitter=600, next_run_time=_next_run(_last_scrape(code, RunMode.FULL), full, FULL_DELAY),
                          replace_existing=True)
    sched.add_job(_geocode, "interval", id="geocode", hours=1, replace_existing=True)
    sched.add_job(_dispatch, "interval", id="dispatch", minutes=5, replace_existing=True)
    backup_every = timedelta(days=max(1, int(settings.get("system.backup_interval_days"))))
    sched.add_job(_backup, "interval", id="backup", days=backup_every.days,
                  next_run_time=_next_run(backup.last_scheduled_backup(), backup_every, BACKUP_DELAY),
                  replace_existing=True)
    # Cheap and safe to repeat, so there is no need to record when it last ran.
    sched.add_job(_cleanup, "interval", id="cleanup", hours=24,
                  next_run_time=_next_run(None, timedelta(hours=24), CLEANUP_DELAY), replace_existing=True)


def start() -> BackgroundScheduler:
    global _scheduler
    sched = BackgroundScheduler(
        timezone=display_timezone(),
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 3600},
        executors={"default": {"type": "threadpool", "max_workers": 4}},
    )
    _add_jobs(sched)
    sched.start()
    _scheduler = sched
    log.info("Scheduler started with %d jobs", len(sched.get_jobs()))
    return sched


def shutdown() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None


def reschedule() -> None:
    """Re-create jobs after a settings change, keeping the existing next run times where possible."""
    if _scheduler is None:
        return
    previous = {job.id: job.next_run_time for job in _scheduler.get_jobs()}
    for job in _scheduler.get_jobs():
        job.remove()
    _add_jobs(_scheduler)
    for job in _scheduler.get_jobs():
        if job.id.startswith("quick:") and previous.get(job.id):
            job.modify(next_run_time=min(previous[job.id], job.next_run_time))


def jobs() -> list[dict[str, Any]]:
    if _scheduler is None:
        return []
    out = []
    for job in sorted(_scheduler.get_jobs(), key=lambda j: j.id):
        kind, _, code = job.id.partition(":")
        out.append({"id": job.id, "kind": kind, "municipality": code or None, "next_run": job.next_run_time})
    return out


def run_now(job_id: str) -> bool:
    """Run a task immediately in a background thread: ``<kind>`` or ``<kind>:<municipality code>``.

    Web routes use this to start background work instead of creating threads themselves.
    """
    kind, _, code = job_id.partition(":")
    targets = {
        "quick": lambda: pipeline.run_scrape(code, RunMode.QUICK, RunTrigger.MANUAL),
        "full": lambda: pipeline.run_scrape(code, RunMode.FULL, RunTrigger.MANUAL),
        "reprocess": lambda: pipeline.reprocess(code),
        "geocode": pipeline.geocode_retry_job,
        "dispatch": dispatch_pending,
        "backup": lambda: backup.create_backup("manual"),
        "cleanup": pipeline.cleanup_archive,
    }
    target = targets.get(kind)
    if target is None:
        return False
    threading.Thread(target=_safe, args=(job_id, target), name=f"run-{job_id}", daemon=True).start()
    return True
