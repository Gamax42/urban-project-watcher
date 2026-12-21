"""User management: create, change role, deactivate, reset password, delete."""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from upw import settings
from upw.models import Role, User
from upw.security import hash_password
from upw.web.common import check_csrf, flash, get_db, get_translator, redirect, render, require_admin

router = APIRouter()


def _users_page(request: Request, admin: User, db: Session, *, errors: list[str] | None = None,
                form: dict | None = None, temp_password: tuple[str, str] | None = None, status_code: int = 200):
    rows = list(db.scalars(select(User).order_by(User.id)))
    return render(request, "admin/users.html",
                  {"users": rows, "errors": errors or [], "form": form or {}, "temp_password": temp_password},
                  admin, status_code=status_code)


def _get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    return user


def _temporary_password() -> str:
    return secrets.token_urlsafe(9)


@router.get("/users")
def users(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return _users_page(request, admin, db)


@router.post("/users")
async def user_create(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request, admin)
    email = str(form.get("email", "")).strip().lower()
    name = str(form.get("display_name", "")).strip()
    role = Role.ADMIN if form.get("role") == Role.ADMIN else Role.USER
    errors = []
    if "@" not in email:
        errors.append(tr("Please enter a valid email address."))
    elif db.scalar(select(User).where(func.lower(User.email) == email)):
        errors.append(tr("A user with this email address already exists."))
    if errors:
        return _users_page(request, admin, db, errors=errors,
                           form={"email": email, "display_name": name, "role": role}, status_code=400)
    temp = _temporary_password()
    db.add(User(email=email, display_name=name, role=role, password_hash=await run_in_threadpool(hash_password, temp),
                must_change_password=True, locale=settings.get("general.default_locale")))
    db.flush()
    return _users_page(request, admin, db, temp_password=(email, temp))


@router.post("/users/{user_id}/update")
async def user_update(user_id: int, request: Request, admin: User = Depends(require_admin),
                      db: Session = Depends(get_db)):
    await check_csrf(request)
    form = await request.form()
    tr = get_translator(request, admin)
    user = _get_user(db, user_id)
    if user.id == admin.id:
        flash(request, tr("You cannot change your own role or deactivate yourself."), "error")
        return redirect(request, "/admin/users")
    user.role = Role.ADMIN if form.get("role") == Role.ADMIN else Role.USER
    user.is_active = form.get("is_active") in ("1", "on")
    if not user.is_active:
        user.session_version += 1
    flash(request, tr("The user has been updated."), "success")
    return redirect(request, "/admin/users")


@router.post("/users/{user_id}/reset-password")
async def user_reset_password(user_id: int, request: Request, admin: User = Depends(require_admin),
                              db: Session = Depends(get_db)):
    await check_csrf(request)
    user = _get_user(db, user_id)
    temp = _temporary_password()
    user.password_hash = await run_in_threadpool(hash_password, temp)
    user.must_change_password = True
    user.session_version += 1
    db.flush()
    return _users_page(request, admin, db, temp_password=(user.email, temp))


@router.post("/users/{user_id}/delete")
async def user_delete(user_id: int, request: Request, admin: User = Depends(require_admin),
                      db: Session = Depends(get_db)):
    await check_csrf(request)
    tr = get_translator(request, admin)
    user = _get_user(db, user_id)
    if user.id == admin.id:
        flash(request, tr("You cannot delete your own account."), "error")
    else:
        db.delete(user)
        flash(request, tr("The user has been deleted."), "success")
    return redirect(request, "/admin/users")
