"""Test doubles for the network-facing parts (site, Nominatim, notifiers)."""

from __future__ import annotations

import hashlib
from datetime import datetime

from upw.connectors.base import FetchedPage
from upw.connectors.liege import LiegeConnector

LIST_URL = LiegeConnector.list_url
PAGE2_URL = f"{LIST_URL}?b_start:int=70"


class FakeFetcher:
    """Serves pages from a dict {url: html}; records requested URLs."""

    def __init__(self, pages: dict[str, str], fail: set[str] | None = None) -> None:
        self.pages = pages
        self.fail = fail or set()
        self.requested: list[str] = []

    def get(self, url: str) -> FetchedPage:
        self.requested.append(url)
        if url in self.fail:
            raise RuntimeError(f"boom {url}")
        return FetchedPage(url=url, status=200, body=self.pages[url], fetched_at=datetime(2026, 12, 21, 9, 0))


class FakeGeocoder:
    """Returns a deterministic point inside Liège for any query, except streets listed in ``unknown``."""

    def __init__(self, unknown: tuple[str, ...] = ()) -> None:
        self.unknown = unknown
        self.calls: list[dict] = []

    def search(self, params: dict, use_cache: bool = True) -> list[dict]:
        self.calls.append(params)
        text = str(params.get("street") or params.get("q") or "")
        if any(u.lower() in text.lower() for u in self.unknown):
            return []
        h = int(hashlib.sha1(text.encode()).hexdigest(), 16)
        lat = 50.60 + (h % 1000) / 20000
        lon = 5.55 + (h // 1000 % 1000) / 20000
        return [{"lat": str(lat), "lon": str(lon), "display_name": text,
                 "address": {"house_number": "1", "road": text, "postcode": params.get("postalcode") or "4000"}}]


class RecordingNotifier:
    def __init__(self, type_: str = "email", fail: bool = False) -> None:
        self.type = type_
        self.fail = fail
        self.sent: list[tuple[str, object]] = []

    def validate_target(self, target: str) -> bool:
        return True

    def send(self, target, message) -> None:
        from upw.alerts.notifiers import NotifierError

        if self.fail:
            raise NotifierError("down")
        self.sent.append((target, message))
