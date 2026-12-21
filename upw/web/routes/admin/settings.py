"""Application settings page (definitions and labels live in ``upw.settings``)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from markupsafe import escape

from upw import scheduler, settings
from upw.alerts.dispatch import send_test
from upw.alerts.notifiers import NotifierError
from upw.i18n import LOCALES
from upw.logging_setup import set_level
from upw.models import User
from upw.web.common import check_csrf, flash, get_translator, redirect, render, require_admin

router = APIRouter()


def _settings_context(errors: list[str] | None = None) -> dict:
    sections: dict[str, list] = {section: [] for section in settings.SECTION_LABELS}
    for defn in settings.SETTINGS:
        value = settings.get(defn.key)
        sections[defn.section].append({
            "defn": defn,
            "value": ", ".join(value) if isinstance(value, list) else value,
            "locked": settings.is_env_locked(defn.key),
            "env": settings.env_name(defn.key),
        })
    return {"sections": sections, "errors": errors or [], "section_labels": settings.SECTION_LABELS,
            "choice_labels": settings.CHOICE_LABELS}


@router.get("/settings")
def settings_view(request: Request, admin: User = Depends(require_admin)):
    return render(request, "admin/settings.html", _settings_context(), admin)


def _submitted_value(defn: settings.SettingDef, form) -> str | None:
    """Raw value of a setting in the form, or None to leave the setting unchanged."""
    field = defn.key.replace(".", "__")
    if defn.kind == "bool":
        return "1" if form.get(field) in ("1", "on") else "0"  # an unchecked box is not submitted
    raw = form.get(field)
    if defn.kind == "secret" and not raw:
        return None  # empty = keep the stored secret
    return raw


@router.post("/settings")
async def settings_save(request: Request, admin: User = Depends(require_admin)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request, admin)
    values: dict = {}
    errors: list[str] = []
    for defn in settings.SETTINGS:
        if settings.is_env_locked(defn.key):
            continue
        raw = _submitted_value(defn, form)
        if raw is None:
            continue
        try:
            values[defn.key] = settings.coerce(defn, raw)
        except (ValueError, TypeError):
            errors.append(tr("Invalid value for %(setting)s.", setting=defn.key))
    if values.get("general.default_locale") not in (None, *LOCALES):
        errors.append(tr("Invalid value for %(setting)s.", setting="general.default_locale"))
    if errors:
        return render(request, "admin/settings.html", _settings_context(errors), admin, status_code=400)
    before = {d.key: settings.get(d.key) for d in settings.SETTINGS if d.restart}
    settings.set_many(values)
    set_level(settings.get("system.log_level"))
    await run_in_threadpool(scheduler.reschedule)
    flash(request, tr("The settings have been saved."), "success")
    if any(settings.get(k) != v for k, v in before.items()):
        flash(request, tr("Some changes only apply after a restart of the application."), "warning")
    return redirect(request, "/admin/settings")


@router.post("/settings/test-email", response_class=HTMLResponse)
async def settings_test_email(request: Request, admin: User = Depends(require_admin)):
    await check_csrf(request)
    tr = get_translator(request, admin)
    try:
        await run_in_threadpool(send_test, "email", admin.email, admin.locale)
    except NotifierError as exc:
        return HTMLResponse(f"<span class='err'>{escape(tr('Failed: %(error)s', error=str(exc)))}</span>")
    return HTMLResponse(f"<span class='ok'>{escape(tr('Test email sent to %(email)s.', email=admin.email))}</span>")
