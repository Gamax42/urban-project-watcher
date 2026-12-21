"""Email notifier over SMTP (Gmail with an app password works out of the box)."""

from __future__ import annotations

import html
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

from upw import settings
from upw.alerts.notifiers.base import Message, NotifierError

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def render_html(message: Message) -> str:
    esc = html.escape
    rows = "".join(
        f"<tr><th style='text-align:left;padding:4px 12px 4px 0;vertical-align:top'>{esc(f.name)}</th>"
        f"<td style='padding:4px 0'>{esc(f.value)}</td></tr>"
        for f in message.fields
    )
    lines = "".join(f"<p style='margin:4px 0'>{esc(line)}</p>" for line in message.lines)
    link = (
        f"<p><a href='{esc(message.url)}' style='color:#1e88e5'>{esc(message.url_label or message.url)}</a></p>"
        if message.url
        else ""
    )
    link += "".join(f"<p><a href='{esc(url)}' style='color:#1e88e5'>{esc(label)}</a></p>"
                    for label, url in message.links)
    intro = f"<p>{esc(message.intro)}</p>" if message.intro else ""
    footer = f"<p style='color:#777;font-size:12px'>{esc(message.footer)}</p>" if message.footer else ""
    return (
        "<html><body style='font-family:Arial,sans-serif;font-size:14px;color:#222'>"
        f"<h2 style='font-size:18px'>{esc(message.title)}</h2>{intro}"
        f"<table>{rows}</table>{lines}{link}{footer}</body></html>"
    )


class EmailNotifier:
    type = "email"

    def validate_target(self, target: str) -> bool:
        return bool(EMAIL_RE.fullmatch(target.strip()))

    @staticmethod
    def configured() -> bool:
        return bool(settings.get("email.host") and (settings.get("email.from_address") or settings.get("email.username")))

    def send(self, target: str, message: Message) -> None:
        host = settings.get("email.host")
        port = int(settings.get("email.port"))
        security = settings.get("email.security")
        username = settings.get("email.username")
        password = settings.get("email.password")
        sender = settings.get("email.from_address") or username
        if not host or not sender:
            raise NotifierError("SMTP is not configured")

        msg = EmailMessage()
        # Titles contain text from the source site: never let a line break reach a header.
        msg["Subject"] = " ".join(message.title.split())
        name, addr = parseaddr(sender)
        msg["From"] = formataddr((name or "Urban Project Watcher", addr or sender))
        msg["To"] = target.strip()
        msg["Message-ID"] = make_msgid(domain=(addr or sender).split("@")[-1])
        msg.set_content(message.as_text())
        msg.add_alternative(render_html(message), subtype="html")

        try:
            if security == "ssl":
                with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30) as smtp:
                    if username:
                        smtp.login(username, password)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=30) as smtp:
                    if security == "starttls":
                        smtp.starttls(context=ssl.create_default_context())
                    if username:
                        smtp.login(username, password)
                    smtp.send_message(msg)
        except (smtplib.SMTPException, OSError, ValueError) as exc:
            raise NotifierError(f"SMTP error: {exc}") from exc
