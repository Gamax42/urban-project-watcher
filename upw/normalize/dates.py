"""Tolerant date parsing and plausibility checks for claim periods (spec §4.4)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from upw.normalize.text import clean, strip_accents

MIN_DURATION_DAYS = 7
MAX_DURATION_DAYS = 60
MAX_DAYS_BEFORE_DETECTION = 60
MAX_DAYS_AFTER_DETECTION = 30
# During an initial import the site holds a few months of history (~3.5 months for Liège).
INITIAL_IMPORT_DAYS_BEFORE = 180

MONTHS: dict[str, int] = {
    "janvier": 1, "janv": 1, "jan": 1, "january": 1,
    "fevrier": 2, "fevr": 2, "fev": 2, "february": 2, "feb": 2,
    "mars": 3, "march": 3, "mar": 3,
    "avril": 4, "avr": 4, "april": 4, "apr": 4,
    "mai": 5, "may": 5,
    "juin": 6, "june": 6, "jun": 6,
    "juillet": 7, "juil": 7, "july": 7, "jul": 7,
    "aout": 8, "august": 8, "aug": 8,
    "septembre": 9, "sept": 9, "sep": 9, "september": 9,
    "octobre": 10, "oct": 10, "october": 10,
    "novembre": 11, "nov": 11, "november": 11,
    "decembre": 12, "dec": 12, "december": 12,
}

_NUMERIC = re.compile(r"(?<!\d)(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{4}|\d{2})(?!\d)")
_WORDS = re.compile(r"(?<!\d)(\d{1,2})(?:er|e)?\s+([a-z]+)\.?\s+(\d{4})(?!\d)")


def _year(y: str) -> int:
    value = int(y)
    return 2000 + value if value < 100 else value


def parse_date(text: str | None) -> date | None:
    """Parse '22/12/2026', '1-2-26', '22.12.2026', '22 décembre 2026', 'du 22/12/2026'."""
    if not text:
        return None
    folded = strip_accents(clean(text) or "").lower()
    m = _NUMERIC.search(folded)
    if m:
        try:
            return date(_year(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    m = _WORDS.search(folded)
    if m and m.group(2) in MONTHS:
        try:
            return date(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
    return None


@dataclass(frozen=True)
class PeriodCheck:
    start: date | None
    end: date | None
    corrected: bool = False
    correction: str | None = None  # e.g. "end_year_plus_1"
    implausible: bool = False


def is_plausible(start: date, end: date, reference: date, days_before: int) -> bool:
    duration = (end - start).days
    if not MIN_DURATION_DAYS <= duration <= MAX_DURATION_DAYS:
        return False
    return reference - timedelta(days=days_before) <= start <= reference + timedelta(days=MAX_DAYS_AFTER_DETECTION)


def _shift_year(d: date, delta: int) -> date | None:
    try:
        return d.replace(year=d.year + delta)
    except ValueError:  # 29 February
        return None


def _swap_day_month(d: date) -> date | None:
    if d.day > 12 or d.day == d.month:
        return None
    try:
        return date(d.year, d.day, d.month)
    except ValueError:
        return None


def check_period(
    start: date | None,
    end: date | None,
    reference: date,
    days_before: int = MAX_DAYS_BEFORE_DETECTION,
) -> PeriodCheck:
    """Validate a claim period; apply a correction only when exactly one single-date fix works."""
    if start is None or end is None:
        return PeriodCheck(start, end)
    if is_plausible(start, end, reference, days_before):
        return PeriodCheck(start, end)

    candidates: list[tuple[str, date, date]] = []
    for name, new_start, new_end in (
        ("end_year_plus_1", start, _shift_year(end, 1)),
        ("end_year_minus_1", start, _shift_year(end, -1)),
        ("start_year_plus_1", _shift_year(start, 1), end),
        ("start_year_minus_1", _shift_year(start, -1), end),
        ("end_day_month_swapped", start, _swap_day_month(end)),
        ("start_day_month_swapped", _swap_day_month(start), end),
    ):
        if new_start is None or new_end is None:
            continue
        if is_plausible(new_start, new_end, reference, days_before):
            candidates.append((name, new_start, new_end))

    if len(candidates) == 1:
        name, new_start, new_end = candidates[0]
        return PeriodCheck(new_start, new_end, corrected=True, correction=name)
    return PeriodCheck(start, end, implausible=True)
