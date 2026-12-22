"""End-to-end collection scenarios on the real Liège pages (network replaced by fakes)."""

from __future__ import annotations

import re

import pytest
from sqlalchemy import func, select

from upw import settings
from upw.alerts import notifiers
from upw.db import session_scope
from upw.models import (
    Alert,
    Announcement,
    Anomaly,
    Notification,
    NotificationChannel,
    ScrapeRun,
    User,
)
from upw.scraping import pipeline
from tests.conftest import liege_page
from tests.helpers import LIST_URL, PAGE2_URL, FakeFetcher, FakeGeocoder, RecordingNotifier


def section(data_id: str, file_number: str, address: str, start: str, end: str, subject: str = "transformer") -> str:
    return (
        f'<div class="sortable-section sectiontext col-sm-6" data-id="{data_id}">'
        f'<div class="container section-container"><h2 class="section-title"><a>{address}</a></h2>'
        f'<div class="body-section"><div class="text">'
        f"<p><strong>Num dossier :</strong> {file_number}</p>"
        f"<p><strong>Adresse de travaux :</strong> {address}</p>"
        f"<p><strong>Objet des travaux :</strong> {subject}</p>"
        f"<p><strong>Date de début de la période de réclamation :</strong> {start}</p>"
        f"<p><strong>Date de fin de la période de réclamation :</strong> {end}</p>"
        f"</div></div></div></div>"
    )


def with_new_sections(html: str, *sections: str) -> str:
    marker = '<div id="content-core">\n<div class="row">'
    assert marker in html
    return html.replace(marker, marker + "".join(sections), 1)


def without_section(html: str, data_id: str) -> str:
    pattern = re.compile(
        rf'<div class="sortable-section[^"]*" data-id="{re.escape(data_id)}".*?(?=<div class="sortable-section|<!-- Navigation)',
        re.S,
    )
    new, n = pattern.subn("", html, count=1)
    assert n == 1
    return new


@pytest.fixture
def notifier(monkeypatch):
    rec = RecordingNotifier("email")
    monkeypatch.setitem(notifiers.NOTIFIERS, "email", rec)
    monkeypatch.setitem(notifiers.NOTIFIERS, "discord", rec)
    return rec


@pytest.fixture
def geocoder():
    return FakeGeocoder()


def pages(p1: str | None = None, p2: str | None = None) -> dict[str, str]:
    return {LIST_URL: p1 or liege_page(1), PAGE2_URL: p2 or liege_page(2)}


def run(geocoder, mode="quick", **kw) -> ScrapeRun:
    run_id = pipeline.run_scrape("liege", mode, fetcher=FakeFetcher(kw.pop("site", None) or pages()),
                                 geocoder=geocoder, **kw)
    with session_scope() as s:
        r = s.get(ScrapeRun, run_id)
        s.expunge(r)
        return r


def make_user_with_alerts(*alerts: dict, role="user") -> int:
    with session_scope() as s:
        user = User(email=f"{role}@example.org", password_hash="x", role=role, locale="fr")
        channel = NotificationChannel(type="email", target=f"{role}@example.org", locale="fr")
        user.channels.append(channel)
        s.add(user)
        s.flush()
        for spec in alerts:
            alert = Alert(user_id=user.id, **spec)
            alert.channels = [channel]
            s.add(alert)
        return user.id


def count(model, *where) -> int:
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(model).where(*where)) or 0


