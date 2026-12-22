"""Scraper monitoring and admin notifications (spec §4.7).

Run-level problems are tracked as conditions: each is notified once when it appears and
once when it is resolved. Data anomalies of a run are sent as a single digest.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from upw.alerts.dispatch import for_channel
from upw.alerts.notifiers import Message, MessageField, get_notifier
from upw.anomalies import DIGEST_KINDS, LABELS
from upw.db import session_scope, utcnow
from upw.i18n import N_, Translator, translator
from upw.models import Anomaly, MonitorState, Municipality, Role, User
from upw.settings import app_url

log = logging.getLogger(__name__)

class Condition(StrEnum):
    RUN_FAILED = "run_failed"
    NO_ANNOUNCEMENTS = "no_announcements"
    COUNT_DROP = "count_drop"
    NEW_FLOOD = "new_flood"
    REMOVAL_FLOOD = "removal_flood"


CONDITION_TITLES: dict[str, str] = {
    Condition.RUN_FAILED: N_("Data collection failed"),
    Condition.NO_ANNOUNCEMENTS: N_("No announcement found: the site structure may have changed"),
    Condition.COUNT_DROP: N_("The number of announcements dropped sharply"),
    Condition.NEW_FLOOD: N_("Unusually many new announcements: alerts are on hold"),
    Condition.REMOVAL_FLOOD: N_("Unusually many announcements disappeared: removals are on hold"),
}


def notify_admins(build: Callable[[Translator], Message]) -> int:
    """Send a message to every enabled channel of every active admin, in each channel's language."""
    sent = 0
    with session_scope() as s:
        admins = s.scalars(select(User).where(User.role == Role.ADMIN, User.is_active.is_(True))).all()
        targets = [(c.locale, c.include_link, c.type, c.target) for a in admins for c in a.channels if c.enabled]
    for locale, include_link, ctype, target in targets:
        try:
            get_notifier(ctype).send(target, for_channel(build(translator(locale)), include_link))
            sent += 1
        except Exception as exc:
            log.warning("Admin notification via %s failed: %s", ctype, exc)
    return sent


def set_condition(session: Session, key: str, active: bool, details: dict | None = None) -> str | None:
    """Update a monitored condition. Returns 'activated', 'resolved' or None (no transition)."""
    state = session.get(MonitorState, key)
    if state is None:
        state = MonitorState(key=key, active=False)
        session.add(state)
    if active and not state.active:
        state.active, state.since, state.details = True, utcnow(), details or {}
        return "activated"
    if not active and state.active:
        state.active, state.details = False, details or {}
        return "resolved"
    if active:
        state.details = details or {}
    return None


def condition_message(kind: Condition, municipality: str, transition: str,
                      details: dict) -> Callable[[Translator], Message]:
    def build(tr: Translator) -> Message:
        if transition == "activated":
            title = tr("[%(municipality)s] %(problem)s", municipality=municipality,
                       problem=tr(CONDITION_TITLES.get(kind, kind)))
            color = 0xE53935
        else:
            title = tr("[%(municipality)s] Back to normal: %(problem)s", municipality=municipality,
                       problem=tr(CONDITION_TITLES.get(kind, kind)))
            color = 0x43A047
        fields = [MessageField(str(k), str(v)) for k, v in (details or {}).items() if v not in (None, "")]
        url = app_url("/admin/held" if kind == Condition.NEW_FLOOD else "/admin/runs")
        return Message(title=title, fields=fields[:10], url=url, url_label=tr("Open the administration"),
                       color=color)

    return build


def handle_conditions(
    session: Session, municipality: Municipality, conditions: dict[Condition, tuple[bool, dict]]
) -> list[Callable[[Translator], Message]]:
    """Apply condition states; return the messages to send to admins once the caller has committed."""
    pending: list[Callable[[Translator], Message]] = []
    for kind, (active, details) in conditions.items():
        transition = set_condition(session, f"{municipality.code}:{kind}", active, details)
        if transition:
            log.info("Monitoring %s:%s %s", municipality.code, kind, transition)
            pending.append(condition_message(kind, municipality.name, transition, details))
    return pending


def anomaly_digest(session: Session, municipality: Municipality,
                   run_id: int) -> Callable[[Translator], Message] | None:
    """Message listing the anomalies of a run that are worth reporting, or None if there are none."""
    rows = session.scalars(
        select(Anomaly).where(Anomaly.scrape_run_id == run_id, Anomaly.kind.in_(DIGEST_KINDS))
    ).all()
    if not rows:
        return None
    items = [(r.kind, r.details or {}) for r in rows]

    def build(tr: Translator) -> Message:
        lines = []
        for kind, details in items[:15]:
            what = details.get("address") or details.get("label") or details.get("source_id") or ""
            lines.append(f"• {tr(LABELS.get(kind, kind))}: {what}")
        if len(items) > 15:
            lines.append(tr("… and %(count)s more", count=len(items) - 15))
        return Message(
            title=tr("[%(municipality)s] %(count)s new data anomalies", municipality=municipality.name,
                     count=len(items)),
            lines=lines,
            url=app_url("/admin/anomalies"),
            url_label=tr("Review the anomalies"),
            color=0xFB8C00,
        )

    return build
