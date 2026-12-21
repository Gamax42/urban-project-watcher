"""Anomaly recording (spec §4.8): every data problem is kept for the admin to review.

``KINDS`` is the single list of anomaly kinds: add a kind there, with its label and whether it is
included in the per-run digest sent to administrators.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from upw.i18n import N_
from upw.models import Anomaly


class AnomalyKind(StrEnum):
    # Reported by connectors while parsing (SourceWarning)
    UNKNOWN_LABEL = "unknown_label"
    UNPARSABLE_BLOCK = "unparsable_block"
    MISSING_SOURCE_ID = "missing_source_id"
    PAGINATION_LOOP = "pagination_loop"
    PAGE_ERROR = "page_error"
    STRUCTURE_MISSING = "structure_missing"
    # Found by normalisation and change detection
    DATE_CORRECTED = "date_corrected"
    DATE_INCONSISTENT = "date_inconsistent"
    MISSING_FIELD = "missing_field"
    OVERRIDE_CONFLICT = "override_conflict"
    ITEM_ERROR = "item_error"
    BREAKER = "breaker"
    # Found by geocoding
    GEOCODE_OUT_OF_AREA = "geocode_out_of_area"


@dataclass(frozen=True)
class KindInfo:
    label: str  # marked with N_(), translated when displayed
    digest: bool = True  # reported to administrators in the per-run digest


KINDS: dict[AnomalyKind, KindInfo] = {
    AnomalyKind.UNKNOWN_LABEL: KindInfo(N_("Unknown label on the source site")),
    AnomalyKind.UNPARSABLE_BLOCK: KindInfo(N_("Unreadable block on the source site")),
    AnomalyKind.MISSING_SOURCE_ID: KindInfo(N_("Missing identifier on the source site")),
    AnomalyKind.PAGINATION_LOOP: KindInfo(N_("Pagination loop on the source site")),
    AnomalyKind.PAGE_ERROR: KindInfo(N_("A page could not be read")),
    AnomalyKind.STRUCTURE_MISSING: KindInfo(N_("Unexpected page structure")),
    AnomalyKind.DATE_CORRECTED: KindInfo(N_("Date corrected automatically")),
    AnomalyKind.DATE_INCONSISTENT: KindInfo(N_("Inconsistent dates")),
    AnomalyKind.MISSING_FIELD: KindInfo(N_("Missing field")),
    AnomalyKind.OVERRIDE_CONFLICT: KindInfo(N_("Source changed a manually corrected field")),
    AnomalyKind.ITEM_ERROR: KindInfo(N_("Error while processing an announcement")),
    # Breakers already send their own condition notification (see monitoring).
    AnomalyKind.BREAKER: KindInfo(N_("Safety breaker tripped"), digest=False),
    AnomalyKind.GEOCODE_OUT_OF_AREA: KindInfo(N_("Address located outside the municipality")),
}

LABELS: dict[str, str] = {kind: info.label for kind, info in KINDS.items()}
DIGEST_KINDS = frozenset(kind for kind, info in KINDS.items() if info.digest)


def record(
    session: Session,
    kind: AnomalyKind,
    details: dict[str, Any] | None = None,
    *,
    municipality_id: int | None = None,
    announcement_id: int | None = None,
    scrape_run_id: int | None = None,
    dedupe_key: str | None = None,
) -> Anomaly | None:
    """Create an anomaly unless an open one with the same kind and dedupe key exists."""
    if dedupe_key is not None:
        existing = session.scalar(
            select(Anomaly).where(
                Anomaly.kind == kind,
                Anomaly.dedupe_key == dedupe_key,
                Anomaly.acknowledged_at.is_(None),
            )
        )
        if existing is not None:
            return None
    anomaly = Anomaly(
        kind=kind,
        details=details or {},
        municipality_id=municipality_id,
        announcement_id=announcement_id,
        scrape_run_id=scrape_run_id,
        dedupe_key=dedupe_key,
    )
    session.add(anomaly)
    session.flush()
    return anomaly