def test_initial_import(geocoder, notifier):
    make_user_with_alerts({"name": "Brumeval", "match_type": "text", "query_text": "rue de Brumeval",
                           "query_normalized": "de brumeval"})
    r = run(geocoder, mode="quick")  # forced to full: initial import reads every page
    assert r.mode == "full" and r.status == "success" and r.complete
    assert r.found == 110 and r.created == 109  # copy_of_19941-d is a duplicate
    with session_scope() as s:
        anns = s.scalars(select(Announcement)).all()
        assert all(a.initial_import and not a.alert_eligible for a in anns)
        dup = s.scalar(select(Announcement).where(Announcement.file_number_key == "19941-D"))
        assert set(dup.all_source_ids) == {"19941-d", "copy_of_19941-d"}
        assert len(s.scalars(select(Announcement).where(Announcement.file_number_key == "14815-G")).all()) == 2
        assert len(s.scalars(select(Announcement).where(Announcement.file_number_key == "13504-G")).all()) == 2
        first = s.scalar(select(Announcement).where(Announcement.source_id == "15433-d"))
        assert first.date_corrected and str(first.claim_end) == "2027-01-14"
        assert first.claim_end_raw == "14/01/2026"
        assert first.latitude is not None
        multi = s.scalar(select(Announcement).where(Announcement.file_number_key == "13345-D"))
        assert [a.street for a in multi.addresses] == ["rue du Tournevent", "rue Firmin Testard"]
    assert count(Anomaly, Anomaly.kind == "date_corrected") == 5
    assert count(Notification) == 0 and notifier.sent == []


def test_new_announcement_triggers_grouped_alerts(geocoder, notifier):
    run(geocoder)
    uid = make_user_with_alerts(
        {"name": "Ma rue", "match_type": "text", "query_text": "Rue Firmin-Testard", "query_normalized": "firmin testard"},
        {"name": "Autour", "match_type": "radius", "latitude": 0.0, "longitude": 0.0, "radius_m": 300},
    )
    new = section("97999-d", "97999 - D", "rue Firmin Testard 3 à 4020 Bressoux", "21/12/2026", "05/01/2027")
    # Put the radius alert exactly where the fake geocoder will place the new address.
    point = FakeGeocoder().search({"street": "3 rue Firmin Testard"})[0]
    with session_scope() as s:
        a = s.scalar(select(Alert).where(Alert.name == "Autour"))
        a.latitude, a.longitude = float(point["lat"]), float(point["lon"])
    r = run(geocoder, site=pages(with_new_sections(liege_page(1), new)))
    assert r.mode == "quick" and r.created == 1 and r.status == "success"
    assert count(Notification, Notification.status == "sent") == 2
    assert len(notifier.sent) == 1  # both alerts, same channel: one message
    target, message = notifier.sent[0]
    assert target == "user@example.org"
    assert "rue Firmin Testard 3" in message.title
    assert "Autour" in message.intro and "Ma rue" in message.intro
    assert message.title.startswith("Nouveau projet")  # the channel's language (fr)
    assert uid


def test_alert_created_after_announcement_does_not_fire(geocoder, notifier):
    run(geocoder)
    new = section("97999-d", "97999 - D", "rue Neuve 3 à 4000 Liège", "21/12/2026", "05/01/2027")
    run(geocoder, site=pages(with_new_sections(liege_page(1), new)))
    make_user_with_alerts({"name": "Neuve", "match_type": "text", "query_text": "rue Neuve", "query_normalized": "neuve"})
    run(geocoder, site=pages(with_new_sections(liege_page(1), new)))
    assert notifier.sent == []


def test_replacement_is_a_correction_not_a_new_announcement(geocoder, notifier):
    run(geocoder)
    make_user_with_alerts({"name": "Brumeval", "match_type": "text", "query_text": "rue de Brumeval",
                           "query_normalized": "de brumeval"})
    p1 = without_section(liege_page(1), "15433-d")
    fixed = section("15433-d-1", "15433 - D", "rue de Brumeval 10 à 4020 Jupille", "22/12/2026", "14/01/2027",
                    "rénover et transformer une habitation et placer une véranda")
    r = run(geocoder, site=pages(with_new_sections(p1, fixed)))
    assert r.created == 0 and r.updated == 1
    with session_scope() as s:
        ann = s.scalar(select(Announcement).where(Announcement.file_number_key == "15433-D"))
        assert ann.source_id == "15433-d-1" and ann.source_aliases == ["15433-d"]
        assert not ann.date_corrected and ann.versions[0].change_type == "replaced"
    assert notifier.sent == []


