"""Manual corrections of announcements, and the list of announcements without a position."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from upw import scheduler
from upw.alerts.matching import evaluate_announcement
from upw.corrections import OVERRIDABLE_FIELDS, POSITION, CorrectionError, CorrectionForm, apply_corrections
from upw.db import utcnow
from upw.i18n import Translator
from upw.models import Announcement, User
from upw.web.common import check_csrf, flash, get_db, get_translator, redirect, render, require_admin
from upw.web.queries import unlocated_filter

router = APIRouter()


def _error_text(tr: Translator, error: CorrectionError) -> str:
    if error.kind == "invalid_date":
        return tr("Invalid date: %(value)s", value=error.value)
    return tr("Invalid position.")


def _get_announcement(db: Session, ann_id: int) -> Announcement:
    ann = db.get(Announcement, ann_id)
    if ann is None:
        raise HTTPException(status_code=404)
    return ann


@router.get("/announcements/{ann_id}/edit")
def announcement_edit(ann_id: int, request: Request, admin: User = Depends(require_admin),
                      db: Session = Depends(get_db)):
    return render(request, "admin/announcement_edit.html", {"ann": _get_announcement(db, ann_id), "errors": []},
                  admin)


@router.post("/announcements/{ann_id}/edit")
async def announcement_save(ann_id: int, request: Request, admin: User = Depends(require_admin),
                            db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request, admin)
    ann = _get_announcement(db, ann_id)
    submitted = CorrectionForm(
        values={name: str(form.get(name, "")) for name in OVERRIDABLE_FIELDS if name in form},
        cleared={name for name in (*OVERRIDABLE_FIELDS, POSITION) if form.get(f"clear_{name}") == "1"},
        latitude=str(form.get("latitude", "")),
        longitude=str(form.get("longitude", "")),
    )
    result = apply_corrections(ann, submitted, admin.email, utcnow())
    if result.errors:
        return render(request, "admin/announcement_edit.html",
                      {"ann": ann, "errors": [_error_text(tr, e) for e in result.errors]}, admin, status_code=400)
    db.flush()
    if result.gained_point:
        evaluate_announcement(db, ann)  # radius alerts can match now (spec §9.2)
        db.commit()  # the delivery runs in another thread and session
        scheduler.run_now("dispatch")
    flash(request, tr("The announcement has been corrected."), "success")
    return redirect(request, f"/announcements/{ann.id}")


@router.get("/unlocated")
def unlocated(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = list(db.scalars(select(Announcement).where(unlocated_filter()).order_by(Announcement.first_seen_at.desc())))
    return render(request, "admin/unlocated.html", {"rows": rows}, admin)
