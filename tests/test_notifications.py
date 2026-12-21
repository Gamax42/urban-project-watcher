"""Rendering of alert notifications, and delivery by the email and Discord notifiers.

SMTP servers and Discord webhooks are replaced by fakes: nothing leaves the machine.
"""

from __future__ import annotations

import json
import smtplib
from types import SimpleNamespace

import httpx
import pytest

from upw import settings
from upw.alerts.dispatch import announcement_message, osm_url
from upw.alerts.notifiers import Message, MessageField, NotifierError
from upw.alerts.notifiers.discord import DiscordNotifier
from upw.alerts.notifiers.email import EmailNotifier, render_html
from upw.i18n import translator


def _ann(**kw):
    base = dict(id=1, address_raw="Rue de Brumeval 10", subject="Works", file_number_raw="F1",
                claim_start=None, claim_end=None, municipality=SimpleNamespace(name="Liège"),
                date_corrected=False, latitude=50.648, longitude=5.578, position_precision="house")
    base.update(kw)
    return SimpleNamespace(**base)


def test_notification_links_to_the_place_on_openstreetmap():
    url = osm_url(50.648, 5.578)
    assert url == "https://www.openstreetmap.org/?mlat=50.648000&mlon=5.578000#map=18/50.648000/5.578000"
    message = announcement_message(translator("en"), _ann(), ["Home"])
    assert message.links == [("View the place on OpenStreetMap", url)]
    assert url in message.as_text()
    assert url.replace("&", "&amp;") in render_html(message)
    assert f"[View the place on OpenStreetMap]({url})" in DiscordNotifier().payload(message)["embeds"][0]["description"]

    approx = announcement_message(translator("fr"), _ann(position_precision="street"), ["Home"])
    assert approx.links[0][0] == "Voir l'endroit sur OpenStreetMap (emplacement approximatif)"
    assert announcement_message(translator("en"), _ann(latitude=None, longitude=None), ["Home"]).links == []


# ----------------------------------------------------------------------------- email

class FakeSMTP:
    """Stands for smtplib.SMTP / SMTP_SSL and records what the notifier does."""

    instances: list[FakeSMTP] = []
    fail: Exception | None = None

    def __init__(self, host, port, **kw) -> None:
        self.host, self.port, self.kw = host, port, kw
        self.calls: list[tuple] = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.calls.append(("quit",))

    def starttls(self, context=None) -> None:
        self.calls.append(("starttls",))

    def login(self, user, password) -> None:
        self.calls.append(("login", user, password))

    def send_message(self, msg) -> None:
        if FakeSMTP.fail:
            raise FakeSMTP.fail
        self.calls.append(("send", msg))


class FakeSMTPSSL(FakeSMTP):
    pass


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.instances, FakeSMTP.fail = [], None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    settings.set_many({"email.host": "smtp.test", "email.port": 587, "email.security": "starttls",
                       "email.username": "bot@example.org", "email.password": "secret",
                       "email.from_address": ""})
    return FakeSMTP


MESSAGE = Message(title="New project:\r\nBcc: victim@example.org", intro="Hi",
                  fields=[MessageField("Address", "<b>rue</b>")], url="https://upw.test/a/1", url_label="Open")


def test_email_over_starttls_with_login(smtp):
    EmailNotifier().send(" someone@example.org ", MESSAGE)
    (server,) = smtp.instances
    assert type(server) is FakeSMTP and (server.host, server.port) == ("smtp.test", 587)
    assert [c[0] for c in server.calls] == ["starttls", "login", "send", "quit"]
    assert server.calls[1] == ("login", "bot@example.org", "secret")
    msg = server.calls[2][1]
    assert msg["To"] == "someone@example.org"
    assert msg["From"] == "Urban Project Watcher <bot@example.org>"
    assert msg["Subject"] == "New project: Bcc: victim@example.org"  # no header injection
    assert msg["Bcc"] is None
    html_part = msg.get_body(("html",)).get_content()
    assert "&lt;b&gt;rue&lt;/b&gt;" in html_part and "https://upw.test/a/1" in html_part
    assert "Address: <b>rue</b>" in msg.get_body(("plain",)).get_content()


