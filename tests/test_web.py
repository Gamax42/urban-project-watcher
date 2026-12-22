"""End-to-end tests of the web interface through Starlette's TestClient."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from tests.helpers import LIST_URL, PAGE2_URL, FakeFetcher, FakeGeocoder
from tests.conftest import liege_page
from upw import settings
from upw.db import session_scope
from upw.models import Alert, Announcement, NotificationChannel, User
from upw.scraping import pipeline
from upw.security import hash_password, login_throttle
from upw.web.app import build_asgi_app

PASSWORD = "correct horse battery"
CSRF_RE = re.compile(r'name="csrf-token" content="([^"]+)"')


class Browser:
    """A TestClient that remembers the CSRF token of the last page it loaded."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.token = ""

    def get(self, path: str, **kw):
        resp = self.client.get(path, **kw)
        m = CSRF_RE.search(resp.text)
        if m:
            self.token = m.group(1)
        return resp

    def post(self, path: str, data: dict | None = None, *, csrf: bool = True, **kw):
        if not self.token:
            self.get("/login")
        payload = dict(data or {})
        if csrf:
            payload.setdefault("csrf_token", self.token)
        resp = self.client.post(path, data=payload, **kw)
        m = CSRF_RE.search(resp.text)
        if m:
            self.token = m.group(1)
        return resp


@pytest.fixture(autouse=True)
def _reset_throttle():
    login_throttle._failures.clear()
    yield
    login_throttle._failures.clear()


LAN_CLIENT = ("192.168.1.20", 50000)


def make_browser(base_url: str = "http://testserver", client: tuple[str, int] = LAN_CLIENT) -> Browser:
    return Browser(TestClient(build_asgi_app("test-secret"), base_url=base_url, follow_redirects=True,
                              client=client))


@pytest.fixture
def browser():
    return make_browser()


def create_user(email: str, role: str = "user", locale: str = "en", must_change: bool = False) -> int:
    with session_scope() as s:
        user = User(email=email, password_hash=hash_password(PASSWORD), role=role, locale=locale,
                    must_change_password=must_change)
        s.add(user)
        s.flush()
        return user.id


def login(b: Browser, email: str, password: str = PASSWORD):
    b.get("/login")
    return b.post("/login", {"email": email, "password": password})


@pytest.fixture
def admin(browser):
    create_user("admin@example.org", role="admin")
    assert login(browser, "admin@example.org").status_code == 200
    return browser


@pytest.fixture
def scraped():
    pipeline.run_scrape("liege", "full", fetcher=FakeFetcher({LIST_URL: liege_page(1), PAGE2_URL: liege_page(2)}),
                        geocoder=FakeGeocoder())


# ----------------------------------------------------------------------------- setup and authentication
def test_first_run_setup(browser):
    resp = browser.get("/")
    assert resp.url.path == "/setup"
    resp = browser.post("/setup", {"email": "me@example.org", "display_name": "Me",
                                   "password": "short", "password_confirm": "short"})
    assert resp.status_code == 400
    assert "at least" in resp.text
    resp = browser.post("/setup", {"email": "Me@Example.org", "display_name": "Me",
                                   "password": PASSWORD, "password_confirm": PASSWORD})
    assert resp.status_code == 200 and resp.url.path == "/"
    with session_scope() as s:
        user = s.scalar(select(User))
        assert (user.email, user.role) == ("me@example.org", "admin")
    # The setup page is closed once an account exists.
    assert browser.get("/setup").url.path == "/"


def test_login_required_and_failures(browser):
    create_user("u@example.org")
    resp = browser.get("/map")
    assert resp.url.path == "/login"
    resp = browser.post("/login", {"email": "u@example.org", "password": "wrong"})
    assert resp.status_code == 401
    for _ in range(5):
        browser.post("/login", {"email": "u@example.org", "password": "wrong"})
    resp = login(browser, "u@example.org")
    assert resp.status_code == 429


def test_login_redirects_to_next_but_not_offsite(browser):
    create_user("u@example.org")
    browser.get("/login")
    resp = browser.post("/login", {"email": "u@example.org", "password": PASSWORD, "next": "//evil.example"})
    assert resp.url.path == "/" and resp.url.host == "testserver"


