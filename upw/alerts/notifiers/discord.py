"""Discord notifier using channel webhooks (no bot needed)."""

from __future__ import annotations

import re

import httpx

from upw.alerts.notifiers.base import Message, NotifierError

WEBHOOK_RE = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+/?$")


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class DiscordNotifier:
    type = "discord"

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client

    def validate_target(self, target: str) -> bool:
        return bool(WEBHOOK_RE.fullmatch(target.strip()))

    def payload(self, message: Message) -> dict:
        links = [f"[{label}]({url})" for label, url in message.links]
        description = "\n".join(x for x in [message.intro, *message.lines, *links] if x)
        embed: dict = {
            "title": _truncate(message.title, 256),
            "color": message.color,
            "fields": [
                {"name": _truncate(f.name, 256), "value": _truncate(f.value or "—", 1024), "inline": False}
                for f in message.fields[:25]
            ],
        }
        if description:
            embed["description"] = _truncate(description, 4000)
        if message.url:
            embed["url"] = message.url
        if message.footer:
            embed["footer"] = {"text": _truncate(message.footer, 2048)}
        return {"username": "Urban Project Watcher", "embeds": [embed], "allowed_mentions": {"parse": []}}

    def send(self, target: str, message: Message) -> None:
        if not self.validate_target(target):
            raise NotifierError("Invalid Discord webhook URL")
        client = self.client or httpx.Client(timeout=20.0)
        try:
            resp = client.post(target, json=self.payload(message))
        except httpx.HTTPError as exc:
            raise NotifierError(f"Discord error: {exc}") from exc
        finally:
            if self.client is None:
                client.close()
        if resp.status_code >= 300:
            raise NotifierError(f"Discord returned HTTP {resp.status_code}: {resp.text[:200]}")
