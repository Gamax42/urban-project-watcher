"""Manual corrections of announcements by administrators (spec §4.8, point 5).

A correction ("override") replaces the value published by the source for one field. Overrides are
stored in ``Announcement.field_overrides`` as ``{field: {"value": ..., "source": ..., "conflict": ...}}``:

- ``value``: the corrected value;
- ``source``: what the source said when the correction was made;
- ``conflict``: a later, different source value. Change detection keeps the correction and
  records an anomaly instead.

The field setters below are shared with change detection, which applies source values the same way.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from upw.geocoding import update_primary_point
from upw.models import Announcement, AnnouncementAddress, ChangeType, GeocodeStatus, Precision
from upw.normalize.addresses import parse_address
from upw.normalize.dates import parse_date
from upw.normalize.file_numbers import normalize_file_number

OVERRIDABLE_FIELDS = ("file_number_raw", "address_raw", "claim_start", "claim_end")
DATE_FIELDS = ("claim_start", "claim_end")
POSITION = "position"  # override of the map point: {"value": [lat, lon]}


def serialize(value: Any) -> Any:
    """JSON form of a field value, as stored in overrides."""
    if isinstance(value, date):
        return value.isoformat()
    return value


# ----------------------------------------------------------------------------- field setters
def apply_address(ann: Announcement, address_raw: str | None, force: bool = False) -> bool:
    """Set address-derived columns and rebuild sub-addresses. Returns True if the address changed."""
    if not force and address_raw == ann.address_raw and ann.addresses:
        return False
    ann.address_raw = address_raw
    parsed = parse_address(address_raw)
    ann.address_normalized = parsed.normalized if parsed else None
    ann.postcode = parsed.postcode if parsed else None
    ann.locality = parsed.locality_display if parsed else None
    ann.locality_key = parsed.locality_key if parsed else None
    ann.addresses.clear()
    if parsed:
        for pos, sub in enumerate(parsed.subaddresses):
            ann.addresses.append(
                AnnouncementAddress(
                    position=pos,
                    raw=sub.raw,
                    street=sub.street,
                    numbers=sub.numbers,
                    street_normalized=sub.street_normalized,
                    geocode_status=GeocodeStatus.PENDING,
                )
            )
    if POSITION not in (ann.field_overrides or {}):
        ann.latitude = ann.longitude = None
        ann.position_precision = None
    return True


def apply_file_number(ann: Announcement, raw: str | None) -> None:
    ann.file_number_raw = raw
    ann.file_number_key = normalize_file_number(raw)


# ----------------------------------------------------------------------------- corrections
@dataclass
class CorrectionForm:
    """What an administrator submitted. Only submitted fields are changed."""

    values: dict[str, str] = field(default_factory=dict)  # field name (OVERRIDABLE_FIELDS) -> text
    cleared: set[str] = field(default_factory=set)  # fields, or POSITION, to set back to the source value
    latitude: str = ""
    longitude: str = ""


@dataclass
class CorrectionError:
    kind: str  # invalid_date | invalid_position
    value: str = ""


@dataclass
class CorrectionResult:
    errors: list[CorrectionError] = field(default_factory=list)
    gained_point: bool = False  # the announcement got a map point: radius alerts must be re-evaluated


def source_values(ann: Announcement) -> dict[str, Any]:
    """Latest values seen on the source for the overridable fields (serialized)."""
    latest = next((v.raw_payload for v in ann.versions if v.change_type != ChangeType.OVERRIDE), None) or {}
    values: dict[str, Any] = {
        "file_number_raw": latest.get("file_number"),
        "address_raw": latest.get("address"),
        "claim_start": serialize(ann.claim_start),
        "claim_end": serialize(ann.claim_end),
    }
    for name, ov in (ann.field_overrides or {}).items():
        if name in values:
            # The conflicting value if the source changed since the correction.
            values[name] = ov["conflict"] if "conflict" in ov else ov.get("source")
    return values


def _parse_date_input(text: str) -> date | None:
    """A date typed by an administrator: the source formats, or ISO. Raises ValueError."""
    parsed = parse_date(text)
    return parsed if parsed is not None else date.fromisoformat(text)


def apply_corrections(ann: Announcement, form: CorrectionForm, author: str, now: datetime) -> CorrectionResult:
    """Validate and apply an administrator's corrections, and record them as a version.

    Nothing is changed when the result has errors.
    """
    result = CorrectionResult()
    overrides = dict(ann.field_overrides or {})
    sources = source_values(ann)
    _update_field_overrides(ann, form, overrides, sources, result.errors)
    _update_position_override(ann, form, overrides, result.errors)
    if result.errors:
        return result

    ann.field_overrides = overrides
    result.gained_point = _apply_effective_values(ann, overrides, sources, position_cleared=POSITION in form.cleared)
    ann.append_version(
        ChangeType.OVERRIDE, now, raw_payload={"overrides": overrides, "by": author},
        file_number_raw=ann.file_number_raw, address_raw=ann.address_raw, subject=ann.subject,
        claim_start=ann.claim_start, claim_end=ann.claim_end, source_url=ann.source_url,
    )
    return result


def _update_field_overrides(ann: Announcement, form: CorrectionForm, overrides: dict, sources: dict,
                            errors: list[CorrectionError]) -> None:
    for name in OVERRIDABLE_FIELDS:
        if name in form.cleared:
            overrides.pop(name, None)
            continue
        if name not in form.values:
            continue
        text = form.values[name].strip()
        if name in DATE_FIELDS:
            try:
                value = serialize(_parse_date_input(text)) if text else None
            except ValueError:
                errors.append(CorrectionError("invalid_date", text))
                continue
        else:
            value = text or None
        if value == serialize(getattr(ann, name)):
            continue
        if value == sources.get(name):
            overrides.pop(name, None)  # back to what the source says: no correction needed
        else:
            overrides[name] = {"value": value, "source": sources.get(name)}


def _update_position_override(ann: Announcement, form: CorrectionForm, overrides: dict,
                              errors: list[CorrectionError]) -> None:
    lat_text, lon_text = form.latitude.strip(), form.longitude.strip()
    if POSITION in form.cleared:
        overrides.pop(POSITION, None)
    elif lat_text and lon_text:
        try:
            lat, lon = float(lat_text), float(lon_text)
        except ValueError:
            errors.append(CorrectionError("invalid_position"))
            return
        if (lat, lon) != (ann.latitude, ann.longitude):
            overrides[POSITION] = {"value": [lat, lon]}


def _apply_effective_values(ann: Announcement, overrides: dict, sources: dict, *, position_cleared: bool) -> bool:
    """Set each field to its correction if there is one, otherwise to the source value.

    Returns True if the announcement gained a map point.
    """
    def effective(name: str) -> Any:
        return overrides[name]["value"] if name in overrides else sources[name]

    apply_file_number(ann, effective("file_number_raw"))
    address_changed = apply_address(ann, effective("address_raw"))
    for name in DATE_FIELDS:
        value = effective(name)
        setattr(ann, name, date.fromisoformat(value) if value else None)
    if POSITION in overrides:
        ann.latitude, ann.longitude = overrides[POSITION]["value"]
        ann.position_precision = Precision.HOUSE
        return True
    if position_cleared or address_changed:
        return update_primary_point(ann)
    return False
