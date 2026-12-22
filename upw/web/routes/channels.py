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
from upw import settings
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


def _page(request: Request, db: Session, user: User, errors: list[str], form: dict, status_code: int = 200):
    rows = list(db.scalars(select(NotificationChannel).where(NotificationChannel.user_id == user.id)))
    # Without an external URL there is no link to add, so the option cannot be turned on.
    return render(request, "channels.html",
                  {"channels": rows, "types": CHANNEL_TYPES, "errors": errors, "form": form,
                   "links_available": bool(settings.external_url())}, user, status_code=status_code)


@router.get("/channels")
def channels(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _page(request, db, user, [], {"locale": user.locale, "include_link": True})


@router.post("/channels")
async def channel_add(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request, user)
    ctype = str(form.get("type", ""))
    target = str(form.get("target", "")).strip()
    label = str(form.get("label", "")).strip()
    locale = _form_locale(form.get("locale"), user.locale)
    # The box cannot be ticked without an external URL; the channel then keeps the default (on),
    # which only takes effect once an administrator sets the URL.
    include_link = bool(form.get("include_link")) if settings.external_url() else True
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
            await run_in_threadpool(send_test, ctype, target, locale, include_link)
            verified = utcnow()
        except NotifierError as exc:
            errors.append(tr("The test message could not be sent: %(error)s", error=str(exc)))
    if errors:
        return _page(request, db, user, errors, {"type": ctype, "target": target, "label": label, "locale": locale,
                                                 "include_link": include_link}, status_code=400)
    db.add(NotificationChannel(user_id=user.id, type=ctype, target=target, label=label, locale=locale,
                               include_link=include_link, verified_at=verified))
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


@router.post("/channels/{channel_id}/link")
async def channel_link(channel_id: int, request: Request, user: User = Depends(require_user),
                       db: Session = Depends(get_db)):
    await check_csrf(request)
    channel = _own_channel(db, user, channel_id)
    if settings.external_url():  # the option is locked while no external URL is configured
        channel.include_link = bool((await request.form()).get("include_link"))
        flash(request, get_translator(request, user).gettext("The channel has been saved."), "success")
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
        await run_in_threadpool(send_test, channel.type, channel.target, channel.locale, channel.include_link)
    except NotifierError as exc:
        return HTMLResponse(f"<span class='err'>{escape(tr('Failed: %(error)s', error=str(exc)))}</span>")
    channel.verified_at = utcnow()
    return HTMLResponse(f"<span class='ok'>{escape(tr('Test message sent.'))}</span>")
