"""Notifier registry."""

from __future__ import annotations

from upw.alerts.notifiers.base import Message, MessageField, Notifier, NotifierError
from upw.alerts.notifiers.discord import DiscordNotifier
from upw.alerts.notifiers.email import EmailNotifier

NOTIFIERS: dict[str, Notifier] = {
    "email": EmailNotifier(),
    "discord": DiscordNotifier(),
}

CHANNEL_TYPES = tuple(NOTIFIERS)


def get_notifier(channel_type: str) -> Notifier:
    return NOTIFIERS[channel_type]


__all__ = ["CHANNEL_TYPES", "Message", "MessageField", "NotifierError", "get_notifier", "NOTIFIERS"]