def test_email_over_ssl_and_without_encryption(smtp):
    settings.set_many({"email.security": "ssl", "email.port": 465,
                       "email.from_address": "Watcher <alerts@example.org>"})
    EmailNotifier().send("someone@example.org", MESSAGE)
    server = smtp.instances[-1]
    assert type(server) is FakeSMTPSSL and server.port == 465
    assert "starttls" not in [c[0] for c in server.calls]
    assert server.calls[1][1]["From"] == "Watcher <alerts@example.org>"

    settings.set_many({"email.security": "none", "email.port": 25, "email.username": "",
                       "email.from_address": "alerts@example.org"})
    EmailNotifier().send("someone@example.org", MESSAGE)
    assert [c[0] for c in smtp.instances[-1].calls] == ["send", "quit"]  # no TLS, no login


def test_email_errors_become_notifier_errors(smtp):
    smtp.fail = smtplib.SMTPAuthenticationError(535, b"bad credentials")
    with pytest.raises(NotifierError, match="SMTP error"):
        EmailNotifier().send("someone@example.org", MESSAGE)
    settings.set_many({"email.host": ""})
    with pytest.raises(NotifierError, match="not configured"):
        EmailNotifier().send("someone@example.org", MESSAGE)


@pytest.mark.parametrize(("target", "valid"), [("a@b.be", True), (" a@b.be ", True), ("a@b", False),
                                               ("a b@c.be", False), ("", False)])
def test_email_addresses_are_validated(target, valid):
    assert EmailNotifier().validate_target(target) is valid


# ----------------------------------------------------------------------------- Discord
WEBHOOK = "https://discord.com/api/webhooks/123/abc-DEF_1"


def discord(handler) -> tuple[DiscordNotifier, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    return DiscordNotifier(httpx.Client(transport=httpx.MockTransport(record))), requests


def test_discord_posts_an_embed_without_mentions():
    notifier, requests = discord(lambda r: httpx.Response(204))
    long = Message(title="T" * 300, intro="@everyone look", fields=[MessageField("F", "")], footer="foot")
    notifier.send(WEBHOOK, long)
    payload = json.loads(requests[0].content)
    embed = payload["embeds"][0]
    assert payload["allowed_mentions"] == {"parse": []}  # "@everyone" in source text pings nobody
    assert len(embed["title"]) == 256 and embed["title"].endswith("…")
    assert embed["fields"] == [{"name": "F", "value": "—", "inline": False}]
    assert embed["footer"] == {"text": "foot"} and "url" not in embed


def test_discord_errors_become_notifier_errors():
    notifier, _ = discord(lambda r: httpx.Response(404, text="Unknown Webhook"))
    with pytest.raises(NotifierError, match="HTTP 404: Unknown Webhook"):
        notifier.send(WEBHOOK, MESSAGE)

    def offline(request):
        raise httpx.ConnectError("offline")

    notifier, _ = discord(offline)
    with pytest.raises(NotifierError, match="Discord error"):
        notifier.send(WEBHOOK, MESSAGE)

    notifier, requests = discord(lambda r: httpx.Response(204))
    with pytest.raises(NotifierError, match="Invalid"):
        notifier.send("https://evil.example/api/webhooks/1/x", MESSAGE)
    assert requests == []  # an invalid target is never contacted


@pytest.mark.parametrize(("target", "valid"), [
    (WEBHOOK, True), ("https://canary.discord.com/api/webhooks/1/x", True),
    ("https://discordapp.com/api/webhooks/1/x/", True), ("http://discord.com/api/webhooks/1/x", False),
    ("https://discord.com.evil.test/api/webhooks/1/x", False), ("https://discord.com/api/webhooks/x/y", False),
])
def test_discord_webhooks_are_validated(target, valid):
    assert DiscordNotifier().validate_target(target) is valid
