"""Generic normalisation of connector output (independent of the municipality)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlsplit

from upw.connectors.base import RawAnnouncement
from upw.normalize.dates import parse_date
from upw.normalize.file_numbers import normalize_file_number
from upw.normalize.text import clean


def safe_url(value: str | None) -> str | None:
    """Keep only http(s) links from the source: they end up in pages and notifications."""
    if not value:
        return None
    value = value.strip()
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    return value if parts.scheme in ("http", "https") and parts.netloc else None

REQUIRED_FIELDS = ("file_number", "address", "subject", "claim_start", "claim_end")


@dataclass
class NormalizedAnnouncement:
    source_id: str
    source_id_generated: bool
    file_number_raw: str | None
    file_number_key: str | None
    address_raw: str | None
    subject: str | None
    claim_start_raw: str | None
    claim_end_raw: str | None
    claim_start_parsed: date | None
    claim_end_parsed: date | None
    source_url: str | None
    raw_fields: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    unreadable_dates: list[str] = field(default_factory=list)

    def source_payload(self) -> dict:
        """What the source said, used for versions and change detection."""
        return {
            "source_id": self.source_id,
            "file_number": self.file_number_raw,
            "address": self.address_raw,
            "subject": self.subject,
            "claim_start": self.claim_start_raw,
            "claim_end": self.claim_end_raw,
            "source_url": self.source_url,
            "raw_fields": self.raw_fields,
        }

    def content_hash(self) -> str:
        payload = {k: v for k, v in self.source_payload().items() if k not in ("source_id", "source_url")}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def normalize_announcement(raw: RawAnnouncement) -> NormalizedAnnouncement:
    file_number = clean(raw.file_number) or None
    address = clean(raw.address) or None
    subject = clean(raw.subject) or None
    start_raw = clean(raw.claim_start) or None
    end_raw = clean(raw.claim_end) or None
    start = parse_date(start_raw)
    end = parse_date(end_raw)

    values = {"file_number": file_number, "address": address, "subject": subject,
              "claim_start": start_raw, "claim_end": end_raw}
    missing = [name for name in REQUIRED_FIELDS if not values[name]]
    unreadable = [name for name, rawv, parsed in (("claim_start", start_raw, start), ("claim_end", end_raw, end))
                  if rawv and parsed is None]

    return NormalizedAnnouncement(
        source_id=raw.source_id,
        source_id_generated=raw.source_id_generated,
        file_number_raw=file_number,
        file_number_key=normalize_file_number(file_number),
        address_raw=address,
        subject=subject,
        claim_start_raw=start_raw,
        claim_end_raw=end_raw,
        claim_start_parsed=start,
        claim_end_parsed=end,
        source_url=safe_url(raw.source_url),
        raw_fields={clean(k) or k: clean(v) or "" for k, v in (raw.raw_fields or {}).items()},
        missing=missing,
        unreadable_dates=unreadable,
    )