def test_csrf_is_enforced(browser):
    create_user("u@example.org")
    browser.get("/login")
    resp = browser.post("/login", {"email": "u@example.org", "password": PASSWORD}, csrf=False)
    assert resp.status_code == 403
    resp = browser.post("/login", {"email": "u@example.org", "password": PASSWORD, "csrf_token": "forged"})
    assert resp.status_code == 403


def test_logout_and_password_change_invalidates_other_sessions(browser):
    create_user("u@example.org")
    other = make_browser()
    login(browser, "u@example.org")
    login(other, "u@example.org")
    resp = browser.post("/account/password", {"current_password": PASSWORD, "password": "another long password",
                                              "password_confirm": "another long password"})
    assert resp.status_code == 200
    assert browser.get("/account").url.path == "/account"
    assert other.get("/account").url.path == "/login"
    browser.post("/logout")
    assert browser.get("/account").url.path == "/login"


def test_must_change_password(browser):
    create_user("u@example.org", must_change=True)
    login(browser, "u@example.org")
    assert browser.get("/").url.path == "/account/password"
    browser.post("/account/password", {"current_password": PASSWORD, "password": "a brand new password",
                                       "password_confirm": "a brand new password"})
    assert browser.get("/").url.path == "/"


def test_user_cannot_open_admin_pages(browser):
    create_user("u@example.org")
    login(browser, "u@example.org")
    assert browser.get("/admin/settings").status_code == 403


# ----------------------------------------------------------------------------- language
def test_language_negotiation_and_switch(browser):
    resp = browser.get("/login", headers={"Accept-Language": "fr-BE,fr;q=0.9"})
    assert resp.url.path == "/setup" and "Bienvenue" in resp.text
    create_user("u@example.org", locale="en")
    login(browser, "u@example.org")
    assert "Announcements" in browser.get("/").text
    browser.get("/lang/fr?next=/")
    assert "Annonces" in browser.get("/").text
    with session_scope() as s:
        assert s.scalar(select(User.locale)) == "fr"


# ----------------------------------------------------------------------------- announcements
def test_list_filters_and_detail(admin, scraped):
    with session_scope() as s:
        total = s.scalar(select(func.count(Announcement.id)))
    resp = admin.get("/")
    assert resp.status_code == 200
    assert f"{total} announcements" in resp.text
    resp = admin.get("/", params={"address": "brumeval"})
    assert "Brumeval" in resp.text
    assert f"{total} announcements" not in resp.text
    resp = admin.get("/", params={"address": "nothing-like-this"})
    assert "No announcement matches these filters." in resp.text
    with session_scope() as s:
        ann_id = s.scalar(select(Announcement.id).limit(1))
    assert admin.get(f"/announcements/{ann_id}").status_code == 200
    assert admin.get("/announcements/999999").status_code == 404


def test_geojson(admin, scraped):
    data = admin.get("/api/announcements.geojson").json()
    assert data["type"] == "FeatureCollection"
    assert data["features"]
    feature = data["features"][0]
    assert feature["geometry"]["type"] == "Point"
    lon, lat = feature["geometry"]["coordinates"]
    assert 5 < lon < 6 and 50 < lat < 51


