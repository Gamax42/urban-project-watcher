"""List, map and detail views of announcements, plus the JSON endpoints they use."""

from __future__ import annotations

import math

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from upw.db import utcnow
from upw.geocoding import search_places
from upw.models import Announcement, Municipality, Precision, User
from upw.web import export
from upw.web.common import get_db, get_translator, render, require_user, url
from upw.web.queries import (
    PAGE_SIZE,
    Filters,
    apply_filters,
    is_new,
    locality_options,
    order,
    same_file,
    state,
    today_local,
)

router = APIRouter()


def _filter_context(db: Session, f: Filters) -> dict:
    municipalities = list(db.scalars(select(Municipality).order_by(Municipality.name)))
    return {
        "filters": f,
        "municipalities": municipalities,
        "localities": locality_options(db, f.municipality),
    }


@router.get("/")
def list_view(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    f = Filters.from_params(request.query_params)
    base = apply_filters(select(Announcement), f)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    pages = max(1, math.ceil(total / PAGE_SIZE))
    f.page = min(f.page, pages)
    rows = list(
        db.scalars(
            order(base, f)
            .options(selectinload(Announcement.municipality))
            .offset((f.page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE)
        )
    )
    today = today_local()
    return render(
        request,
        "list.html",
        {
            **_filter_context(db, f),
            "rows": rows,
            "total": total,
            "pages": pages,
            "state": lambda a: state(a, today),
            "is_new": is_new,
            "view": "list",
        },
        user,
    )


@router.get("/map")
def map_view(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    f = Filters.from_params(request.query_params)
    return render(request, "map.html", {**_filter_context(db, f), "view": "map"}, user)


@router.get("/api/announcements.geojson")
def geojson(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    f = Filters.from_params(request.query_params)
    tr = get_translator(request, user)
    stmt = apply_filters(select(Announcement), f).where(Announcement.latitude.is_not(None))
    today = today_local()
    features = []
    for ann in db.scalars(order(stmt, f)):
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [ann.longitude, ann.latitude]},
                "properties": {
                    "id": ann.id,
                    "address": ann.address_raw,
                    "subject": ann.subject,
                    "file_number": ann.file_number_raw,
                    "period": tr("%(start)s to %(end)s", start=tr.format_date(ann.claim_start) or "?",
                                 end=tr.format_date(ann.claim_end) or "?"),
                    "state": "removed" if ann.removed_at else state(ann, today),
                    "approximate": ann.position_precision not in (None, Precision.HOUSE),
                    "url": url(request, f"/announcements/{ann.id}"),
                },
            }
        )
    return JSONResponse({"type": "FeatureCollection", "features": features})


@router.get("/export.{fmt}")
def export_view(fmt: str, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Every announcement matching the current filters (not only the current page), as CSV or JSON."""
    if fmt not in export.FORMATS:
        raise HTTPException(status_code=404)
    f = Filters.from_params(request.query_params)
    stmt = order(apply_filters(select(Announcement), f), f).options(
        selectinload(Announcement.municipality), selectinload(Announcement.addresses))
    today = today_local()
    base = str(request.base_url).rstrip("/")
    anns = list(db.scalars(stmt))
    records = [export.announcement_record(ann, state(ann, today), f"{base}/announcements/{ann.id}") for ann in anns]
    now = utcnow()
    filename = f"urban-projects-{now:%Y%m%d-%H%M}.{fmt}"
    if fmt == "csv":
        body, media_type = export.to_csv(records), "text/csv; charset=utf-8"
    else:
        for record, ann in zip(records, anns):
            record["addresses"] = export.addresses_of(ann)
        body = export.to_json(records, now, f.params(page=1))
        media_type = "application/json; charset=utf-8"
    return Response(body, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/announcements/{ann_id}")
def detail(ann_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    ann = db.get(Announcement, ann_id)
    if ann is None:
        raise HTTPException(status_code=404)
    points = [
        {"lat": a.latitude, "lon": a.longitude, "label": a.raw, "status": a.geocode_status}
        for a in ann.addresses
        if a.latitude is not None
    ]
    if not points and ann.latitude is not None:
        points = [{"lat": ann.latitude, "lon": ann.longitude, "label": ann.address_raw, "status": "manual"}]
    return render(
        request,
        "detail.html",
        {
            "ann": ann,
            "state": state(ann),
            "is_new": is_new(ann),
            "points": points,
            "related": same_file(db, ann),
            "versions": ann.versions,
        },
        user,
    )


@router.get("/api/geocode")
async def geocode_api(request: Request, user: User = Depends(require_user)):
    query = (request.query_params.get("q") or "").strip()
    if len(query) < 3:
        return JSONResponse([])
    try:
        results = await run_in_threadpool(search_places, query)
    except Exception:
        return JSONResponse({"error": "geocoding_unavailable"}, status_code=503)
    return JSONResponse(results)
