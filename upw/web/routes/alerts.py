"""The user's alerts: create, edit, preview, test and delete (spec §9)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from markupsafe import escape
from sqlalchemy import select
from sqlalchemy.orm import Session

from upw.alerts.dispatch import send_alert_test
from upw.alerts.matching import current_matches, distance_m, query_tokens
from upw.alerts.notifiers import NotifierError
from upw.models import Alert, MatchType, Municipality, Notification, NotificationChannel, User
from upw.web.common import check_csrf, flash, get_db, get_translator, redirect, render, require_user, url
from upw.web.queries import is_new, state

router = APIRouter()

RADIUS_CHOICES = (100, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000)
DEFAULT_RADIUS = 300


def _own_alert(db: Session, user: User, alert_id: int) -> Alert:
    alert = db.get(Alert, alert_id)
    if alert is None or alert.user_id != user.id:
        raise HTTPException(status_code=404)
    return alert


@router.get("/alerts")
def alerts(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    rows = list(db.scalars(select(Alert).where(Alert.user_id == user.id).order_by(Alert.id)))
    recent = list(
        db.scalars(
            select(Notification)
            .join(Alert)
            .where(Alert.user_id == user.id)
            .order_by(Notification.id.desc())
            .limit(30)
        )
    )
    return render(request, "alerts.html", {"alerts": rows, "recent": recent}, user)


def _alert_form_context(db: Session, user: User, alert: Alert | None, form: dict, errors: list[str]) -> dict:
    return {
        "alert": alert,
        "form": form,
        "errors": errors,
        "channels": list(db.scalars(select(NotificationChannel).where(NotificationChannel.user_id == user.id))),
        "municipalities": list(db.scalars(select(Municipality).order_by(Municipality.name))),
        "radius_choices": RADIUS_CHOICES,
    }


def _alert_to_form(alert: Alert) -> dict:
    return {
        "name": alert.name,
        "match_type": alert.match_type,
        "query_text": alert.query_text or "",
        "center_label": alert.center_label or "",
        "latitude": "" if alert.latitude is None else str(alert.latitude),
        "longitude": "" if alert.longitude is None else str(alert.longitude),
        "radius_m": str(alert.radius_m or DEFAULT_RADIUS),
        "municipality_id": str(alert.municipality_id or ""),
        "channel_ids": [str(c.id) for c in alert.channels],
        "enabled": alert.enabled,
    }


@router.get("/alerts/new")
def alert_new(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    q = request.query_params
    form = {
        "name": q.get("name", ""),
        "match_type": MatchType.RADIUS if q.get("lat") else MatchType.TEXT,
        "query_text": q.get("query", ""),
        "center_label": q.get("label", ""),
        "latitude": q.get("lat", ""),
        "longitude": q.get("lon", ""),
        "radius_m": str(DEFAULT_RADIUS),
        "municipality_id": q.get("municipality", ""),
        "channel_ids": [str(c.id) for c in user.channels if c.enabled],
        "enabled": True,
    }
    return render(request, "alert_form.html", _alert_form_context(db, user, None, form, []), user)


@router.get("/alerts/{alert_id}")
def alert_detail(alert_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Preview an alert: every announcement it matches right now (spec §9.1)."""
    alert = _own_alert(db, user, alert_id)
    rows = [{"ann": ann, "state": state(ann), "distance": distance_m(alert, ann) if alert.match_type == MatchType.RADIUS
             else None} for ann in current_matches(db, alert)]
    notified = set(db.scalars(select(Notification.announcement_id).where(Notification.alert_id == alert.id)))
    points = [{"lat": r["ann"].latitude, "lon": r["ann"].longitude,
               "state": "removed" if r["ann"].removed_at else r["state"],
               "label": r["ann"].address_raw or r["ann"].file_number_raw or "",
               "url": url(request, f"/announcements/{r['ann'].id}")}
              for r in rows if r["ann"].latitude is not None and r["ann"].longitude is not None]
    circle = ({"lat": alert.latitude, "lon": alert.longitude, "radius": alert.radius_m}
              if alert.match_type == MatchType.RADIUS and alert.latitude is not None else None)
    return render(request, "alert_detail.html",
                  {"alert": alert, "rows": rows, "notified": notified, "points": points, "circle": circle,
                   "is_new": is_new}, user)