# ----------------------------------------------------------------------------- channels and alerts
def test_channel_and_alert_crud(browser, monkeypatch):
    create_user("u@example.org")
    login(browser, "u@example.org")
    resp = browser.post("/channels", {"type": "email", "target": "not-an-email", "label": ""})
    assert resp.status_code == 400
    resp = browser.post("/channels", {"type": "email", "target": "u@example.org", "label": "Mine"})
    assert resp.status_code == 200 and "Mine" in resp.text
    with session_scope() as s:
        channel_id = s.scalar(select(NotificationChannel.id))

    with session_scope() as s:
        assert s.get(NotificationChannel, channel_id).locale == "en"  # the account language
    browser.post(f"/channels/{channel_id}/locale", {"locale": "fr"})
    browser.post(f"/channels/{channel_id}/locale", {"locale": "xx"})  # unknown: ignored
    with session_scope() as s:
        assert s.get(NotificationChannel, channel_id).locale == "fr"

    # The link option is locked while no external URL is configured...
    assert "disabled title=" in browser.get("/channels").text
    browser.post(f"/channels/{channel_id}/link", {})
    with session_scope() as s:
        assert s.get(NotificationChannel, channel_id).include_link is True
    # ...and can be turned off and on once it is.
    settings.set_many({"server.external_url": "https://upw.example.org"})
    browser.post(f"/channels/{channel_id}/link", {})
    with session_scope() as s:
        assert s.get(NotificationChannel, channel_id).include_link is False
    browser.post(f"/channels/{channel_id}/link", {"include_link": "1"})
    with session_scope() as s:
        assert s.get(NotificationChannel, channel_id).include_link is True

    resp = browser.post("/alerts/new", {"match_type": "text", "query_text": "  "})
    assert resp.status_code == 400
    resp = browser.post("/alerts/new", {"match_type": "text", "query_text": "Rue de Brumeval 10",
                                        "channel_ids": str(channel_id), "enabled": "1"})
    assert resp.status_code == 200
    with session_scope() as s:
        alert = s.scalar(select(Alert))
        assert alert.query_normalized.endswith("brumeval 10")
        assert [c.id for c in alert.channels] == [channel_id]
        alert_id = alert.id

    resp = browser.post(f"/alerts/{alert_id}/edit", {"match_type": "radius", "latitude": "50.63", "longitude": "5.57",
                                                "radius_m": "99999", "center_label": "Home", "enabled": "1"})
    assert resp.status_code == 200
    with session_scope() as s:
        alert = s.get(Alert, alert_id)
        assert (alert.match_type, alert.radius_m, alert.query_text) == ("radius", 5000, None)
        assert alert.channels == []
    assert "no notification channel" in resp.text

    browser.post(f"/alerts/{alert_id}/delete")
    browser.post(f"/channels/{channel_id}/delete")
    with session_scope() as s:
        assert s.scalar(select(Alert)) is None
        assert s.scalar(select(NotificationChannel)) is None


def test_users_cannot_touch_each_others_alerts(browser):
    create_user("a@example.org")
    other_id = create_user("b@example.org")
    with session_scope() as s:
        alert = Alert(user_id=other_id, name="B", match_type="text", query_text="x", query_normalized="x")
        s.add(alert)
        s.flush()
        alert_id = alert.id
    login(browser, "a@example.org")
    assert browser.get(f"/alerts/{alert_id}").status_code == 404
    assert browser.get(f"/alerts/{alert_id}/edit").status_code == 404
    assert browser.post(f"/alerts/{alert_id}/edit", {"match_type": "text", "query_text": "y"}).status_code == 404
    assert browser.post(f"/alerts/{alert_id}/delete").status_code == 404


# ----------------------------------------------------------------------------- administration
def test_admin_pages_render(admin, scraped):
    for path in ("/admin/users", "/admin/runs", "/admin/anomalies", "/admin/held", "/admin/unlocated",
                 "/admin/settings", "/admin/system"):
        assert admin.get(path).status_code == 200, path


def test_admin_creates_user_with_temporary_password(admin):
    resp = admin.post("/admin/users", {"email": "new@example.org", "display_name": "New", "role": "user"})
    temp = re.search(r'<code class="password">([^<]+)</code>', resp.text).group(1)
    fresh = make_browser()
    login(fresh, "new@example.org", temp)
    assert fresh.get("/").url.path == "/account/password"


def test_admin_override_announcement(admin, scraped):
    with session_scope() as s:
        ann = s.scalar(select(Announcement).where(Announcement.claim_start.is_not(None)).limit(1))
        ann_id, original_address = ann.id, ann.address_raw
    resp = admin.post(f"/admin/announcements/{ann_id}/edit",
                      {"address_raw": "Rue de Brumeval 12, 4000 Liège", "claim_start": "2026-12-01",
                       "claim_end": "2026-12-20", "file_number_raw": ""})
    assert resp.status_code == 200
    with session_scope() as s:
        ann = s.get(Announcement, ann_id)
        assert ann.address_raw == "Rue de Brumeval 12, 4000 Liège"
        assert ann.field_overrides["address_raw"]["source"] == original_address
        assert str(ann.claim_start) == "2026-12-01"
    resp = admin.post(f"/admin/announcements/{ann_id}/edit", {"claim_start": "not a date"})
    assert resp.status_code == 400
    admin.post(f"/admin/announcements/{ann_id}/edit", {"clear_address_raw": "1"})
    with session_scope() as s:
        ann = s.get(Announcement, ann_id)
        assert ann.address_raw == original_address
        assert "address_raw" not in ann.field_overrides


