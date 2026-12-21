"""Text normalisation helpers used for search and matching (case, accents, abbreviations)."""

from __future__ import annotations

import re
import unicodedata

_WS = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^0-9a-z]+")

# Invisible / unusual spaces seen in CMS-generated HTML.
_SPACE_CHARS = {"\xa0": " ", "\u202f": " ", "\u2007": " ", "\u2009": " ", "\u200b": "", "\ufeff": ""}

ABBREVIATIONS: dict[str, str] = {
    "r": "rue",
    "av": "avenue",
    "ave": "avenue",
    "bd": "boulevard",
    "bld": "boulevard",
    "blvd": "boulevard",
    "boul": "boulevard",
    "bvd": "boulevard",
    "pl": "place",
    "sq": "square",
    "st": "saint",
    "ste": "sainte",
    "chee": "chaussee",
    "imp": "impasse",
}

# Street types, ignored when comparing streets (§9.1): "rue Firmin Testard" must match
# "rues du Tournevent, 58 et Firmin Testard, 1".
STREET_TYPES: frozenset[str] = frozenset(
    {
        "rue", "rues", "avenue", "avenues", "boulevard", "boulevards", "place", "places",
        "quai", "quais", "chaussee", "chaussees", "chemin", "chemins", "impasse", "square",
        "allee", "allees", "clos", "sentier", "thier", "voie", "route", "dreve", "cour",
        "passage", "galerie", "esplanade", "parvis", "rond", "point", "cite", "venelle",
        "ruelle", "montee", "degre", "degres", "pont", "street", "road", "lane",
    }
)

PLURAL_STREET_TYPES: dict[str, str] = {
    "rues": "rue",
    "avenues": "avenue",
    "boulevards": "boulevard",
    "places": "place",
    "quais": "quai",
    "chaussees": "chaussée",
    "chemins": "chemin",
    "allees": "allée",
}


def clean(text: str | None) -> str | None:
    """Normalise whitespace (including non-breaking spaces) without changing the content."""
    if text is None:
        return None
    for src, dst in _SPACE_CHARS.items():
        text = text.replace(src, dst)
    return _WS.sub(" ", text).strip()


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def fold_char(ch: str) -> str:
    """Fold one character to lowercase ASCII-ish, keeping a 1:1 length mapping."""
    base = unicodedata.normalize("NFKD", ch)[:1] or ch
    return base.lower()


def fold_keep_length(text: str) -> str:
    """Accent/case folding that keeps string length, so indexes map back to the original."""
    return "".join(fold_char(c) for c in text)


def tokens(text: str | None) -> list[str]:
    """Lowercase, accent-free, punctuation-free tokens with abbreviations expanded."""
    if not text:
        return []
    folded = strip_accents(clean(text) or "").lower()
    folded = folded.replace("n°", " ").replace("°", " ")
    raw = _NON_ALNUM.sub(" ", folded).split()
    return [ABBREVIATIONS.get(t, t) for t in raw]


def normalize_text(text: str | None) -> str:
    """Search form of a text: folded tokens joined by spaces (stored in the *_normalized columns)."""
    return " ".join(tokens(text))


def street_tokens(text: str | None) -> list[str]:
    """Tokens without street-type words (rue, avenue, ...)."""
    return [t for t in tokens(text) if t not in STREET_TYPES]


def contains_sequence(haystack: list[str], needle: list[str]) -> bool:
    """True if ``needle`` appears as a contiguous token sequence in ``haystack``."""
    if not needle:
        return False
    n = len(needle)
    return any(haystack[i : i + n] == needle for i in range(len(haystack) - n + 1))


def display_locality(raw: str | None) -> str | None:
    """'LIÈGE' -> 'Liège', 'GRIVEGNEE' -> 'Grivegnee', 'Rocourt' unchanged."""
    if not raw:
        return raw
    raw = clean(raw) or ""
    if raw.isupper():
        return raw.title()
    return raw
