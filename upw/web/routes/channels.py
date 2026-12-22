"""The user's notification channels (email, Discord)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from markupsafe import escape
from sqlalchemy import select
from sqlalchemy.orm import Session

from upw.alerts.dispatch import send_test
from upw.alerts.notifiers import CHANNEL_TYPES, NotifierError, get_notifier
from upw.db import utcnow
from upw.i18n import LOCALES
from upw.models import NotificationChannel, User
from upw.web.common import check_csrf, flash, get_db, get_translator, redirect, render, require_user

router = APIRouter()


def _own_channel(db: Session, user: User, channel_id: int) -> NotificationChannel:
    channel = db.get(NotificationChannel, channel_id)
    if channel is None or channel.user_id != user.id:
        raise HTTPException(status_code=404)
    return channel


def _form_locale(value: object, fallback: str) -> str:
    """A language code from the form, or ``fallback`` if it is missing or unknown."""
    value = str(value or "")
    return value if value in LOCALES else fallback


@router.get("/channels")
def channels(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    rows = list(db.scalars(select(NotificationChannel).where(NotificationChannel.user_id == user.id)))
    return render(request, "channels.html",
                  {"channels": rows, "types": CHANNEL_TYPES, "errors": [], "form": {"locale": user.locale}}, user)


@router.post("/channels")
async def channel_add(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request, user)
    ctype = str(form.get("type", ""))
    target = str(form.get("target", "")).strip()
    label = str(form.get("label", "")).strip()
    locale = _form_locale(form.get("locale"), user.locale)
    errors = []
    if ctype not in CHANNEL_TYPES:
        errors.append(tr("Unknown channel type."))
    elif not get_notifier(ctype).validate_target(target):
        errors.append(tr("Please enter a valid email address.") if ctype == "email"
                      else tr("Please enter a valid Discord webhook URL."))
    verified = None
    if not errors and ctype == "discord":
        # A Discord webhook is validated by sending a test message (spec §9.3).
        try:
            await run_in_threadpool(send_test, ctype, target, locale)
            verified = utcnow()
        except NotifierError as exc:
            errors.append(tr("The test message could not be sent: %(error)s", error=str(exc)))
    if errors:
        rows = list(db.scalars(select(NotificationChannel).where(NotificationChannel.user_id == user.id)))
        return render(request, "channels.html",
                      {"channels": rows, "types": CHANNEL_TYPES, "errors": errors,
                       "form": {"type": ctype, "target": target, "label": label, "locale": locale}},
                      user, status_code=400)
    db.add(NotificationChannel(user_id=user.id, type=ctype, target=target, label=label, locale=locale,
                               verified_at=verified))
    flash(request, tr("The channel has been added."), "success")
    return redirect(request, "/channels")


@router.post("/channels/{channel_id}/toggle")
async def channel_toggle(channel_id: int, request: Request, user: User = Depends(require_user),
                         db: Session = Depends(get_db)):
    await check_csrf(request)
    channel = _own_channel(db, user, channel_id)
    channel.enabled = not channel.enabled
    return redirect(request, "/channels")


@router.post("/channels/{channel_id}/locale")
async def channel_locale(channel_id: int, request: Request, user: User = Depends(require_user),
                         db: Session = Depends(get_db)):
    await check_csrf(request)
    channel = _own_channel(db, user, channel_id)
    channel.locale = _form_locale((await request.form()).get("locale"), channel.locale)
    flash(request, get_translator(request, user).gettext("The channel language has been saved."), "success")
    return redirect(request, "/channels")


@router.post("/channels/{channel_id}/delete")
async def channel_delete(channel_id: int, request: Request, user: User = Depends(require_user),
                         db: Session = Depends(get_db)):
    await check_csrf(request)
    db.delete(_own_channel(db, user, channel_id))
    flash(request, get_translator(request, user).gettext("The channel has been deleted."), "success")
    return redirect(request, "/channels")


@router.post("/channels/{channel_id}/test", response_class=HTMLResponse)
async def channel_test(channel_id: int, request: Request, user: User = Depends(require_user),
                       db: Session = Depends(get_db)):
    await check_csrf(request)
    channel = _own_channel(db, user, channel_id)
    tr = get_translator(request, user)
    try:
        await run_in_threadpool(send_test, channel.type, channel.target, channel.locale)
    except NotifierError as exc:
        return HTMLResponse(f"<span class='err'>{escape(tr('Failed: %(error)s', error=str(exc)))}</span>")
    channel.verified_at = utcnow()
    return HTMLResponse(f"<span class='ok'>{escape(tr('Test message sent.'))}</span>")
