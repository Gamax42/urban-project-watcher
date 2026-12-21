"""Administration pages (admins only), all under /admin."""

from __future__ import annotations

from fastapi import APIRouter

from upw.web.routes.admin import anomalies, corrections, held, runs, settings, system, users

router = APIRouter(prefix="/admin")
for module in (users, runs, anomalies, held, corrections, settings, system):
    router.include_router(module.router)