def test_admin_settings(admin, monkeypatch):
    from upw import scheduler

    monkeypatch.setattr(scheduler, "reschedule", lambda: None)
    resp = admin.post("/admin/settings", {"scraping__quick_interval_hours": "abc"})
    assert resp.status_code == 400
    resp = admin.post("/admin/settings", {"general__default_locale": "fr", "scraping__quick_interval_hours": "3"})
    assert resp.status_code == 200
    settings.invalidate_cache()
    assert settings.get("general.default_locale") == "fr"
    assert settings.get("scraping.quick_interval_hours") == 3


def test_admin_settings_env_lock(admin, monkeypatch):
    from upw import scheduler

    monkeypatch.setattr(scheduler, "reschedule", lambda: None)
    monkeypatch.setenv(settings.env_name("general.default_locale"), "fr")
    settings.invalidate_cache()
    resp = admin.get("/admin/settings")
    assert settings.env_name("general.default_locale") in resp.text
    admin.post("/admin/settings", {"general__default_locale": "en"})
    settings.invalidate_cache()
    assert settings.get("general.default_locale") == "fr"


def test_url_base(monkeypatch):
    with session_scope():
        settings.set_many({"server.url_base": "/urbanisme"})
    settings.invalidate_cache()
    b = make_browser()
    resp = b.get("/")
    assert resp.url.path == "/urbanisme/setup"
    assert 'href="/urbanisme/static/' in resp.text
    assert b.client.get("/urbanisme/ping").status_code == 200


def test_ping(browser):
    assert browser.client.get("/ping").json()["status"] == "OK"


def test_run_progress_panel(admin, scraped):
    resp = admin.get("/admin/runs")
    assert "Run #1" in resp.text and "runlog" in resp.text
    resp = admin.client.get("/admin/runs/live", params={"code": "liege", "was_running": "1"})
    assert resp.status_code == 200 and resp.headers.get("HX-Refresh") == "true"
    assert admin.client.get("/admin/runs/live", params={"code": "nope"}).status_code == 404
    assert admin.get("/admin/runs/1").status_code == 200


# ----------------------------------------------------------------------------- security
def test_setup_only_from_local_network():
    remote = make_browser(client=("8.8.8.8", 40000))
    resp = remote.get("/setup")
    assert resp.status_code == 403 and "local network" in resp.text
    resp = remote.post("/setup", {"email": "x@example.org", "password": PASSWORD, "password_confirm": PASSWORD})
    assert resp.status_code == 403
    with session_scope() as s:
        assert s.scalar(select(func.count(User.id))) == 0


@pytest.mark.parametrize("target", ["//evil.example/", "/\\evil.example/", "https://evil.example/", "/\tevil"])
def test_no_open_redirect(browser, target):
    create_user("u@example.org")
    browser.get("/login")
    resp = browser.post("/login", {"email": "u@example.org", "password": PASSWORD, "next": target},
                        follow_redirects=False)
    assert resp.headers["location"] == "/"
    resp = browser.client.get("/lang/fr", params={"next": target}, follow_redirects=False)
    assert resp.headers["location"] == "/login" or resp.headers["location"] == "/"


def test_login_throttle_per_account(browser):
    create_user("u@example.org")
    for i in range(5):
        make_browser(client=(f"192.168.1.{100 + i}", 1)).post("/login", {"email": "u@example.org", "password": "x"})
    resp = login(browser, "u@example.org")
    assert resp.status_code == 429


def test_security_headers(browser):
    resp = browser.get("/login")
    csp = resp.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert "<script>" not in resp.text  # everything must work under script-src 'self'


