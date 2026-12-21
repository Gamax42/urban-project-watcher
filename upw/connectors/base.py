"""Connector contract shared by all municipalities (spec §4.2).

Each municipality portal is completely different: connectors share no extraction logic,
only this output contract. Normalisation, change detection, geocoding and alerts are
generic and live outside the connectors.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from upw.anomalies import AnomalyKind

Mode = Literal["quick", "full"]


@dataclass
class RawAnnouncement:
    source_id: str  # stable identifier of the announcement on the source site
    file_number: str | None
    address: str | None
    subject: str | None
    claim_start: str | None  # raw text, parsed later
    claim_end: str | None
    source_url: str | None
    raw_fields: dict[str, str] = field(default_factory=dict)
    source_id_generated: bool = False
    title: str | None = None


@dataclass
class SourceWarning:
    """Problem noticed while parsing; becomes an anomaly (spec §4.8)."""

    kind: AnomalyKind
    details: dict = field(default_factory=dict)


@dataclass
class FetchedPage:
    url: str
    status: int  # 200, or 304 when the cached body was reused
    body: str
    fetched_at: datetime
    etag: str | None = None
    last_modified: str | None = None
    not_modified: bool = False


@dataclass
class FetchResult:
    announcements: list[RawAnnouncement]
    complete: bool  # True only in "full" mode when every page was read without error
    pages_read: int
    not_modified: bool  # every page answered 304
    warnings: list[SourceWarning] = field(default_factory=list)
    pages: list[FetchedPage] = field(default_factory=list)
    structure_ok: bool = True  # expected page markers were found
    error: str | None = None  # set when a later page failed (partial result)


class Fetcher(Protocol):
    def get(self, url: str) -> FetchedPage: ...


class Connector(Protocol):
    code: str
    name: str
    city: str  # city name used for geocoding fallbacks
    list_url: str
    default_crawl_delay: float
    # Bounding box of the municipality territory: (min_lon, min_lat, max_lon, max_lat)
    bbox: tuple[float, float, float, float]

    def fetch(self, mode: Mode, fetcher: Fetcher) -> FetchResult: ...

    def parse(self, pages: list[FetchedPage], complete: bool) -> FetchResult:
        """Parse already-fetched pages (used by fetch and by the 'reprocess' command)."""
        ...
