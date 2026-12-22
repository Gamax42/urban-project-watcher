"""Delivery of notifications: grouping, retries, broken channels (spec §9.2)."""

from __future__ import annotations

from sqlalchemy import select

from tests.helpers import RecordingNotifier
from upw import settings
from upw.alerts import notifiers
from upw.alerts.dispatch import MAX_ATTEMPTS, dispatch_pending
from upw.db import session_scope
from upw.models import (
    Alert,
    Announcement,
    MatchType,
    Municipality,
    Notification,
    NotificationChannel,
    NotificationStatus,
    User,
)


def make_pending(channel_types: tuple[str, ...] = ("email",), alerts: int = 1,
                 status: NotificationStatus = NotificationStatus.PENDING) -> int:
    """One announcement matched by ``alerts`` alerts, each notifying every channel. Returns the announcement id."""
    with session_scope() as s:
        mun = s.scalar(select(Municipality).where(Municipality.code == "liege"))
        ann = Announcement(municipality_id=mun.id, source_id="s1", source_aliases=[], field_overrides={},
                           address_raw="rue Neuve 1, 4000 Liège", file_number_raw="F1")
        user = User(email="u@x", password_hash="x", locale="en")
        user.channels = [NotificationChannel(type=t, target=f"{t}-target") for t in channel_types]
        s.add_all([ann, user])
        s.flush()
        for i in range(alerts):
            alert = Alert(user_id=user.id, name=f"Alert {i}", match_type=MatchType.TEXT, query_text="neuve")
            alert.channels = list(user.channels)
            s.add(alert)
            s.flush()
            for channel in user.channels:
                s.add(Notification(alert_id=alert.id, announcement_id=ann.id, channel_id=channel.id, status=status))
        return ann.id


def statuses() -> list[tuple[str, int, str | None]]:
    with session_scope() as s:
        return [(n.channel.type, n.attempts, n.status)
                for n in s.scalars(select(Notification).order_by(Notification.id))]


def test_matches_of_one_announcement_are_grouped_per_channel(monkeypatch):
    rec = RecordingNotifier()
    monkeypatch.setitem(notifiers.NOTIFIERS, "email", rec)
    make_pending(alerts=2)
    assert dispatch_pending() == 1
    assert len(rec.sent) == 1 and "Alert 0, Alert 1" in rec.sent[0][1].intro
    assert {status for _, _, status in statuses()} == {NotificationStatus.SENT}
    assert dispatch_pending() == 0  # nothing left


def test_each_channel_gets_its_own_language(monkeypatch):
    email, discord = RecordingNotifier(), RecordingNotifier()
    monkeypatch.setitem(notifiers.NOTIFIERS, "email", email)
    monkeypatch.setitem(notifiers.NOTIFIERS, "discord", discord)
    make_pending(channel_types=("email", "discord"))
    with session_scope() as s:  # the account is in English; only the Discord channel is set to French
        s.scalar(select(NotificationChannel).where(NotificationChannel.type == "discord")).locale = "fr"
    assert dispatch_pending() == 2
    assert email.sent[0][1].fields[0].name == "Address"
    assert discord.sent[0][1].fields[0].name == "Adresse"


def test_the_link_to_the_app_can_be_turned_off_per_channel(monkeypatch):
    settings.set_many({"server.external_url": "https://upw.example.org"})
    email, discord = RecordingNotifier(), RecordingNotifier()
    monkeypatch.setitem(notifiers.NOTIFIERS, "email", email)
    monkeypatch.setitem(notifiers.NOTIFIERS, "discord", discord)
    make_pending(channel_types=("email", "discord"))
    with session_scope() as s:
        s.scalar(select(NotificationChannel).where(NotificationChannel.type == "discord")).include_link = False
    assert dispatch_pending() == 2
    assert email.sent[0][1].url.startswith("https://upw.example.org/announcements/")
    assert discord.sent[0][1].url is None


def test_failures_are_retried_then_given_up(monkeypatch):
    monkeypatch.setitem(notifiers.NOTIFIERS, "email", RecordingNotifier(fail=True))
    make_pending()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        assert dispatch_pending() == 0
        expected = NotificationStatus.FAILED if attempt == MAX_ATTEMPTS else NotificationStatus.PENDING
        assert statuses() == [("email", attempt, expected)]
    with session_scope() as s:
        assert s.scalar(select(Notification.error)) == "down"


def test_a_broken_channel_does_not_block_the_others(monkeypatch):
    email = RecordingNotifier()
    monkeypatch.setitem(notifiers.NOTIFIERS, "email", email)
    monkeypatch.setitem(notifiers.NOTIFIERS, "discord", RecordingNotifier("discord", fail=True))
    make_pending(("discord", "email"))
    assert dispatch_pending() == 1
    assert [t for t, _ in email.sent] == ["email-target"]
    assert statuses() == [("discord", 1, NotificationStatus.PENDING), ("email", 1, NotificationStatus.SENT)]


def test_held_notifications_are_not_sent(monkeypatch):
    rec = RecordingNotifier()
    monkeypatch.setitem(notifiers.NOTIFIERS, "email", rec)
    make_pending(status=NotificationStatus.HELD)
    assert dispatch_pending() == 0 and rec.sent == []
