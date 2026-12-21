"""Anomalies page: data problems to review and acknowledge (spec §4.8)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from upw.anomalies import LABELS
from upw.db import utcnow
from upw.models import Anomaly, User
from upw.web.common import check_csrf, get_db, redirect, render, require_admin

router = APIRouter()


@router.get("/anomalies")
def anomalies_view(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    show_all = request.query_params.get("all") == "1"
    stmt = select(Anomaly).options(selectinload(Anomaly.announcement)).order_by(Anomaly.id.desc())
    if not show_all:
        stmt = stmt.where(Anomaly.acknowledged_at.is_(None))
    rows = list(db.scalars(stmt.limit(500)))
    return render(request, "admin/anomalies.html", {"anomalies": rows, "show_all": show_all, "labels": LABELS},
                  admin)


@router.post("/anomalies/ack")
async def anomalies_ack(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    ids = [int(v) for v in form.getlist("ids") if str(v).isdigit()]
    stmt = select(Anomaly).where(Anomaly.acknowledged_at.is_(None))
    if form.get("all") != "1":
        stmt = stmt.where(Anomaly.id.in_(ids))
    now = utcnow()
    for anomaly in db.scalars(stmt):
        anomaly.acknowledged_at = now
        anomaly.acknowledged_by_id = admin.id
    return redirect(request, "/admin/anomalies")