def test_session_cookie_is_secure_over_https():
    create_user("u@example.org")
    b = make_browser(base_url="https://testserver")
    b.get("/login")
    resp = b.post("/login", {"email": "u@example.org", "password": PASSWORD}, follow_redirects=False)
    cookie = resp.headers["set-cookie"]
    assert "upw_session=" in cookie and "secure" in cookie.lower() and "httponly" in cookie.lower()
    plain = make_browser()
    resp = plain.client.get("/login")
    assert "secure" not in resp.headers["set-cookie"].lower()


def test_safe_next():
    from upw.web.common import safe_next

    assert safe_next("/alerts?x=1") == "/alerts?x=1"
    for bad in ("//evil", "/\\evil", "http://evil", "evil", "/a\nb", "", None):
        assert safe_next(bad) == "/"


def test_trusted_proxies_exclude_lan():
    """LAN clients must not be able to fake their address with X-Forwarded-For."""
    assert settings.get("server.trusted_proxies") == ["127.0.0.0/8", "::1/128", "172.16.0.0/12"]


def test_live_filters_and_map_defaults(admin, scraped):
    page = admin.get("/").text
    assert 'id="results"' in page and 'hx-get="/"' in page and 'id="map-link"' in page
    # htmx swaps only #results: a filtered response must contain the filtered table there
    resp = admin.client.get("/", params={"address": "brumeval"}, headers={"HX-Request": "true"})
    results = resp.text[resp.text.index('id="results"'):]
    assert "Brumeval" in results and 'href="/map?address=brumeval"' in resp.text
    page = admin.get("/map").text
    assert "data-autosubmit" in page
    checked = re.findall(r'data-state="(\w+)">\s*<input type="checkbox" (checked)?', page)
    assert {state for state, on in checked if on} == {"ongoing", "upcoming"}


def test_sorting_both_directions(admin, scraped):
    def first_and_last(**params):
        html = admin.get("/", params=params).text
        return re.findall(r'href="/announcements/(\d+)"', html)

    desc = first_and_last(sort="start")
    asc = first_and_last(sort="start", dir="asc")
    assert desc and asc and desc[0] != asc[0]
    html = admin.get("/", params={"sort": "start"}).text
    assert "sort=start&amp;dir=asc" in html and "Claim period ↓" in html
    html = admin.get("/", params={"sort": "start", "dir": "asc"}).text
    assert "Claim period ↑" in html and 'name="dir" value="asc"' in html


def test_alert_preview_lists_current_matches(admin, scraped):
    resp = admin.post("/alerts/new", {"match_type": "text", "query_text": "rue de Brumeval", "enabled": "1"})
    assert resp.status_code == 200
    with session_scope() as s:
        alert_id = s.scalar(select(Alert.id))
        expected = [a.id for a in s.scalars(select(Announcement)) if "brumeval" in (a.address_raw or "").lower()]
    # saving leads to the preview page, which lists the matches even though they predate the alert
    assert resp.url.path == f"/alerts/{alert_id}"
    assert expected and all(f'href="/announcements/{i}"' in resp.text for i in expected)
    assert f'href="/alerts/{alert_id}/edit"' in resp.text
    listing = admin.get("/alerts").text
    assert f'href="/alerts/{alert_id}/edit"' in listing and f'href="/alerts/{alert_id}"' in listing
    assert admin.get(f"/alerts/{alert_id}/edit").status_code == 200

    resp = admin.post(f"/alerts/{alert_id}/edit", {"match_type": "radius", "latitude": "0", "longitude": "0",
                                                   "radius_m": "100", "center_label": "Nowhere", "enabled": "1"})
    assert resp.url.path == f"/alerts/{alert_id}"
    assert "No announcement matches this alert yet." in resp.text and "data-circle" in resp.text


