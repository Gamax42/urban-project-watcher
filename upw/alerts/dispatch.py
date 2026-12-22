"""Notification delivery: groups matches per announcement and channel, retries failures (spec §9.2)."""

from __future__ import annotations

import logging
import threading
from collections import defaultdict

from sqlalchemy import select

from upw.alerts.notifiers import Message, MessageField, get_notifier
from upw.db import session_scope, utcnow
from upw.i18n import Translator, translator
from upw.models import Announcement, Notification, NotificationChannel, NotificationStatus, Precision
from upw.settings import app_url

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3

_dispatch_lock = threading.Lock()


def period_text(tr: Translator, ann: Announcement) -> str:
    if ann.claim_start or ann.claim_end:
        return tr("%(start)s to %(end)s", start=tr.format_date(ann.claim_start) or "?",
                  end=tr.format_date(ann.claim_end) or "?")
    return tr("Unknown")


def osm_url(lat: float, lon: float) -> str:
    """OpenStreetMap link with a marker on the point."""
    return f"https://www.openstreetmap.org/?mlat={lat:.6f}&mlon={lon:.6f}#map=18/{lat:.6f}/{lon:.6f}"


def announcement_message(tr: Translator, ann: Announcement, alert_names: list[str]) -> Message:
    fields = [
        MessageField(tr("Address"), ann.address_raw or tr("Unknown")),
        MessageField(tr("Works"), ann.subject or tr("Unknown")),
        MessageField(tr("File number"), ann.file_number_raw or tr("Unknown")),
        MessageField(tr("Claim period"), period_text(tr, ann)),
        MessageField(tr("Municipality"), ann.municipality.name),
    ]
    links: list[tuple[str, str]] = []
    if ann.latitude is not None and ann.longitude is not None:
        label = (tr("View the place on OpenStreetMap") if ann.position_precision in (None, Precision.HOUSE)
                 else tr("View the place on OpenStreetMap (approximate location)"))
        links.append((label, osm_url(ann.latitude, ann.longitude)))
    lines: list[str] = []
    if ann.date_corrected:
        lines.append(
            tr("The dates were corrected automatically. Published values: %(start)s to %(end)s.",
               start=ann.claim_start_raw or "?", end=ann.claim_end_raw or "?")
        )
    return Message(
        title=tr("New urban project: %(address)s", address=ann.address_raw or ann.file_number_raw or "?"),
        intro=tr("Matching alerts: %(names)s", names=", ".join(alert_names)),
        fields=fields,
        lines=lines,
        url=app_url(f"/announcements/{ann.id}"),
        url_label=tr("View the announcement"),
        links=links,
        footer=tr("You receive this message because of your alerts on Urban Project Watcher."),
    )


def test_message(tr: Translator) -> Message:
    return Message(
        title=tr("Urban Project Watcher test message"),
        intro=tr("If you can read this, notifications to this channel work."),
        url=app_url("/"),
        url_label=tr("Open Urban Project Watcher"),
        color=0x43A047,
    )


def for_channel(message: Message, include_link: bool) -> Message:
    """Drop the link to the app if the channel does not want it (other links are kept)."""
    if not include_link:
        message.url = None
    return message


def send_test(channel_type: str, target: str, locale: str, include_link: bool = True) -> None:
    """Raise NotifierError on failure."""
    get_notifier(channel_type).send(target, for_channel(test_message(translator(locale)), include_link))


def send_alert_test(channel: NotificationChannel, ann: Announcement, alert_name: str, locale: str) -> None:
    """Send the message an alert would produce for `ann`, marked as a test. Nothing is recorded.

    Raise NotifierError on failure.
    """
    tr = translator(locale)
    message = announcement_message(tr, ann, [alert_name])
    message.title = tr("[Test] %(title)s", title=message.title)
    message.lines.insert(0, tr("This is a test notification: this announcement already matches your alert, "
                               "it is not new."))
    get_notifier(channel.type).send(channel.target, for_channel(message, channel.include_link))


def dispatch_pending() -> int:
    """Send pending notifications. Returns the number of messages delivered.

    Deliveries run one at a time: the scheduler, the end of a scrape and admin actions can all
    ask for one, and two concurrent runs would read the same pending rows and send them twice.
    Each message is committed right after it is sent, so no database lock is held during network
    calls.
    """
    with _dispatch_lock:
        with session_scope() as s:
            groups: dict[tuple[int, int], list[int]] = defaultdict(list)
            rows = s.execute(
                select(Notification.id, Notification.announcement_id, Notification.channel_id)
                .where(Notification.status == NotificationStatus.PENDING)
                .order_by(Notification.id)
            )
            for notification_id, ann_id, channel_id in rows:
                groups[(ann_id, channel_id)].append(notification_id)
        return sum(_deliver(ids) for ids in groups.values())


def _deliver(ids: list[int]) -> int:
    """Send one message for a group of notifications (same announcement and channel)."""
    with session_scope() as s:
        group = list(s.scalars(select(Notification).where(
            Notification.id.in_(ids), Notification.status == NotificationStatus.PENDING)))
        if not group:
            return 0
        channel: NotificationChannel = group[0].channel
        ann: Announcement = group[0].announcement
        message = for_channel(announcement_message(translator(channel.locale), ann, sorted({n.alert.name for n in group})),
                              channel.include_link)
        channel_id, channel_type, target = channel.id, channel.type, channel.target
        ids = [n.id for n in group]

    error: str | None = None
    try:
        get_notifier(channel_type).send(target, message)
    except Exception as exc:  # a broken channel must not stop the others
        log.warning("Notification to channel %s failed: %s", channel_id, exc)
        error = str(exc)[:500]

    with session_scope() as s:
        now = utcnow()
        for n in s.scalars(select(Notification).where(Notification.id.in_(ids))):
            n.attempts += 1
            n.error = error
            if error is None:
                n.status, n.sent_at = NotificationStatus.SENT, now
            elif n.attempts >= MAX_ATTEMPTS:
                n.status = NotificationStatus.FAILED
    return 0 if error else 1
