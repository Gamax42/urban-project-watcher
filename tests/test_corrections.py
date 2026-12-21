"""Manual corrections by administrators (upw.corrections) and how change detection keeps them."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import func, select

from upw.anomalies import AnomalyKind
from upw.connectors.base import RawAnnouncement
from upw.corrections import POSITION, CorrectionForm, apply_address, apply_corrections, apply_file_number
from upw.db import session_scope
from upw.models import Announcement, Anomaly, ChangeType, Municipality
from upw.normalize.announcement import normalize_announcement
from upw.scraping.changes import ChangeEngine

NOW = datetime(2026, 12, 21, 9, 0)
ADDRESS = "rue de Brumeval 10 à 4020 Jupille"
PAYLOAD = {"source_id": "s1", "file_number": "15433 - D", "address": ADDRESS, "subject": "Works",
           "claim_start": "22/12/2026", "claim_end": "14/01/2027", "source_url": None, "raw_fields": {}}


def make_announcement(s) -> Announcement:
    mun = s.scalar(select(Municipality).where(Municipality.code == "liege"))
    ann = Announcement(municipality_id=mun.id, source_id="s1", source_aliases=[], field_overrides={},
                       subject="Works", claim_start=date(2026, 12, 22), claim_end=date(2027, 1, 14),
                       first_seen_at=NOW, last_seen_at=NOW)
    s.add(ann)
    apply_file_number(ann, PAYLOAD["file_number"])
    apply_address(ann, ADDRESS)
    ann.append_version(ChangeType.CREATED, NOW, raw_payload=PAYLOAD, file_number_raw=ann.file_number_raw,
                       address_raw=ADDRESS, subject="Works", claim_start=ann.claim_start, claim_end=ann.claim_end)
    s.flush()
    return ann


def test_correction_is_recorded_with_the_source_value(db):
    ann = make_announcement(db)
    result = apply_corrections(ann, CorrectionForm(values={"address_raw": "rue Neuve 1, 4000 Liège",
                                                           "claim_end": "2027-01-31"}), "admin@x", NOW)
    assert result.errors == [] and not result.gained_point
    assert ann.address_raw == "rue Neuve 1, 4000 Liège"
    assert [a.street for a in ann.addresses] == ["rue Neuve"]
    assert ann.claim_end == date(2027, 1, 31)
    assert ann.field_overrides["address_raw"] == {"value": "rue Neuve 1, 4000 Liège", "source": ADDRESS}
    assert ann.field_overrides["claim_end"] == {"value": "2027-01-31", "source": "2027-01-14"}
    assert ann.current_version == 2 and ann.versions[-1].change_type == ChangeType.OVERRIDE
    assert ann.versions[-1].raw_payload["by"] == "admin@x"


def test_setting_back_the_source_value_removes_the_correction(db):
    ann = make_announcement(db)
    apply_corrections(ann, CorrectionForm(values={"address_raw": "rue Neuve 1"}), "admin@x", NOW)
    apply_corrections(ann, CorrectionForm(values={"address_raw": ADDRESS}), "admin@x", NOW)
    assert "address_raw" not in ann.field_overrides and ann.address_raw == ADDRESS
    apply_corrections(ann, CorrectionForm(values={"file_number_raw": "X"}), "admin@x", NOW)
    apply_corrections(ann, CorrectionForm(cleared={"file_number_raw"}), "admin@x", NOW)
    assert ann.field_overrides == {} and ann.file_number_key == "15433-D"


def test_invalid_input_changes_nothing(db):
    ann = make_announcement(db)
    result = apply_corrections(ann, CorrectionForm(values={"claim_start": "not a date", "address_raw": "rue Neuve"},
                                                   latitude="north", longitude="5.5"), "admin@x", NOW)
    assert [e.kind for e in result.errors] == ["invalid_date", "invalid_position"]
    assert result.errors[0].value == "not a date"
    assert ann.field_overrides == {} and ann.address_raw == ADDRESS and ann.current_version == 1


def test_dates_accept_the_source_format(db):
    ann = make_announcement(db)
    assert apply_corrections(ann, CorrectionForm(values={"claim_start": "23/12/2026"}), "a", NOW).errors == []
    assert ann.claim_start == date(2026, 12, 23)


def test_position_correction_and_clearing(db):
    ann = make_announcement(db)
    sub = ann.addresses[0]
    sub.latitude, sub.longitude, sub.geocode_precision = 50.64, 5.60, "street"
    result = apply_corrections(ann, CorrectionForm(latitude="50.65", longitude="5.58"), "a", NOW)
    assert result.gained_point
    assert (ann.latitude, ann.longitude, ann.position_precision) == (50.65, 5.58, "house")
    assert ann.field_overrides[POSITION] == {"value": [50.65, 5.58]}

    apply_corrections(ann, CorrectionForm(cleared={POSITION}), "a", NOW)
    assert POSITION not in ann.field_overrides
    assert (ann.latitude, ann.longitude, ann.position_precision) == (50.64, 5.60, "street")


def test_a_later_source_change_keeps_the_correction_and_is_reported():
    with session_scope() as s:
        ann = make_announcement(s)
        apply_corrections(ann, CorrectionForm(values={"address_raw": "rue Neuve 1, 4000 Liège"}), "a", NOW)
        ann.content_hash = "before"  # force the engine to look at the fields again

    raw = RawAnnouncement(source_id="s1", file_number="15433 - D", address="rue de Brumeval 12 à 4020 Jupille",
                          subject="Works", claim_start="22/12/2026", claim_end="14/01/2027", source_url=None)
    for _ in range(2):  # the second run must not report the same conflict again
        with session_scope() as s:
            mun = s.scalar(select(Municipality).where(Municipality.code == "liege"))
            ChangeEngine(s, mun, None, NOW, complete=False, initial=False).apply([normalize_announcement(raw)])

    with session_scope() as s:
        ann = s.scalar(select(Announcement).where(Announcement.source_id == "s1"))
        assert ann.address_raw == "rue Neuve 1, 4000 Liège"
        assert ann.field_overrides["address_raw"]["conflict"] == "rue de Brumeval 12 à 4020 Jupille"
        conflicts = s.scalar(select(func.count()).select_from(Anomaly)
                             .where(Anomaly.kind == AnomalyKind.OVERRIDE_CONFLICT))
        assert conflicts == 1
