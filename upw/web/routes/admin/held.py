"""Alerts held by the new-announcement breaker: send or discard them."""

from __future__ import annotations

from collections import defaultdict

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from upw import scheduler
from upw.models import Notification, NotificationStatus, User
from upw.web.common import check_csrf, get_db, redirect, render, require_admin

router = APIRouter()


@router.get("/held")
def held(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = list(db.scalars(select(Notification).where(Notification.status == NotificationStatus.HELD)
                           .options(selectinload(Notification.announcement)).order_by(Notification.id)))
    grouped: dict[int, list[Notification]] = defaultdict(list)
    for n in rows:
        grouped[n.announcement_id].append(n)
    return render(request, "admin/held.html", {"groups": list(grouped.values()), "count": len(rows)}, admin)


@router.post("/held")
async def held_action(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    ids = [int(v) for v in form.getlist("announcement_ids") if str(v).isdigit()]
    stmt = select(Notification).where(Notification.status == NotificationStatus.HELD)
    if form.get("all") != "1":
        stmt = stmt.where(Notification.announcement_id.in_(ids))
    send = form.get("action") == "send"
    for n in db.scalars(stmt):
        n.status = NotificationStatus.PENDING if send else NotificationStatus.DISCARDED
    if send:
        db.commit()  # the delivery runs in another thread and session
        scheduler.run_now("dispatch")
    return redirect(request, "/admin/held")
