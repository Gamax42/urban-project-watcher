"""Notifier interface (spec §9.4): adding a channel = adding a class and a ``type`` value."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class MessageField:
    name: str
    value: str


@dataclass
class Message:
    title: str
    intro: str = ""
    fields: list[MessageField] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    url: str | None = None
    url_label: str = ""
    # Secondary links (label, url), e.g. the place on OpenStreetMap.
    links: list[tuple[str, str]] = field(default_factory=list)
    footer: str = ""
    color: int = 0x1E88E5

    def as_text(self) -> str:
        parts = [self.title, ""]
        if self.intro:
            parts += [self.intro, ""]
        parts += [f"{f.name}: {f.value}" for f in self.fields]
        if self.lines:
            parts += ["", *self.lines]
        if self.url:
            parts += ["", f"{self.url_label}: {self.url}" if self.url_label else self.url]
        if self.links:
            parts += ["", *(f"{label}: {url}" for label, url in self.links)]
        if self.footer:
            parts += ["", self.footer]
        return "\n".join(parts).strip() + "\n"


class NotifierError(Exception):
    pass


class Notifier(Protocol):
    type: str

    def validate_target(self, target: str) -> bool: ...

    def send(self, target: str, message: Message) -> None:
        """Deliver the message or raise NotifierError."""
        ...
