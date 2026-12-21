"""First-run setup, login, logout and language selection."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from upw import settings
from upw.db import utcnow
from upw.i18n import LOCALES
from upw.models import Role, User
from upw.security import (
    MIN_PASSWORD_LENGTH,
    hash_password,
    is_local_address,
    login_throttle,
    verify_dummy_password,
    verify_password,
)
from upw.web.common import (
    LANG_COOKIE,
    check_csrf,
    client_ip,
    current_user,
    get_db,
    get_translator,
    has_users,
    redirect,
    render,
    request_locale,
    reset_has_users_cache,
    safe_next,
)

router = APIRouter()


def _login(request: Request, user: User) -> None:
    request.session.clear()
    request.session["uid"] = user.id
    request.session["sv"] = user.session_version
    user.last_login_at = utcnow()


def _setup_allowed(request: Request) -> bool:
    """The first-run page creates an administrator: only offer it on the local network, so that
    an instance exposed to the internet before its setup cannot be taken over."""
    return is_local_address(client_ip(request))


@router.get("/setup")
def setup_form(request: Request, db: Session = Depends(get_db)):
    if has_users(db):
        return redirect(request, "/")
    if not _setup_allowed(request):
        return render(request, "setup.html", {"errors": [], "form": {}, "remote": True}, status_code=403)
    return render(request, "setup.html", {"errors": [], "form": {}})


@router.post("/setup")
async def setup_submit(request: Request, db: Session = Depends(get_db)):
    await check_csrf(request)
    if db.scalar(select(func.count(User.id))):
        return redirect(request, "/")
    if not _setup_allowed(request):
        return render(request, "setup.html", {"errors": [], "form": {}, "remote": True}, status_code=403)
    form = await request.form()
    tr = get_translator(request)
    email = str(form.get("email", "")).strip().lower()
    name = str(form.get("display_name", "")).strip()
    password = str(form.get("password", ""))
    errors = _password_errors(tr, password, str(form.get("password_confirm", "")))
    if "@" not in email:
        errors.insert(0, tr("Please enter a valid email address."))
    if errors:
        return render(request, "setup.html", {"errors": errors, "form": {"email": email, "display_name": name}},
                      status_code=400)
    locale = request_locale(request, None)
    user = User(email=email, display_name=name, password_hash=await run_in_threadpool(hash_password, password),
                role=Role.ADMIN, locale=locale)
    db.add(user)
    db.flush()
    reset_has_users_cache()
    _login(request, user)
    return redirect(request, "/")


def _password_errors(tr, password: str, confirm: str) -> list[str]:
    errors = []
    if len(password) < MIN_PASSWORD_LENGTH:
        errors.append(tr("The password must contain at least %(n)s characters.", n=MIN_PASSWORD_LENGTH))
    if password != confirm:
        errors.append(tr("The two passwords do not match."))
    return errors


@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    if not has_users(db):
        return redirect(request, "/setup")
    if current_user(request, db) is not None:
        return redirect(request, "/")
    return render(request, "login.html", {"error": None, "email": ""})


@router.post("/login")
async def login_submit(request: Request, db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request)
    email = str(form.get("email", "")).strip().lower()
    password = str(form.get("password", ""))
    # Throttle per client and per account (the latter resists attempts spread over many IPs).
    keys = (f"ip:{client_ip(request)}", f"account:{email}")
    if any(login_throttle.blocked(k) for k in keys):
        return render(request, "login.html",
                      {"error": tr("Too many failed attempts. Please wait a few minutes."), "email": email},
                      status_code=429)
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    if user is None:
        # Same timing as a real check: do not reveal unknown emails.
        await run_in_threadpool(verify_dummy_password, password)
        valid = False
    else:
        valid = await run_in_threadpool(verify_password, user.password_hash, password) and user.is_active
    if not valid:
        for k in keys:
            login_throttle.failure(k)
        return render(request, "login.html", {"error": tr("Invalid email or password."), "email": email},
                      status_code=401)
    for k in keys:
        login_throttle.success(k)
    _login(request, user)
    return redirect(request, safe_next(str(form.get("next") or "/")))


@router.post("/logout")
async def logout(request: Request):
    await check_csrf(request)
    request.session.clear()
    return redirect(request, "/login")


@router.get("/lang/{code}")
def set_language(request: Request, code: str, db: Session = Depends(get_db)):
    code = code if code in LOCALES else settings.get("general.default_locale")
    user = current_user(request, db)
    if user is not None:
        user.locale = code
    response = redirect(request, safe_next(request.query_params.get("next"), "/login"))
    response.set_cookie(LANG_COOKIE, code, max_age=365 * 24 * 3600, samesite="lax", httponly=True)
    return response
