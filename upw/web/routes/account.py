"""User self-service: profile and password."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from upw.i18n import LOCALES
from upw.models import User
from upw.security import MIN_PASSWORD_LENGTH, hash_password, verify_password
from upw.web.common import check_csrf, flash, get_db, get_translator, redirect, render, require_user

router = APIRouter()


@router.get("/account")
def account(request: Request, user: User = Depends(require_user)):
    return render(request, "account.html", {"errors": []}, user)


@router.post("/account")
async def account_save(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    user = db.merge(user)
    user.display_name = str(form.get("display_name", "")).strip()
    locale = str(form.get("locale", ""))
    if locale in LOCALES:
        user.locale = locale
    db.flush()
    request.state.user = user
    flash(request, get_translator(request, user).gettext("Your profile has been saved."), "success")
    return redirect(request, "/account")


@router.get("/account/password")
def password_form(request: Request, user: User = Depends(require_user)):
    return render(request, "password.html", {"errors": []}, user)


@router.post("/account/password")
async def password_save(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request, user)
    user = db.merge(user)
    current = str(form.get("current_password", ""))
    new = str(form.get("password", ""))
    errors = []
    # Argon2 takes tens of milliseconds: keep it off the event loop.
    if not await run_in_threadpool(verify_password, user.password_hash, current):
        errors.append(tr("The current password is incorrect."))
    if len(new) < MIN_PASSWORD_LENGTH:
        errors.append(tr("The password must contain at least %(n)s characters.", n=MIN_PASSWORD_LENGTH))
    if new != str(form.get("password_confirm", "")):
        errors.append(tr("The two passwords do not match."))
    if errors:
        return render(request, "password.html", {"errors": errors}, user, status_code=400)
    user.password_hash = await run_in_threadpool(hash_password, new)
    user.must_change_password = False
    user.session_version += 1
    db.flush()
    request.session["sv"] = user.session_version
    flash(request, tr("Your password has been changed."), "success")
    return redirect(request, "/account")
