"""Scheduled tasks and background work started from the web (spec §4.1)."""

from __future__ import annotations

import threading

import pytest

from upw import scheduler, settings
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
