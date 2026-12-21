"""Belgian (French-language) address parsing, including multi-address strings (spec §4.4).

Examples handled::

    rue de Brumeval 10 à 4020 Jupille
    La Clairlenoy 28 et 29 à 4000 Liège
    rue Saint-Monlenoy 438, 440 et 442 à 4000 Liège
    Bd Trimorin 35 à 39 à 4000 LIEGE
    rue de Rolombrin 26 et rue Salumiel 37 à 4000 Liège
    rues du Tournevent, 58 et Firmin Testard, 1 à 4020 Bressoux
    rue de Triveffroy, 808 à 4020 Wandre
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from upw.normalize.text import (
    PLURAL_STREET_TYPES,
    STREET_TYPES,
    clean,
    display_locality,
    normalize_text,
    street_tokens,
    tokens,
)

_NUM = r"\d+(?:\s?[a-zA-Z](?![a-zA-Z]))?"
_NUMBER_ONLY = re.compile(rf"^(?:n°\s*)?{_NUM}(?:\s*(?:à|-|/)\s*{_NUM})?$", re.IGNORECASE)
_STREET_NUMBER = re.compile(
    rf"^(?P<street>.*?[^\W\d_].*?)[\s,]+(?P<num>(?:n°\s*)?{_NUM}(?:\s*(?:à|-)\s*{_NUM})?)$",
    re.IGNORECASE,
)
_POSTCODE_A = re.compile(r"^(?P<street>.*)\s+à\s+(?P<pc>\d{4})\s+(?P<loc>[^\d].*?)\s*$", re.IGNORECASE)
_POSTCODE_B = re.compile(r"^(?P<street>.*)[\s,]+(?P<pc>\d{4})\s+(?P<loc>[^\d,].*?)\s*$")
_CHUNK_SPLIT = re.compile(r"\s*,\s*|\s+et\s+|\s*&\s*", re.IGNORECASE)
_RANGE = re.compile(r"^(\d+)\s*[a-zA-Z]?\s*(?:à|-)\s*(\d+)\s*[a-zA-Z]?$", re.IGNORECASE)
_FIRST_NUM = re.compile(_NUM)
MAX_RANGE_EXPANSION = 50


@dataclass
class SubAddress:
    street: str
    numbers: list[str] = field(default_factory=list)

    @property
    def raw(self) -> str:
        return f"{self.street} {', '.join(self.numbers)}".strip()

    @property
    def street_normalized(self) -> str:
        return normalize_text(self.street)

    def first_number(self) -> str | None:
        if not self.numbers:
            return None
        m = _FIRST_NUM.search(self.numbers[0])
        return m.group(0).replace(" ", "") if m else None


@dataclass
class ParsedAddress:
    raw: str
    street_part: str
    postcode: str | None
    locality: str | None
    subaddresses: list[SubAddress]

    @property
    def normalized(self) -> str:
        return normalize_text(self.raw)

    @property
    def locality_display(self) -> str | None:
        return display_locality(self.locality)

    @property
    def locality_key(self) -> str | None:
        return normalize_text(self.locality) or None


def _split_postcode(text: str) -> tuple[str, str | None, str | None]:
    for pattern in (_POSTCODE_A, _POSTCODE_B):
        m = pattern.match(text)
        if m:
            return m.group("street").strip(" ,"), m.group("pc"), m.group("loc").strip(" ,.")
    return text, None, None


def _starts_with_type(street: str) -> bool:
    toks = tokens(street)
    return bool(toks) and toks[0] in STREET_TYPES


def _singularize_type(street: str) -> tuple[str, str | None]:
    """'rues du Tournevent' -> ('rue du Tournevent', 'rue')."""
    parts = street.split(maxsplit=1)
    if not parts:
        return street, None
    first = tokens(parts[0])
    if first and first[0] in PLURAL_STREET_TYPES:
        singular = PLURAL_STREET_TYPES[first[0]]
        if parts[0][:1].isupper():
            singular = singular.capitalize()
        rest = parts[1] if len(parts) > 1 else ""
        return f"{singular} {rest}".strip(), singular
    return street, None


def split_street_part(street_part: str) -> list[SubAddress]:
    subs: list[SubAddress] = []
    current: SubAddress | None = None
    shared_type: str | None = None
    for chunk in _CHUNK_SPLIT.split(street_part):
        chunk = chunk.strip(" ,;")
        if not chunk:
            continue
        if _NUMBER_ONLY.match(chunk):
            if current is None:
                return []  # a number before any street: cannot interpret
            current.numbers.append(chunk)
            continue
        m = _STREET_NUMBER.match(chunk)
        street, number = (m.group("street").strip(" ,"), m.group("num")) if m else (chunk, None)
        street, plural_type = _singularize_type(street)
        if plural_type:
            shared_type = plural_type.lower()
        elif shared_type and not _starts_with_type(street):
            street = f"{shared_type} {street}"
        current = SubAddress(street=street, numbers=[number] if number else [])
        subs.append(current)
    return subs


def parse_address(raw: str | None) -> ParsedAddress | None:
    text = clean(raw)
    if not text:
        return None
    street_part, postcode, locality = _split_postcode(text)
    subs = split_street_part(street_part)
    if not subs:
        subs = [SubAddress(street=street_part)]
    return ParsedAddress(raw=text, street_part=street_part, postcode=postcode, locality=locality, subaddresses=subs)


def expand_numbers(numbers: list[str]) -> list[str]:
    """'35 à 39' -> 35..39 ; '27A' -> '27a' ; used to match a precise address against ranges."""
    out: list[str] = []
    for n in numbers:
        m = _RANGE.match(n.strip())
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo <= hi and hi - lo <= MAX_RANGE_EXPANSION:
                out.extend(str(i) for i in range(lo, hi + 1))
                continue
        out.append(" ".join(tokens(n)))
    return out


def match_candidates(full_address: str | None, subaddresses: list[tuple[str | None, list[str]]]) -> list[list[str]]:
    """Token sequences (without street types) that a text alert can match against."""
    candidates: list[list[str]] = []
    if full_address:
        candidates.append(street_tokens(full_address))
    for street, numbers in subaddresses:
        if not street:
            continue
        base = street_tokens(street)
        candidates.append(base)
        for n in expand_numbers(numbers or []):
            candidates.append(base + n.split())
    return candidates
