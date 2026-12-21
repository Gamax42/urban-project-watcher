"""Geocoding with Nominatim (OpenStreetMap), spec §5.

Respects the Nominatim usage policy: at most one request per second, an identifying
User-Agent, and results cached in the database.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from upw import anomalies, progress, settings
from upw.anomalies import AnomalyKind
from upw.connectors import get_connector
from upw.connectors.http import USER_AGENT
from upw.db import session_scope, utcnow
from upw.models import Announcement, AnnouncementAddress, GeocodeCache, GeocodeStatus, Municipality, Precision
from upw.normalize.addresses import SubAddress

log = logging.getLogger(__name__)

MAX_SUBADDRESSES = 5
MAX_ATTEMPTS = 5
MIN_INTERVAL = 1.1  # seconds between requests (policy: max 1 request/second)

_rate_lock = threading.Lock()
_last_call = 0.0
# One geocoding pass at a time (scrape runs and the hourly retry job), so that the same address is
# never looked up twice in parallel.
_pass_lock = threading.Lock()


@dataclass
class GeoPoint:
    lat: float
    lon: float
    precision: Precision
    postcode: str | None
    label: str | None = None


class Nominatim:
    def __init__(self, base_url: str | None = None, client: httpx.Client | None = None, min_interval: float = MIN_INTERVAL):
        self.base_url = (base_url or settings.get("geocoding.nominatim_url")).rstrip("/")
        self.client = client or httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=20.0)
        self.min_interval = min_interval

    def _throttle(self) -> None:
        global _last_call
        with _rate_lock:
            wait = _last_call + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _last_call = time.monotonic()

    def search(self, params: dict[str, Any], use_cache: bool = True) -> list[dict]:
        query = {"format": "jsonv2", "addressdetails": 1, "limit": 5, **params}
        key = hashlib.sha256(json.dumps(query, sort_keys=True).encode()).hexdigest()
        if use_cache:
            with session_scope() as s:
                cached = s.get(GeocodeCache, key)
                if cached is not None:
                    return cached.result or []
        self._throttle()
        resp = self.client.get(f"{self.base_url}/search", params=query)
        resp.raise_for_status()
        result = resp.json()
        if use_cache:
            try:
                with session_scope() as s:
                    s.merge(GeocodeCache(key=key, query=query, result=result, created_at=utcnow()))
            except Exception as exc:  # the cache is an optimisation: never lose the result for it
                log.warning("Could not store the geocoding result in the cache: %s", exc)
        return result


def _precision(hit: dict) -> Precision:
    address = hit.get("address") or {}
    if address.get("house_number"):
        return Precision.HOUSE
    if hit.get("category") == "highway" or hit.get("class") == "highway" or address.get("road"):
        return Precision.STREET
    return Precision.LOCALITY


def _to_point(hit: dict) -> GeoPoint:
    return GeoPoint(
        lat=float(hit["lat"]),
        lon=float(hit["lon"]),
        precision=_precision(hit),
        postcode=(hit.get("address") or {}).get("postcode"),
        label=hit.get("display_name"),
    )


def in_bbox(lat: float, lon: float, bbox: tuple[float, float, float, float]) -> bool:
    min_lon, min_lat, max_lon, max_lat = bbox
    return min_lat <= lat <= max_lat and min_lon <= lon <= max_lon


def geocode_subaddress(
    geo: Nominatim,
    street: str,
    number: str | None,
    postcode: str | None,
    locality: str | None,
    city: str,
    bbox: tuple[float, float, float, float],
) -> tuple[GeoPoint | None, dict | None]:
    """Return (point, out_of_area_hit). Tries progressively looser queries within the territory."""
    viewbox = f"{bbox[0]},{bbox[3]},{bbox[2]},{bbox[1]}"
    bounded = {"countrycodes": "be", "viewbox": viewbox, "bounded": 1}
    street_line = f"{number} {street}" if number else street
    attempts: list[dict[str, Any]] = []
    if postcode or locality:
        attempts.append({"street": street_line, "postalcode": postcode or "", "city": locality or city, **bounded})
    attempts.append({"street": street_line, "city": city, **bounded})
    if number:
        attempts.append({"street": street, "city": city, **bounded})
    attempts.append({"q": f"{street_line}, {postcode or ''} {city}".replace("  ", " "), **bounded})

    for params in attempts:
        hits = geo.search({k: v for k, v in params.items() if v != ""})
        for hit in hits:
            point = _to_point(hit)
            if in_bbox(point.lat, point.lon, bbox):
                return point, None

    # Nothing inside the territory: look outside only to report it (e.g. a homonymous street).
    hits = geo.search({"street": street_line, "countrycodes": "be"})
    for hit in hits:
        point = _to_point(hit)
        if not in_bbox(point.lat, point.lon, bbox):
            return None, {"lat": point.lat, "lon": point.lon, "label": point.label}
    return None, None


def update_primary_point(ann: Announcement) -> bool:
    """Copy the first located sub-address to the announcement. Returns True if it gained a point."""
    if "position" in (ann.field_overrides or {}):
        return False
    had_point = ann.latitude is not None
    for sub in ann.addresses:
        if sub.latitude is not None and sub.longitude is not None:
            ann.latitude, ann.longitude = sub.latitude, sub.longitude
            ann.position_precision = sub.geocode_precision
            return not had_point
    ann.latitude = ann.longitude = None
    ann.position_precision = None
    return False


def geocode_pending(session: Session, geo: Nominatim | None = None, limit: int = 500) -> list[int]:
    """Geocode pending / retryable sub-addresses. Returns ids of announcements that gained a point.

    Waits for a pass already running in another thread, then handles what is left.
    """
    with _pass_lock:
        return _geocode_pending(session, geo or Nominatim(), limit)


def _geocode_pending(session: Session, geo: Nominatim, limit: int) -> list[int]:
    rows = list(
        session.scalars(
            select(AnnouncementAddress)
            .join(Announcement)
            .join(Municipality)
            .where(
                AnnouncementAddress.position < MAX_SUBADDRESSES,
                or_(
                    AnnouncementAddress.geocode_status == GeocodeStatus.PENDING,
                    (AnnouncementAddress.geocode_status == GeocodeStatus.FAILED)
                    & (AnnouncementAddress.geocode_attempts < MAX_ATTEMPTS),
                ),
            )
            .order_by(Announcement.first_seen_at.desc(), AnnouncementAddress.position)
            .limit(limit)
        )
    )
    # Commit after each address: no write lock is held while waiting for Nominatim (the cache
    # and the web interface write in other sessions), and the map fills in progressively.
    session.commit()
    gained: list[int] = []
    located = 0
    if rows:
        log.info("Geocoding %d address(es)", len(rows))
    for index, sub in enumerate(rows):
        progress.current().step("geocoding", index, len(rows))
        ann = sub.announcement
        connector = get_connector(ann.municipality.connector_code)
        number = None
        if sub.numbers:
            number = SubAddress(street=sub.street or "", numbers=list(sub.numbers)).first_number()
        try:
            point, outside = geocode_subaddress(
                geo, sub.street or sub.raw, number, ann.postcode, ann.locality, connector.city, connector.bbox
            )
        except Exception as exc:
            log.warning("Geocoding failed for %r: %s", sub.raw, exc)
            sub.geocode_attempts += 1
            sub.geocode_status = GeocodeStatus.FAILED
            session.commit()
            continue
        sub.geocode_attempts += 1
        sub.geocoded_at = utcnow()
        if point is None:
            log.info("Address not found: %s", sub.raw)
            sub.geocode_status = GeocodeStatus.FAILED
            if outside:
                anomalies.record(
                    session, AnomalyKind.GEOCODE_OUT_OF_AREA,
                    {"address": sub.raw, "found": outside, "source_id": ann.source_id},
                    municipality_id=ann.municipality_id, announcement_id=ann.id,
                    dedupe_key=f"{ann.id}:{sub.raw}",
                )
        else:
            sub.latitude, sub.longitude = point.lat, point.lon
            sub.geocode_precision = point.precision
            exact = point.precision == Precision.HOUSE and (not ann.postcode or point.postcode == ann.postcode)
            sub.geocode_status = GeocodeStatus.OK if exact else GeocodeStatus.APPROXIMATE
            located += 1
            if update_primary_point(ann):
                gained.append(ann.id)
        session.commit()
    if rows:
        progress.current().step("geocoding", len(rows), len(rows))
        log.info("Geocoding done: %d of %d address(es) located", located, len(rows))
    return gained


def search_places(query: str, limit: int = 5) -> list[dict]:
    """Free-form search for the alert form (country-limited, not bounded)."""
    geo = Nominatim()
    hits = geo.search({"q": query, "countrycodes": "be", "limit": limit})
    return [{"lat": float(h["lat"]), "lon": float(h["lon"]), "label": h.get("display_name")} for h in hits]