def test_new_inquiry_for_same_file_is_new(geocoder, notifier):
    run(geocoder)
    make_user_with_alerts({"name": "Brumeval", "match_type": "text", "query_text": "rue de Brumeval",
                           "query_normalized": "de brumeval"})
    again = section("15433-d-2", "15433 - D", "rue de Brumeval 10 à 4020 Jupille", "20/01/2027", "03/02/2027")
    r = run(geocoder, site=pages(with_new_sections(liege_page(1), again)))
    assert r.created == 1
    assert len(notifier.sent) == 1


def test_removal_needs_two_complete_runs(geocoder, notifier):
    run(geocoder)
    site = pages(p2=without_section(liege_page(2), "19657-c"))
    r1 = run(geocoder, mode="full", site=site)
    assert r1.removed == 0
    r2 = run(geocoder, mode="full", site=site)
    assert r2.removed == 1
    with session_scope() as s:
        ann = s.scalar(select(Announcement).where(Announcement.source_id == "19657-c"))
        assert ann.removed_at is not None and ann.versions[0].change_type == "removed"
    # Quick runs never remove anything.
    r3 = run(geocoder, mode="quick")
    assert r3.removed == 0
    # It comes back.
    r4 = run(geocoder, mode="full")
    with session_scope() as s:
        ann = s.scalar(select(Announcement).where(Announcement.source_id == "19657-c"))
        assert ann.removed_at is None
    assert r4.status == "success"


def test_removal_breaker(geocoder, notifier):
    run(geocoder)
    # Pagination broken: page 1 no longer links to page 2 -> 41 announcements "disappear".
    p1 = liege_page(1).replace('class="page-item next"', 'class="page-item"')
    p1 = re.sub(r'<li class="page-item next">.*?</li>', "", p1, flags=re.S)
    site = {LIST_URL: re.sub(r'<ul class="pagination">.*?</ul>', "", liege_page(1), flags=re.S)}
    run(geocoder, mode="full", site=site)
    r = run(geocoder, mode="full", site=site)
    assert r.breaker_tripped == "removal_flood" and r.removed == 0
    assert count(Announcement, Announcement.removed_at.is_not(None)) == 0
    assert count(Anomaly, Anomaly.kind == "breaker") >= 1


def test_new_flood_holds_alerts(geocoder, notifier):
    run(geocoder)
    make_user_with_alerts({"name": "Tout Liège", "match_type": "text", "query_text": "Liège",
                           "query_normalized": "liege"})
    news = [section(f"99{i:03d}-c", f"99{i:03d}-C", f"rue Test {i} à 4000 Liège", "21/12/2026", "05/01/2027")
            for i in range(16)]
    r = run(geocoder, site=pages(with_new_sections(liege_page(1), *news)))
    assert r.created == 16 and r.breaker_tripped == "new_flood"
    assert count(Notification, Notification.status == "held") == 16
    assert notifier.sent == []


def test_failure_notifies_admin_once(geocoder, notifier):
    run(geocoder)
    make_user_with_alerts(role="admin")
    for _ in range(2):
        rid = pipeline.run_scrape("liege", "quick", fetcher=FakeFetcher({}, fail={LIST_URL}), geocoder=geocoder)
    with session_scope() as s:
        assert s.get(ScrapeRun, rid).status == "failed"
    assert len(notifier.sent) == 1  # second failure: condition already active
    run(geocoder)
    assert len(notifier.sent) == 2  # back to normal


def test_structure_change_fails_without_changes(geocoder, notifier):
    run(geocoder)
    r = run(geocoder, mode="full", site={LIST_URL: "<html><body>Maintenance</body></html>"})
    assert r.status == "failed"
    assert count(Announcement, Announcement.removed_at.is_not(None)) == 0


def test_pagination_disabled(geocoder, notifier):
    settings.set_many({"scraping.full_enabled": False})
    fetcher = FakeFetcher(pages())
    pipeline.run_scrape("liege", "full", fetcher=fetcher, geocoder=geocoder)
    assert fetcher.requested == [LIST_URL]
    assert count(Announcement) == 69


def test_reprocess_uses_archive_without_alerts(geocoder, notifier):
    run(geocoder)
    with session_scope() as s:
        ann = s.scalar(select(Announcement).where(Announcement.source_id == "15433-d"))
        ann.content_hash = "stale"  # simulate a parser change
    rid = pipeline.reprocess("liege", geocoder=geocoder)
    with session_scope() as s:
        r = s.get(ScrapeRun, rid)
        assert r.mode == "reprocess" and r.status == "success" and r.found == 110 and r.updated == 1
    assert notifier.sent == []


