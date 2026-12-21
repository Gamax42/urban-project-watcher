"""Data collection: run history, live progress, manual runs, municipalities."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from upw import progress, scheduler
from upw.anomalies import LABELS
from upw.connectors import REGISTRY
from upw.models import Announcement, AnnouncementVersion, Anomaly, Municipality, RunMode, ScrapePage, ScrapeRun, User
from upw.scraping import pipeline
from upw.web.common import check_csrf, flash, get_db, get_translator, redirect, render, require_admin

router = APIRouter()


@router.get("/runs")
def runs(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = list(db.scalars(select(ScrapeRun).options(selectinload(ScrapeRun.municipality))
                           .order_by(ScrapeRun.id.desc()).limit(100)))
    municipalities = list(db.scalars(select(Municipality).order_by(Municipality.name)))
    running = {m.code: pipeline.is_running(m.code) for m in municipalities}
    stats = {
        m.id: {
            "total": db.scalar(select(func.count(Announcement.id)).where(Announcement.municipality_id == m.id)),
            "active": db.scalar(select(func.count(Announcement.id)).where(
                Announcement.municipality_id == m.id, Announcement.removed_at.is_(None))),
        }
        for m in municipalities
    }
    live = {m.code: progress.latest(m.code) for m in municipalities}
    return render(request, "admin/runs.html",
                  {"runs": rows, "municipalities": municipalities, "running": running, "stats": stats,
                   "live": live}, admin)


@router.get("/runs/live", response_class=HTMLResponse)
def run_live(request: Request, admin: User = Depends(require_admin)):
    """Live progress fragment, polled by htmx while a run is going on."""
    code = request.query_params.get("code", "")
    if code not in REGISTRY:
        raise HTTPException(status_code=404)
    running = pipeline.is_running(code)
    response = render(request, "admin/_run_live.html",
                      {"code": code, "prog": progress.latest(code), "running": running}, admin)
    if not running and request.query_params.get("was_running") == "1":
        response.headers["HX-Refresh"] = "true"  # the run just ended: reload the run list
    return response


@router.get("/runs/{run_id}")
def run_detail(run_id: int, request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    run = db.get(ScrapeRun, run_id)
    if run is None:
        raise HTTPException(status_code=404)
    pages = list(db.execute(
        select(ScrapePage.id, ScrapePage.url, ScrapePage.http_status, ScrapePage.fetched_at,
               ScrapePage.content_gzip.is_not(None)).where(ScrapePage.scrape_run_id == run_id)
        .order_by(ScrapePage.page_index)
    ))
    changes = list(db.scalars(select(AnnouncementVersion).where(AnnouncementVersion.scrape_run_id == run_id)
                              .order_by(AnnouncementVersion.id)))
    run_anomalies = list(db.scalars(select(Anomaly).where(Anomaly.scrape_run_id == run_id)))
    return render(request, "admin/run_detail.html",
                  {"run": run, "pages": pages, "changes": changes, "anomalies": run_anomalies,
                   "labels": LABELS}, admin)


@router.post("/runs/start")
async def run_start(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request, admin)
    code = str(form.get("municipality", ""))
    kind = str(form.get("kind", RunMode.QUICK))
    if kind not in tuple(RunMode) or not db.scalar(select(Municipality).where(Municipality.code == code)):
        raise HTTPException(status_code=400)
    if pipeline.is_running(code):
        flash(request, tr("A scrape is already running for this municipality."), "warning")
    else:
        scheduler.run_now(f"{kind}:{code}")
        # Give the run a moment to start, so that the page shows its live progress.
        for _ in range(30):
            if pipeline.is_running(code):
                break
            await asyncio.sleep(0.1)
    return redirect(request, "/admin/runs")


@router.post("/municipalities/{mun_id}/toggle")
async def municipality_toggle(mun_id: int, request: Request, admin: User = Depends(require_admin),
                              db: Session = Depends(get_db)):
    await check_csrf(request)
    mun = db.get(Municipality, mun_id)
    if mun is None:
        raise HTTPException(status_code=404)
    mun.enabled = not mun.enabled
    db.flush()
    await run_in_threadpool(scheduler.reschedule)
    return redirect(request, "/admin/runs")