def test_alert_test_notification_sends_without_recording(admin, scraped, monkeypatch):
    from upw.alerts.notifiers import NOTIFIERS
    from upw.models import Notification

    sent = []

    class FakeNotifier:
        def validate_target(self, target):
            return True

        def send(self, target, message):
            sent.append((target, message))

    monkeypatch.setitem(NOTIFIERS, "email", FakeNotifier())
    admin.post("/channels", {"type": "email", "target": "me@example.org", "label": "Mine"})
    with session_scope() as s:
        channel_id = s.scalar(select(NotificationChannel.id))
    admin.post("/alerts/new", {"match_type": "text", "query_text": "rue de Brumeval", "name": "Home",
                               "channel_ids": str(channel_id), "enabled": "1"})
    with session_scope() as s:
        alert_id = s.scalar(select(Alert.id))

    resp = admin.post(f"/alerts/{alert_id}/test")
    assert resp.status_code == 200 and "Mine: sent" in resp.text
    assert len(sent) == 1
    target, message = sent[0]
    assert target == "me@example.org" and message.title.startswith("[Test]") and "Brumeval" in message.title
    with session_scope() as s:
        assert s.scalar(select(func.count(Notification.id))) == 0
    assert admin.post(f"/alerts/{alert_id}/test", csrf=False).status_code == 403


def test_export_csv_and_json_follow_filters(admin, scraped):
    import csv
    import io
    import json

    with session_scope() as s:
        total = s.scalar(select(func.count(Announcement.id)))
    page = admin.get("/?address=brumeval").text
    assert 'href="/export.csv?address=brumeval"' in page and 'href="/export.json?address=brumeval"' in page

    resp = admin.client.get("/export.csv")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/csv")
    assert resp.headers["content-disposition"].startswith('attachment; filename="urban-projects-')
    rows = list(csv.DictReader(io.StringIO(resp.content.decode("utf-8-sig"))))
    assert len(rows) == total  # every announcement, not only the first page
    assert rows[0]["url"].startswith("http://testserver/announcements/")

    data = json.loads(admin.client.get("/export.json", params={"address": "brumeval"}).content)
    assert data["filters"] == {"address": "brumeval"} and data["count"] == len(data["announcements"]) >= 1
    assert all("brumeval" in a["address"].lower() for a in data["announcements"])
    assert "addresses" in data["announcements"][0]
    assert admin.client.get("/export.xml").status_code == 404


def test_export_neutralises_spreadsheet_formulas():
    from upw.web.export import to_csv

    out = to_csv([{"id": 1, "address": "=HYPERLINK(\"x\")", "removed": True, "latitude": -1.5}])
    assert "'=HYPERLINK" in out and ",true," in out and "-1.5" in out


def test_admin_sends_or_discards_held_alerts(admin, monkeypatch):
    from upw import scheduler
    from upw.models import Notification
    from tests.test_dispatch import make_pending

    started: list[str] = []
    monkeypatch.setattr(scheduler, "run_now", lambda job: started.append(job) or True)
    ann_id = make_pending(("email", "discord"), status="held")
    assert "rue Neuve 1" in admin.get("/admin/held").text
    admin.post("/admin/held", {"action": "send", "announcement_ids": "999"})  # another announcement
    with session_scope() as s:
        assert set(s.scalars(select(Notification.status))) == {"held"}
    admin.post("/admin/held", {"action": "send", "announcement_ids": str(ann_id)})
    with session_scope() as s:
        assert set(s.scalars(select(Notification.status))) == {"pending"}
        for n in s.scalars(select(Notification)):
            n.status = "held"
    admin.post("/admin/held", {"action": "discard", "all": "1"})
    with session_scope() as s:
        assert set(s.scalars(select(Notification.status))) == {"discarded"}
    assert started == ["dispatch", "dispatch"]  # one delivery per "send", even when nothing matched


def test_browser_errors_are_html_pages(admin):
    resp = admin.post("/admin/runs/start", {"municipality": "liege", "kind": "nonsense"})
    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith("text/html")
    assert "The request could not be processed" in resp.text


def test_restore_refuses_a_corrupt_archive(admin):
    import io
    import zipfile

    from upw import paths

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("upw.db", b"not a database")
    resp = admin.post("/admin/system/restore", files={"archive": ("backup.zip", buf.getvalue(), "application/zip")})
    assert resp.status_code == 200 and resp.url.path == "/admin/system"
    assert "cannot be restored" in resp.text
    assert not (paths.restore_dir() / "pending.zip").exists()
