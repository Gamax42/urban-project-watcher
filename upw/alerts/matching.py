"""Alert matching (spec §9.1, §9.2)."""

from __future__ import annotations

import math
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from upw.db import utcnow
from upw.models import Alert, Announcement, MatchType, Notification, NotificationStatus
from upw.normalize.addresses import match_candidates
from upw.normalize.text import contains_sequence, street_tokens

EARTH_RADIUS_M = 6_371_000
# Late geocoding (retry or manual fix) may still trigger radius alerts within this window.
LATE_MATCH_WINDOW = timedelta(days=30)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def query_tokens(query: str | None) -> list[str]:
    return street_tokens(query)


def text_matches(query_normalized: str | None, ann: Announcement) -> bool:
    needle = (query_normalized or "").split()
    if not needle:
        return False
    subs = [(a.street, list(a.numbers or [])) for a in ann.addresses]
    return any(contains_sequence(candidate, needle) for candidate in match_candidates(ann.address_raw, subs))


def points_of(ann: Announcement) -> list[tuple[float, float]]:
    points = [(a.latitude, a.longitude) for a in ann.addresses if a.latitude is not None and a.longitude is not None]
    if ann.latitude is not None and ann.longitude is not None and (ann.latitude, ann.longitude) not in points:
        points.append((ann.latitude, ann.longitude))
    return points


def radius_matches(alert: Alert, ann: Announcement) -> bool:
    if alert.latitude is None or alert.longitude is None or not alert.radius_m:
        return False
    return any(haversine_m(alert.latitude, alert.longitude, lat, lon) <= alert.radius_m for lat, lon in points_of(ann))


def alert_matches(alert: Alert, ann: Announcement) -> bool:
    if alert.municipality_id is not None and alert.municipality_id != ann.municipality_id:
        return False
    if alert.match_type == MatchType.TEXT:
        return text_matches(alert.query_normalized, ann)
    if alert.match_type == MatchType.RADIUS:
        return radius_matches(alert, ann)
    return False


def distance_m(alert: Alert, ann: Announcement) -> float | None:
    """Distance from a radius alert's centre to the announcement's closest point, if both are known."""
    if alert.latitude is None or alert.longitude is None:
        return None
    distances = [haversine_m(alert.latitude, alert.longitude, lat, lon) for lat, lon in points_of(ann)]
    return min(distances) if distances else None


def current_matches(session: Session, alert: Alert) -> list[Announcement]:
    """Every announcement the alert matches today, whatever its age or state.

    Used to preview an alert. Unlike `evaluate_announcement`, it ignores the alert creation date,
    the late-match window and the initial import: those only decide whether a notification is sent.
    """
    query = select(Announcement).options(selectinload(Announcement.addresses))
    if alert.municipality_id is not None:
        query = query.where(Announcement.municipality_id == alert.municipality_id)
    matches = [ann for ann in session.scalars(query) if alert_matches(alert, ann)]
    matches.sort(key=lambda a: a.first_seen_at, reverse=True)
    return matches


def evaluate_announcement(session: Session, ann: Announcement, held: bool = False) -> int:
    """Create notifications for every matching alert/channel. Idempotent. Returns how many were created."""
    if not ann.alert_eligible or ann.initial_import:
        return 0
    if utcnow() - ann.first_seen_at > LATE_MATCH_WINDOW:
        return 0
    alerts = session.scalars(
        select(Alert).where(
            Alert.enabled.is_(True),
            # An alert only concerns announcements detected after it was created.
            Alert.created_at <= ann.first_seen_at,
            or_(Alert.municipality_id.is_(None), Alert.municipality_id == ann.municipality_id),
        )
    ).all()
    created = 0
    for alert in alerts:
        if not alert.user.is_active or not alert_matches(alert, ann):
            continue
        for channel in alert.channels:
            if not channel.enabled:
                continue
            exists = session.scalar(
                select(Notification.id).where(
                    Notification.alert_id == alert.id,
                    Notification.announcement_id == ann.id,
                    Notification.channel_id == channel.id,
                )
            )
            if exists:
                continue
            session.add(
                Notification(
                    alert_id=alert.id,
                    announcement_id=ann.id,
                    channel_id=channel.id,
                    status=NotificationStatus.HELD if held else NotificationStatus.PENDING,
                )
            )
            created += 1
    session.flush()
    return created
