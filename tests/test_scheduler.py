"""Scheduled tasks and background work started from the web (spec §4.1)."""

from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta, timezone

import pytest

from sqlalchemy import select

from upw import backup, scheduler, settings
from upw.db import session_scope, utcnow
from upw.models import Municipality, RunMode, RunStatus, ScrapeRun
from upw.scraping import pipeline


@pytest.fixture
def running_scheduler():
    scheduler.start()
    yield
    scheduler.shutdown()


def _next_runs() -> dict:
    return {job["id"]: job["next_run"] for job in scheduler.jobs()}


def test_jobs_follow_the_settings(running_scheduler):
    jobs = _next_runs()
    assert {"quick:liege", "full:liege", "geocode", "dispatch", "backup", "cleanup"} <= set(jobs)

    settings.set_many({"scraping.full_enabled": False, "scraping.quick_interval_hours": 48.0})
    scheduler.reschedule()
    after = _next_runs()
    assert "full:liege" not in after
    # A longer interval does not postpone a quick scrape that was already due sooner.
    assert after["quick:liege"] == jobs["quick:liege"]


def _record_run(mode: RunMode, hours_ago: float, status: RunStatus = RunStatus.SUCCESS) -> None:
    with session_scope() as s:
        mun = s.scalar(select(Municipality).where(Municipality.code == "liege"))
        s.add(ScrapeRun(municipality_id=mun.id, mode=mode, status=status,
                        started_at=utcnow() - timedelta(hours=hours_ago)))


def _hours_until_next_runs() -> dict[str, float]:
    """Start the app's scheduler, as after a restart, and return the wait before each job."""
    scheduler.start()
    try:
        now = datetime.now(timezone.utc)
        return {job: (when - now).total_seconds() / 3600 for job, when in _next_runs().items()}
    finally:
        scheduler.shutdown()


def test_restart_does_not_postpone_scrapes():
    _record_run(RunMode.FULL, 20)
    _record_run(RunMode.QUICK, 4.5)
    waits = _hours_until_next_runs()
    assert waits["quick:liege"] == pytest.approx(1.5, abs=0.02)
    assert waits["full:liege"] == pytest.approx(4, abs=0.02)


def test_overdue_scrapes_run_soon_after_a_restart_full_first():
    _record_run(RunMode.FULL, 30)
    _record_run(RunMode.QUICK, 9)
    waits = _hours_until_next_runs()
    assert 0 < waits["full:liege"] < waits["quick:liege"] < 0.05


def test_full_and_failed_runs_count_as_quick_but_reprocessing_does_not():
    _record_run(RunMode.FULL, 2, RunStatus.FAILED)
    _record_run(RunMode.REPROCESS, 1)
    waits = _hours_until_next_runs()
    assert waits["quick:liege"] == pytest.approx(4, abs=0.02)
    assert waits["full:liege"] == pytest.approx(22, abs=0.02)


def test_saving_settings_does_not_postpone_the_full_scrape(running_scheduler):
    _record_run(RunMode.FULL, 20)
    scheduler.reschedule()
    wait = _next_runs()["full:liege"] - datetime.now(timezone.utc)
    assert wait.total_seconds() / 3600 == pytest.approx(4, abs=0.02)


def test_restart_does_not_postpone_backups():
    assert _hours_until_next_runs()["backup"] < 0.1

    path = backup.create_backup("scheduled")
    stamp = (datetime.now() - timedelta(hours=20)).timestamp()
    os.utime(path, (stamp, stamp))
    backup.create_backup("manual")
    assert _hours_until_next_runs()["backup"] == pytest.approx(4, abs=0.02)


def test_run_now_starts_known_tasks_only(monkeypatch):
    done = threading.Event()
    monkeypatch.setattr(pipeline, "cleanup_archive", done.set)
    assert scheduler.run_now("cleanup") is True
    assert done.wait(5)
    assert scheduler.run_now("format-disk") is False


def test_run_now_passes_the_municipality(monkeypatch):
    calls: list[tuple] = []
    done = threading.Event()

    def fake_scrape(*args):
        calls.append(args)
        done.set()

    monkeypatch.setattr(pipeline, "run_scrape", fake_scrape)
    assert scheduler.run_now("full:liege")
    assert done.wait(5)
    assert calls == [("liege", "full", "manual")]