def test_geocoding_failure_and_out_of_area(notifier):
    geo = FakeGeocoder(unknown=("Brumeval",))
    run(geo)
    with session_scope() as s:
        ann = s.scalar(select(Announcement).where(Announcement.source_id == "15433-d"))
        assert ann.latitude is None and ann.addresses[0].geocode_status == "failed"


def test_real_geocoder_with_cache_and_progress_log(notifier, caplog):
    """The real Nominatim client (cache writes in their own session) must not deadlock with the
    geocoding loop, and the run keeps a progress log."""
    import logging

    import httpx

    from upw.geocoding import Nominatim
    from upw.models import GeocodeCache
    from upw import progress

    caplog.set_level(logging.INFO, logger="upw")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{
            "lat": "50.63", "lon": "5.57", "display_name": "somewhere in Liège",
            "address": {"house_number": "1", "road": "x", "postcode": "4000"},
        }])

    geo = Nominatim(base_url="https://nominatim.test", min_interval=0,
                    client=httpx.Client(transport=httpx.MockTransport(handler)))
    r = run(geo, mode="full")
    with session_scope() as s:
        assert s.scalar(select(func.count(Announcement.id)).where(Announcement.latitude.is_(None))) == 0
        assert s.scalar(select(func.count()).select_from(GeocodeCache)) > 0
        saved = s.get(ScrapeRun, r.id)
        assert "Geocoding done" in saved.log
        assert saved.finished_at is not None
    prog = progress.latest("liege")
    assert prog.finished and prog.run_id == r.id


def test_not_modified_run_still_geocodes_pending_addresses(geocoder, notifier):
    from dataclasses import replace

    from sqlalchemy import update

    from upw.models import AnnouncementAddress

    run(geocoder, mode="full")
    with session_scope() as s:
        s.execute(update(AnnouncementAddress).values(geocode_status="pending", latitude=None, longitude=None))
        s.execute(update(Announcement).values(latitude=None, longitude=None))

    class NotModifiedFetcher(FakeFetcher):
        def get(self, url):
            return replace(super().get(url), status=304, not_modified=True)

    run_id = pipeline.run_scrape("liege", "quick", fetcher=NotModifiedFetcher(pages()), geocoder=geocoder)
    with session_scope() as s:
        assert s.get(ScrapeRun, run_id).status == "not_modified"
        assert s.scalar(select(func.count(Announcement.id)).where(Announcement.latitude.is_not(None))) > 100


def test_concurrent_deliveries_send_each_message_once(geocoder, monkeypatch):
    """The scheduler, the end of a scrape and admin actions can all start a delivery at once."""
    import threading
    import time

    from upw.alerts.dispatch import dispatch_pending

    run(geocoder)
    make_user_with_alerts({"name": "Ma rue", "match_type": "text", "query_text": "rue Firmin Testard",
                           "query_normalized": "firmin testard"})
    new = section("97999-d", "97999 - D", "rue Firmin Testard 3 à 4020 Bressoux", "21/12/2026", "05/01/2027")
    run(geocoder, site=pages(with_new_sections(liege_page(1), new)), dispatch=False)
    assert count(Notification, Notification.status == "pending") == 1

    started, release = threading.Event(), threading.Event()

    class SlowNotifier(RecordingNotifier):
        def send(self, target, message) -> None:
            started.set()
            release.wait(5)
            super().send(target, message)

    slow = SlowNotifier()
    monkeypatch.setitem(notifiers.NOTIFIERS, "email", slow)
    first = threading.Thread(target=dispatch_pending)
    first.start()
    assert started.wait(5)
    second = threading.Thread(target=dispatch_pending)
    second.start()
    time.sleep(0.2)  # the second delivery is now waiting for the first one
    release.set()
    first.join(5)
    second.join(5)
    assert len(slow.sent) == 1
    assert count(Notification, Notification.status == "sent") == 1
