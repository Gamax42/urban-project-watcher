"""Run conditions, administrator notifications and anomaly digests (spec §4.7)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from tests.helpers import RecordingNotifier
from upw import anomalies, monitoring
from upw.alerts import notifiers
from upw.anomalies import AnomalyKind
from upw.db import session_scope
from upw.i18n import translator
from upw.models import Municipality, NotificationChannel, Role, ScrapeRun, User
from upw.monitoring import Condition


@pytest.fixture
def notifier(monkeypatch):
    rec = RecordingNotifier("email")
    monkeypatch.setitem(notifiers.NOTIFIERS, "email", rec)
    return rec


def _liege(s) -> Municipality:
    return s.scalar(select(Municipality).where(Municipality.code == "liege"))


def test_a_condition_is_notified_once_then_once_when_resolved(db):
    mun = _liege(db)
    steps = [True, True, False, False, True]
    transitions = [monitoring.set_condition(db, f"liege:{Condition.RUN_FAILED}", active) for active in steps]
    assert transitions == ["activated", None, "resolved", None, "activated"]

    messages = monitoring.handle_conditions(db, mun, {Condition.COUNT_DROP: (True, {"previous": 100, "now": 20})})
    assert len(messages) == 1
    message = messages[0](translator("en"))
    assert message.title == "[Liège] The number of announcements dropped sharply"
    assert [(f.name, f.value) for f in message.fields] == [("previous", "100"), ("now", "20")]
    assert monitoring.handle_conditions(db, mun, {Condition.COUNT_DROP: (True, {})}) == []
    resolved = monitoring.handle_conditions(db, mun, {Condition.COUNT_DROP: (False, {})})
    assert resolved[0](translator("fr")).title.startswith("[Liège]")


def test_admin_notifications_go_to_active_admins_only(notifier):
    with session_scope() as s:
        for email, role, active in (("admin@x", Role.ADMIN, True), ("old@x", Role.ADMIN, False),
                                    ("user@x", Role.USER, True)):
            user = User(email=email, password_hash="x", role=role, is_active=active, locale="en")
            user.channels.append(NotificationChannel(type="email", target=email))
            user.channels.append(NotificationChannel(type="email", target=f"off-{email}", enabled=False))
            s.add(user)
    build = monitoring.condition_message(Condition.RUN_FAILED, "Liège", "activated", {"error": "boom"})
    assert monitoring.notify_admins(build) == 1
    assert [target for target, _ in notifier.sent] == ["admin@x"]


def test_anomaly_digest_lists_only_digest_kinds(db):
    mun = _liege(db)
    run = ScrapeRun(municipality_id=mun.id, mode="quick")
    db.add(run)
    db.flush()
    assert monitoring.anomaly_digest(db, mun, run.id) is None
    anomalies.record(db, AnomalyKind.BREAKER, {"breaker": "new_flood"}, municipality_id=mun.id, scrape_run_id=run.id)
    assert monitoring.anomaly_digest(db, mun, run.id) is None  # breakers have their own notification
    for i in range(17):
        anomalies.record(db, AnomalyKind.MISSING_FIELD, {"address": f"rue {i}"}, municipality_id=mun.id,
                         scrape_run_id=run.id)
    message = monitoring.anomaly_digest(db, mun, run.id)(translator("en"))
    assert message.title == "[Liège] 17 new data anomalies"
    assert message.lines[0] == "• Missing field: rue 0"
    assert message.lines[-1] == "… and 2 more"


def test_every_anomaly_kind_has_a_label():
    assert set(anomalies.KINDS) == set(AnomalyKind)
