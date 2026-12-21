"""Change detection: new / updated / duplicate / replacement / removed (spec §4.5, §4.8)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from upw import anomalies
from upw.anomalies import AnomalyKind
from upw.corrections import apply_address, apply_file_number, serialize
from upw.models import Announcement, Breaker, ChangeType, Municipality, ScrapeRun
from upw.normalize.announcement import NormalizedAnnouncement
from upw.normalize.dates import INITIAL_IMPORT_DAYS_BEFORE, MAX_DAYS_BEFORE_DETECTION, check_period, parse_date
from upw.normalize.text import normalize_text

log = logging.getLogger(__name__)

REPLACEMENT_WINDOW = timedelta(days=30)
REMOVAL_CONFIRMATIONS = 2  # consecutive complete runs without the announcement
FLOOD_REMOVAL_CONFIRMATIONS = 4  # when the removal breaker trips, wait for more confirmations


@dataclass
class BreakerConfig:
    max_new: int = 15
    max_removed: int = 15
    max_removed_pct: float = 20.0


@dataclass
class ChangeResult:
    created_ids: list[int] = field(default_factory=list)
    updated_ids: list[int] = field(default_factory=list)
    removed_ids: list[int] = field(default_factory=list)
    reappeared_ids: list[int] = field(default_factory=list)
    address_changed_ids: list[int] = field(default_factory=list)
    aliased: int = 0
    replaced: int = 0
    breaker: Breaker | None = None


# --------------------------------------------------------------------------- helpers
def _add_version(ann: Announcement, payload: dict, change_type: ChangeType, run_id: int | None,
                 now: datetime) -> None:
    """Record what the source said (``payload``, see ``NormalizedAnnouncement.source_payload``)."""
    ann.append_version(
        change_type, now, raw_payload=payload, scrape_run_id=run_id,
        file_number_raw=payload.get("file_number"),
        address_raw=payload.get("address"),
        subject=payload.get("subject"),
        claim_start=parse_date(payload.get("claim_start")),
        claim_end=parse_date(payload.get("claim_end")),
        source_url=payload.get("source_url"),
    )


def _overlaps(a_start: date | None, a_end: date | None, b_start: date | None, b_end: date | None) -> bool:
    if None in (a_start, a_end, b_start, b_end):
        return False
    return a_start <= b_end and b_start <= a_end  # type: ignore[operator]


# --------------------------------------------------------------------------- engine
class ChangeEngine:
    def __init__(
        self,
        session: Session,
        municipality: Municipality,
        run: ScrapeRun | None,
        now: datetime,
        *,
        reference_date: date | None = None,
        complete: bool,
        initial: bool,
        suppress_alerts: bool = False,
        breakers: BreakerConfig | None = None,
    ) -> None:
        self.s = session
        self.municipality = municipality
        self.run = run
        self.run_id = run.id if run else None
        self.now = now
        self.reference_date = reference_date or now.date()
        self.complete = complete
        self.initial = initial
        self.suppress_alerts = suppress_alerts
        self.breakers = breakers or BreakerConfig()
        self.result = ChangeResult()

    # ------------------------------------------------------------------ anomalies
    def _anomaly(self, kind: AnomalyKind, details: dict, ann: Announcement | None, key: str | None) -> None:
        anomalies.record(
            self.s,
            kind,
            details,
            municipality_id=self.municipality.id,
            announcement_id=ann.id if ann is not None and ann.id else None,
            scrape_run_id=self.run_id,
            dedupe_key=key,
        )

    # ------------------------------------------------------------------ field application
    def _set_source_fields(self, ann: Announcement, it: NormalizedAnnouncement, is_new: bool) -> bool:
        """Apply source values (respecting admin overrides). Returns True if the address changed."""
        if is_new or ann.initial_import:
            ref = self.reference_date if is_new else ann.first_seen_at.date()
            days_before = INITIAL_IMPORT_DAYS_BEFORE if (self.initial if is_new else ann.initial_import) \
                else MAX_DAYS_BEFORE_DETECTION
        else:
            ref, days_before = ann.first_seen_at.date(), MAX_DAYS_BEFORE_DETECTION
        period = check_period(it.claim_start_parsed, it.claim_end_parsed, ref, days_before)

        source_values: dict[str, Any] = {
            "file_number_raw": it.file_number_raw,
            "address_raw": it.address_raw,
            "claim_start": period.start,
            "claim_end": period.end,
        }
        # Copy the inner dicts too: the JSON column only saves a value that compares different.
        overrides: dict = {name: dict(ov) for name, ov in (ann.field_overrides or {}).items()}
        address_changed = False
        for name, value in source_values.items():
            ov = overrides.get(name)
            if ov is not None:
                if ov.get("source") != serialize(value) and ov.get("conflict") != serialize(value):
                    ov["conflict"] = serialize(value)
                    self._anomaly(
                        AnomalyKind.OVERRIDE_CONFLICT,
                        {"field": name, "override": ov.get("value"), "source_was": ov.get("source"),
                         "source_now": serialize(value), "source_id": ann.source_id},
                        ann,
                        f"{ann.source_id}:{name}:{serialize(value)}",
                    )
                continue
            if name == "address_raw":
                address_changed = apply_address(ann, value)
            elif name == "file_number_raw":
                apply_file_number(ann, value)
            else:
                setattr(ann, name, value)
        ann.field_overrides = overrides

        ann.subject = it.subject
        ann.subject_normalized = normalize_text(it.subject) or None
        ann.claim_start_raw = it.claim_start_raw
        ann.claim_end_raw = it.claim_end_raw
        ann.date_corrected = period.corrected
        ann.date_correction = period.correction
        ann.source_url = it.source_url
        ann.content_hash = it.content_hash()

        warnings = [f"missing:{m}" for m in it.missing]
        warnings += [f"unreadable_date:{d}" for d in it.unreadable_dates]
        if period.implausible:
            warnings.append("implausible_period")
        ann.data_warning = ";".join(warnings) or None
        self._pending_anomalies.append((ann, it, period))
        return address_changed

    def _record_item_anomalies(self) -> None:
        """Anomalies are recorded after flush, so they can reference the announcement id."""
        for ann, it, period in self._pending_anomalies:
            base = {"source_id": ann.source_id, "file_number": ann.file_number_raw, "address": ann.address_raw}
            key = f"{ann.source_id}:{it.claim_start_raw}:{it.claim_end_raw}"
            if period.corrected:
                self._anomaly(
                    AnomalyKind.DATE_CORRECTED,
                    base | {"published_start": it.claim_start_raw, "published_end": it.claim_end_raw,
                            "corrected_start": serialize(period.start), "corrected_end": serialize(period.end),
                            "correction": period.correction},
                    ann, key,
                )
            elif period.implausible:
                self._anomaly(
                    AnomalyKind.DATE_INCONSISTENT,
                    base | {"published_start": it.claim_start_raw, "published_end": it.claim_end_raw},
                    ann, key,
                )
            problems = it.missing + [f"unreadable:{d}" for d in it.unreadable_dates]
            if problems:
                self._anomaly(AnomalyKind.MISSING_FIELD, base | {"fields": problems}, ann,
                              f"{ann.source_id}:{','.join(problems)}")
        self._pending_anomalies.clear()

    # ------------------------------------------------------------------ main
    def apply(self, items: list[NormalizedAnnouncement]) -> ChangeResult:
        self._pending_anomalies: list = []
        anns: list[Announcement] = list(
            self.s.scalars(select(Announcement).where(Announcement.municipality_id == self.municipality.id))
        )
        by_sid: dict[str, Announcement] = {}
        for a in anns:
            for sid in a.all_source_ids:
                by_sid.setdefault(sid, a)
        present_sids = {it.source_id for it in items}
        seen_ids: set[int] = set()

        known = [it for it in items if it.source_id in by_sid]
        unknown = [it for it in items if it.source_id not in by_sid]

        for it in known:
            ann = by_sid[it.source_id]
            if ann.id in seen_ids:
                continue  # an alias of an announcement already processed in this run
            seen_ids.add(ann.id)
            # When both the main id and an alias are present, prefer the main id's content.
            if it.source_id != ann.source_id and ann.source_id in present_sids:
                main = next(x for x in known if x.source_id == ann.source_id)
                it = main
            self._update_existing(ann, it)

        for it in unknown:
            dup = self._find_duplicate(anns, it)
            if dup is not None:
                dup.source_aliases = [*(dup.source_aliases or []), it.source_id]
                by_sid[it.source_id] = dup
                self.result.aliased += 1
                if dup.id not in seen_ids:
                    seen_ids.add(dup.id)
                    self._touch(dup)
                continue
            rep = self._find_replaced(anns, it, present_sids)
            if rep is not None:
                old_sid = rep.source_id
                rep.source_aliases = [*(rep.source_aliases or []), old_sid]
                rep.source_id = it.source_id
                by_sid[it.source_id] = rep
                seen_ids.add(rep.id)
                self.result.replaced += 1
                self._update_existing(rep, it, change_type=ChangeType.REPLACED)
                continue
            ann = self._create(it)
            anns.append(ann)
            by_sid[it.source_id] = ann
            seen_ids.add(ann.id)

        self.s.flush()
        for ann in anns:
            if ann.id in seen_ids:
                ann.missing_full_runs = 0
        if self.complete:
            self._apply_removals(anns, seen_ids)

        if not self.initial and not self.suppress_alerts and len(self.result.created_ids) > self.breakers.max_new:
            self.result.breaker = self.result.breaker or Breaker.NEW_FLOOD
        self._record_item_anomalies()
        self.s.flush()
        return self.result

    def _touch(self, ann: Announcement) -> None:
        ann.last_seen_at = self.now
        if ann.removed_at is not None:
            ann.removed_at = None
            _add_version(ann, ann.versions[0].raw_payload if ann.versions else {}, ChangeType.REAPPEARED,
                         self.run_id, self.now)
            self.result.reappeared_ids.append(ann.id)

    def _update_existing(self, ann: Announcement, it: NormalizedAnnouncement,
                         change_type: ChangeType | None = None) -> None:
        ann.last_seen_at = self.now
        reappeared = ann.removed_at is not None
        if reappeared:
            ann.removed_at = None
            self.result.reappeared_ids.append(ann.id)
        content_changed = it.content_hash() != ann.content_hash
        if not content_changed and not change_type:
            if reappeared:
                _add_version(ann, it.source_payload(), ChangeType.REAPPEARED, self.run_id, self.now)
            return
        address_changed = self._set_source_fields(ann, it, is_new=False)
        if address_changed:
            self.result.address_changed_ids.append(ann.id)
        change_type = change_type or (ChangeType.REAPPEARED if reappeared else ChangeType.UPDATED)
        _add_version(ann, it.source_payload(), change_type,
                     self.run_id, self.now)
        self.result.updated_ids.append(ann.id)

    def _create(self, it: NormalizedAnnouncement) -> Announcement:
        ann = Announcement(
            municipality_id=self.municipality.id,
            source_id=it.source_id,
            source_aliases=[],
            first_seen_at=self.now,
            last_seen_at=self.now,
            initial_import=self.initial,
            alert_eligible=not (self.initial or self.suppress_alerts),
            field_overrides={},
            missing_full_runs=0,
        )
        self.s.add(ann)
        self._set_source_fields(ann, it, is_new=True)
        _add_version(ann, it.source_payload(), ChangeType.CREATED, self.run_id, self.now)
        self.s.flush()
        self.result.created_ids.append(ann.id)
        return ann

    def _find_duplicate(self, anns: list[Announcement], it: NormalizedAnnouncement) -> Announcement | None:
        """Same file, address and published dates: a duplicated section (e.g. 'copy_of_19941-d')."""
        if not it.file_number_key:
            return None
        address = normalize_text(it.address_raw)
        for a in anns:
            if (
                a.file_number_key == it.file_number_key
                and (a.address_normalized or "") == address
                and a.claim_start_raw == it.claim_start_raw
                and a.claim_end_raw == it.claim_end_raw
            ):
                return a
        return None

    def _find_replaced(
        self, anns: list[Announcement], it: NormalizedAnnouncement, present_sids: set[str]
    ) -> Announcement | None:
        """Section deleted and recreated to fix an error: same file + address, overlapping period."""
        if not it.file_number_key:
            return None
        address = normalize_text(it.address_raw)
        for a in anns:
            if a.file_number_key != it.file_number_key or (a.address_normalized or "") != address:
                continue
            if any(sid in present_sids for sid in a.all_source_ids):
                continue  # still on the site: a distinct announcement
            if a.removed_at is not None and self.now - a.removed_at > REPLACEMENT_WINDOW:
                continue
            if _overlaps(a.claim_start, a.claim_end, it.claim_start_parsed, it.claim_end_parsed):
                return a
        return None

    def _apply_removals(self, anns: list[Announcement], seen_ids: set[int]) -> None:
        active = [a for a in anns if a.removed_at is None]
        missing = [a for a in active if a.id not in seen_ids]
        for a in missing:
            a.missing_full_runs = (a.missing_full_runs or 0) + 1
        candidates = [a for a in missing if a.missing_full_runs >= REMOVAL_CONFIRMATIONS]
        if not candidates:
            return
        pct = 100.0 * len(candidates) / max(len(active), 1)
        if len(candidates) > self.breakers.max_removed or pct > self.breakers.max_removed_pct:
            self.result.breaker = Breaker.REMOVAL_FLOOD
            confirmed = [a for a in candidates if a.missing_full_runs >= FLOOD_REMOVAL_CONFIRMATIONS]
            log.warning("Removal breaker tripped: %d candidates (%.0f%%), %d confirmed by later runs",
                        len(candidates), pct, len(confirmed))
            candidates = confirmed
        for a in candidates:
            a.removed_at = self.now
            payload = a.versions[0].raw_payload if a.versions else {}
            _add_version(a, payload or {}, ChangeType.REMOVED, self.run_id, self.now)
            self.result.removed_ids.append(a.id)
