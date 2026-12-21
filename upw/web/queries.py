"""Announcement filters shared by the list, the map and the GeoJSON API (spec §7.2)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.orm import Session

from upw.db import utcnow
from upw.i18n import display_timezone
from upw.models import Announcement
from upw.normalize.text import normalize_text

NEW_BADGE_DAYS = 7
PAGE_SIZE = 50


def today_local() -> date:
    return datetime.now(display_timezone()).date()


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@dataclass
class Filters:
    address: str = ""
    subject: str = ""
    date_field: str = "detected"  # detected | start | end
    date_from: date | None = None
    date_to: date | None = None
    ongoing: bool = False
    municipality: int | None = None
    locality: str = ""
    hide_removed: bool = False
    sort: str = "detected"  # detected | start | end
    direction: str = "desc"  # asc | desc
    page: int = 1

    @classmethod
    def from_params(cls, params) -> Filters:
        def get(name: str) -> str:
            return (params.get(name) or "").strip()

        try:
            page = max(1, int(get("page") or 1))
        except ValueError:
            page = 1
        try:
            municipality = int(get("municipality")) if get("municipality") else None
        except ValueError:
            municipality = None
        date_field = get("date_field") if get("date_field") in ("detected", "start", "end") else "detected"
        sort = get("sort") if get("sort") in ("detected", "start", "end") else "detected"
        direction = get("dir") if get("dir") in ("asc", "desc") else "desc"
        return cls(
            address=get("address"),
            subject=get("subject"),
            date_field=date_field,
            date_from=_parse_date(get("date_from")),
            date_to=_parse_date(get("date_to")),
            ongoing=get("ongoing") in ("1", "on", "true"),
            municipality=municipality,
            locality=get("locality"),
            hide_removed=get("hide_removed") in ("1", "on", "true"),
            sort=sort,
            direction=direction,
            page=page,
        )

    def params(self, **overrides) -> dict[str, str]:
        out: dict[str, str] = {}
        values = asdict(self) | overrides
        defaults = {f.name: f.default for f in fields(self)}
        for key, value in values.items():
            if value in (None, "", False) or value == defaults.get(key):
                continue
            name = "dir" if key == "direction" else key
            out[name] = "1" if value is True else (value.isoformat() if isinstance(value, date) else str(value))
        return out

    def sort_link(self, column: str) -> str:
        """Query string of a column header: sort by it, or reverse the order if already sorted by it."""
        if self.sort == column:
            direction = "asc" if self.direction == "desc" else "desc"
        else:
            direction = "desc"
        return self.query_string(sort=column, direction=direction, page=1)

    def query_string(self, **overrides) -> str:
        params = self.params(**overrides)
        return ("?" + urlencode(params)) if params else ""

    @property
    def active(self) -> bool:
        return bool(self.params(page=1, sort="detected", direction="desc"))


def apply_filters(stmt: Select, f: Filters) -> Select:
    if f.address:
        stmt = stmt.where(Announcement.address_normalized.contains(normalize_text(f.address)))
    if f.subject:
        stmt = stmt.where(Announcement.subject_normalized.contains(normalize_text(f.subject)))
    if f.municipality:
        stmt = stmt.where(Announcement.municipality_id == f.municipality)
    if f.locality:
        stmt = stmt.where(Announcement.locality_key == f.locality)
    if f.hide_removed:
        stmt = stmt.where(Announcement.removed_at.is_(None))
    if f.ongoing:
        today = today_local()
        stmt = stmt.where(Announcement.claim_start <= today, Announcement.claim_end >= today)
    if f.date_from or f.date_to:
        if f.date_field == "detected":
            if f.date_from:
                stmt = stmt.where(Announcement.first_seen_at >= datetime.combine(f.date_from, datetime.min.time())
                                  - _utc_offset())
            if f.date_to:
                stmt = stmt.where(Announcement.first_seen_at < datetime.combine(f.date_to + timedelta(days=1),
                                                                                datetime.min.time()) - _utc_offset())
        else:
            column = Announcement.claim_start if f.date_field == "start" else Announcement.claim_end
            if f.date_from:
                stmt = stmt.where(column >= f.date_from)
            if f.date_to:
                stmt = stmt.where(column <= f.date_to)
    return stmt


def _utc_offset() -> timedelta:
    return datetime.now(display_timezone()).utcoffset() or timedelta()


def order(stmt: Select, f: Filters) -> Select:
    """Sort by the chosen column; announcements without a date always come last."""
    if f.sort in ("start", "end"):
        column = Announcement.claim_start if f.sort == "start" else Announcement.claim_end
        key = column.asc() if f.direction == "asc" else column.desc()
        return stmt.order_by(key.nulls_last(), Announcement.id.asc() if f.direction == "asc" else Announcement.id.desc())
    if f.direction == "asc":
        return stmt.order_by(Announcement.first_seen_at.asc(), Announcement.claim_start.asc().nulls_last(),
                             Announcement.id.asc())
    return stmt.order_by(Announcement.first_seen_at.desc(), Announcement.claim_start.desc().nulls_last(),
                         Announcement.id.desc())


def state(ann: Announcement, today: date | None = None) -> str:
    """ongoing | upcoming | ended | unknown (claim period state)."""
    today = today or today_local()
    if ann.claim_start and ann.claim_end:
        if ann.claim_start <= today <= ann.claim_end:
            return "ongoing"
        if today < ann.claim_start:
            return "upcoming"
        return "ended"
    if ann.claim_end and ann.claim_end < today:
        return "ended"
    return "unknown"


def is_new(ann: Announcement) -> bool:
    return not ann.initial_import and utcnow() - ann.first_seen_at < timedelta(days=NEW_BADGE_DAYS)


def locality_options(db: Session, municipality: int | None = None) -> list[tuple[str, str]]:
    stmt = select(Announcement.locality_key, Announcement.locality).where(Announcement.locality_key.is_not(None))
    if municipality:
        stmt = stmt.where(Announcement.municipality_id == municipality)
    best: dict[str, str] = {}
    for key, label in db.execute(stmt.distinct()):
        if not key or not label:
            continue
        current = best.get(key)
        # Prefer the spelling with accents and mixed case ("Liège" over "LIEGE").
        score = (sum(ord(c) > 127 for c in label), not label.isupper())
        if current is None or score > (sum(ord(c) > 127 for c in current), not current.isupper()):
            best[key] = label
    return sorted(best.items(), key=lambda kv: kv[1].lower())


def same_file(db: Session, ann: Announcement) -> list[Announcement]:
    if not ann.file_number_key:
        return []
    return list(
        db.scalars(
            select(Announcement)
            .where(
                Announcement.municipality_id == ann.municipality_id,
                Announcement.file_number_key == ann.file_number_key,
                Announcement.id != ann.id,
            )
            .order_by(Announcement.claim_start.desc().nulls_last())
        )
    )


def unlocated_filter():
    return and_(Announcement.latitude.is_(None), or_(Announcement.removed_at.is_(None), Announcement.removed_at > utcnow() - timedelta(days=90)))
