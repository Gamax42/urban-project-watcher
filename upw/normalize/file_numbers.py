"""File (dossier) number normalisation: "15433 - D", "14172 -D", "19475-C" -> "15433-D"."""

from __future__ import annotations

import re

from upw.normalize.text import clean

_FILE_NUMBER = re.compile(r"(\d+)\s*[-/_.]?\s*([A-Za-z])\b")


def normalize_file_number(raw: str | None) -> str | None:
    if not raw:
        return None
    text = clean(raw) or ""
    if not text:
        return None
    m = _FILE_NUMBER.search(text)
    if m:
        return f"{m.group(1)}-{m.group(2).upper()}"
    compact = re.sub(r"\s+", "", text).upper()
    return compact or None
