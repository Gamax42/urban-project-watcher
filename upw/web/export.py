"""Export of announcements as CSV or JSON (spec §7)."""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime

from upw.models import Announcement

FORMATS = ("csv", "json")

# Column order of the CSV export; the JSON export uses the same keys.
COLUMNS = (
    "id",
    "municipality",
    "file_number",
    "address",
    "postcode",
    "locality",
    "subject",
    "claim_start",
    "claim_end",
    "state",
    "removed",
    "latitude",
    "longitude",
    "position_precision",
    "first_seen_at",
    "last_seen_at",
    "removed_at",
    "source_url",
    "url",
)


def _iso(value: date | datetime | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        # Stored as naive UTC.
        return value.replace(microsecond=0).isoformat() + "Z"
    return value.isoformat()


def announcement_record(ann: Announcement, state: str, url: str) -> dict:
    return {
        "id": ann.id,
        "municipality": ann.municipality.name,
        "file_number": ann.file_number_raw,
        "address": ann.address_raw,
        "postcode": ann.postcode,
        "locality": ann.locality,
        "subject": ann.subject,
        "claim_start": _iso(ann.claim_start),
        "claim_end": _iso(ann.claim_end),
        "state": state,
        "removed": ann.removed_at is not None,
        "latitude": ann.latitude,
        "longitude": ann.longitude,
        "position_precision": ann.position_precision,
        "first_seen_at": _iso(ann.first_seen_at),
        "last_seen_at": _iso(ann.last_seen_at),
        "removed_at": _iso(ann.removed_at),
        "source_url": ann.source_url,
        "url": url,
    }


def addresses_of(ann: Announcement) -> list[dict]:
    """Sub-addresses with their own position (JSON export only)."""
    return [
        {"address": a.raw, "latitude": a.latitude, "longitude": a.longitude, "geocode_status": a.geocode_status}
        for a in ann.addresses
    ]


def _cell(value) -> object:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        # Scraped text must not run as a formula in a spreadsheet (CSV injection).
        return "'" + value
    return value


def to_csv(records: list[dict]) -> str:
    buffer = io.StringIO()
    # The BOM lets spreadsheet software detect UTF-8 (accents in addresses).
    buffer.write("\ufeff")
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, extrasaction="ignore", lineterminator="\r\n")
    writer.writeheader()
    for record in records:
        writer.writerow({k: _cell(v) for k, v in record.items()})
    return buffer.getvalue()


def to_json(records: list[dict], exported_at: datetime, filters: dict[str, str]) -> str:
    payload = {"exported_at": _iso(exported_at), "filters": filters, "count": len(records),
               "announcements": records}
    return json.dumps(payload, ensure_ascii=False, indent=2)