@router.post("/alerts/{alert_id}/test", response_class=HTMLResponse)
async def alert_test(alert_id: int, request: Request, user: User = Depends(require_user),
                     db: Session = Depends(get_db)):
    """Send the alert's real message for its latest match to its channels, without recording anything."""
    await check_csrf(request)
    alert = _own_alert(db, user, alert_id)
    tr = get_translator(request, user)
    matches = current_matches(db, alert)
    channels = [c for c in alert.channels if c.enabled]
    if not matches:
        return HTMLResponse(f"<span class='err'>{escape(tr('No announcement matches this alert yet.'))}</span>")
    if not channels:
        return HTMLResponse(f"<span class='err'>{escape(tr('This alert has no enabled notification channel.'))}</span>")
    ann = matches[0]
    results = []
    for channel in channels:
        name = channel.label or (tr("Email") if channel.type == "email" else "Discord")
        try:
            await run_in_threadpool(send_alert_test, channel, ann, alert.name, channel.locale)
        except NotifierError as exc:
            results.append(f"<span class='err'>{escape(tr('%(channel)s: failed: %(error)s', channel=name, error=str(exc)))}</span>")
        else:
            results.append(f"<span class='ok'>{escape(tr('%(channel)s: sent', channel=name))}</span>")
    intro = escape(tr("Example: %(address)s", address=ann.address_raw or ann.file_number_raw or "?"))
    return HTMLResponse(f"<span class='muted'>{intro}</span> · " + " · ".join(results))


@router.get("/alerts/{alert_id}/edit")
def alert_edit(alert_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    alert = _own_alert(db, user, alert_id)
    return render(request, "alert_form.html", _alert_form_context(db, user, alert, _alert_to_form(alert), []), user)


async def _save_alert(request: Request, user: User, db: Session, alert: Alert | None):
    await check_csrf(request)
    raw = await request.form()
    tr = get_translator(request, user)
    form = {
        "name": str(raw.get("name", "")).strip(),
        "match_type": str(raw.get("match_type", MatchType.TEXT)),
        "query_text": str(raw.get("query_text", "")).strip(),
        "center_label": str(raw.get("center_label", "")).strip(),
        "latitude": str(raw.get("latitude", "")).strip(),
        "longitude": str(raw.get("longitude", "")).strip(),
        "radius_m": str(raw.get("radius_m", DEFAULT_RADIUS)),
        "municipality_id": str(raw.get("municipality_id", "")),
        "channel_ids": [str(v) for v in raw.getlist("channel_ids")],
        "enabled": raw.get("enabled") in ("1", "on"),
    }
    errors: list[str] = []
    lat = lon = None
    radius = DEFAULT_RADIUS
    if form["match_type"] not in tuple(MatchType):
        form["match_type"] = MatchType.TEXT
    if form["match_type"] == MatchType.TEXT:
        if not query_tokens(form["query_text"]):
            errors.append(tr("Please enter a street name or an address."))
    else:
        try:
            lat, lon = float(form["latitude"]), float(form["longitude"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except ValueError:
            errors.append(tr("Please choose a point on the map or search for an address."))
        try:
            radius = int(form["radius_m"])
        except ValueError:
            radius = DEFAULT_RADIUS
        radius = min(5000, max(100, radius))
    own_channels = {str(c.id): c for c in db.scalars(select(NotificationChannel)
                                                     .where(NotificationChannel.user_id == user.id))}
    selected = [own_channels[cid] for cid in form["channel_ids"] if cid in own_channels]
    municipality_id = int(form["municipality_id"]) if form["municipality_id"].isdigit() else None
    if errors:
        return render(request, "alert_form.html", _alert_form_context(db, user, alert, form, errors), user,
                      status_code=400)

    if alert is None:
        alert = Alert(user_id=user.id)
        db.add(alert)
    alert.name = form["name"] or (form["query_text"] if form["match_type"] == MatchType.TEXT else form["center_label"]) \
        or tr("My alert")
    alert.match_type = form["match_type"]
    alert.enabled = form["enabled"]
    alert.municipality_id = municipality_id
    if form["match_type"] == MatchType.TEXT:
        alert.query_text = form["query_text"]
        alert.query_normalized = " ".join(query_tokens(form["query_text"]))
        alert.latitude = alert.longitude = alert.radius_m = None
        alert.center_label = None
    else:
        alert.query_text = alert.query_normalized = None
        alert.latitude, alert.longitude, alert.radius_m = lat, lon, radius
        alert.center_label = form["center_label"] or f"{lat:.5f}, {lon:.5f}"
    alert.channels = selected
    db.flush()
    flash(request, tr("The alert has been saved."), "success")
    if not selected:
        flash(request, tr("This alert has no notification channel: you will not be notified."), "warning")
    return redirect(request, f"/alerts/{alert.id}")


@router.post("/alerts/new")
async def alert_create(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return await _save_alert(request, user, db, None)


@router.post("/alerts/{alert_id}/edit")
async def alert_update(alert_id: int, request: Request, user: User = Depends(require_user),
                       db: Session = Depends(get_db)):
    return await _save_alert(request, user, db, _own_alert(db, user, alert_id))


@router.post("/alerts/{alert_id}/delete")
async def alert_delete(alert_id: int, request: Request, user: User = Depends(require_user),
                       db: Session = Depends(get_db)):
    await check_csrf(request)
    db.delete(_own_alert(db, user, alert_id))
    flash(request, get_translator(request, user).gettext("The alert has been deleted."), "success")
    return redirect(request, "/alerts")
