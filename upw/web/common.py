"""Shared web helpers: templates, current user, CSRF, flash messages, URLs."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from upw import __version__, settings
from upw.db import new_session
from upw.i18n import LOCALE_NAMES, LOCALES, Translator, negotiate, normalize_locale
from upw.models import Role, User
from upw.paths import PACKAGE_DIR
from upw.security import is_local_address

LANG_COOKIE = "upw_lang"

templates = Environment(
    loader=FileSystemLoader(str(PACKAGE_DIR / "web" / "templates")),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


class LoginRequired(Exception):
    pass


class SetupRequired(Exception):
    pass


class PasswordChangeRequired(Exception):
    pass


def get_db() -> Iterator[Session]:
    session = new_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def url(request: Request, path: str) -> str:
    """Root-relative URL honouring the URL base (sub-path) the app is mounted under."""
    return f"{request.scope.get('root_path', '')}{path}"


def redirect(request: Request, path: str, status_code: int = 303) -> RedirectResponse:
    return RedirectResponse(url(request, path), status_code=status_code)


def safe_next(value: str | None, default: str = "/") -> str:
    """A local path to go back to after login or a language change (no open redirect).

    Browsers treat ``//host`` and ``/\\host`` as other sites, so both are refused, as are
    control characters.
    """
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return default
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return default
    return value


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


_has_users_cache: bool = False


def has_users(db: Session) -> bool:
    global _has_users_cache
    if not _has_users_cache:
        _has_users_cache = bool(db.scalar(select(func.count(User.id))))
    return _has_users_cache


def reset_has_users_cache() -> None:
    global _has_users_cache
    _has_users_cache = False


_UNSET = object()


def current_user(request: Request, db: Session) -> User | None:
    """The logged-in user, looked up once per request and kept on ``request.state``."""
    cached = getattr(request.state, "user", _UNSET)
    if cached is not _UNSET:
        return cached
    user: User | None = None
    uid = request.session.get("uid")
    if uid is not None:
        candidate = db.get(User, uid)
        if candidate and candidate.is_active and request.session.get("sv") == candidate.session_version:
            user = candidate
    if user is None and settings.get("security.auth_mode") == "disabled_for_local" and is_local_address(
        client_ip(request)
    ):
        user = db.scalar(
            select(User).where(User.role == Role.ADMIN, User.is_active.is_(True)).order_by(User.id).limit(1)
        )
    request.state.user = user
    return user


def require_user(request: Request, db: Session = Depends(get_db)) -> User:
    if not has_users(db):
        raise SetupRequired()
    user = current_user(request, db)
    if user is None:
        raise LoginRequired()
    if user.must_change_password and request.url.path not in (
        url(request, "/account/password"), url(request, "/logout")
    ):
        raise PasswordChangeRequired()
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403)
    return user


def request_locale(request: Request, user: User | None) -> str:
    if user is not None:
        return normalize_locale(user.locale, settings.get("general.default_locale"))
    default = settings.get("general.default_locale")
    cookie = request.cookies.get(LANG_COOKIE)
    if cookie:
        return normalize_locale(cookie, default)
    return negotiate(request.headers.get("accept-language"), default)


def get_translator(request: Request, user: User | None = None) -> Translator:
    return Translator(request_locale(request, user))


# ----------------------------------------------------------------------------- CSRF
def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


async def check_csrf(request: Request) -> None:
    expected = request.session.get("csrf")
    supplied = request.headers.get("x-csrf-token")
    if not supplied:
        form = await request.form()
        supplied = form.get("csrf_token")  # type: ignore[assignment]
    if not expected or not supplied or not secrets.compare_digest(str(expected), str(supplied)):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")


# ----------------------------------------------------------------------------- flash
def flash(request: Request, message: str, level: str = "info") -> None:
    messages = request.session.get("flash", [])
    messages.append([level, message])
    request.session["flash"] = messages


def pop_flash(request: Request) -> list[list[str]]:
    return request.session.pop("flash", [])


# ----------------------------------------------------------------------------- render
def render(
    request: Request,
    template: str,
    context: dict[str, Any] | None = None,
    user: User | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    if user is None:
        user = getattr(request.state, "user", None)
    tr = get_translator(request, user)
    ctx: dict[str, Any] = {
        "request": request,
        "user": user,
        "tr": tr,
        "_": tr.gettext,
        "ngettext": tr.ngettext,
        "fmt_date": tr.format_date,
        "fmt_dt": tr.format_datetime,
        "fmt_time": tr.format_time,
        "fmt_num": tr.format_number,
        "url": lambda path: url(request, path),
        "csrf_token": csrf_token(request),
        "flashes": pop_flash(request),
        "locale": tr.locale,
        "locales": [(code, LOCALE_NAMES[code]) for code in LOCALES],
        "version": __version__,
        "external_url_missing": not settings.external_url(),
        "full_scrape_disabled": not settings.get("scraping.full_enabled"),
    }
    if context:
        ctx.update(context)
    html = templates.get_template(template).render(ctx)
    return HTMLResponse(html, status_code=status_code)
